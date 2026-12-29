"""Hardware-agnostic field-side video ingest adapters (Android ADB, SD/USB SSD, iPad iFuse, HTTP)."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import platform
import re
import shutil
import subprocess
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO

from frc_match_core import (
    BundleFileEntry,
    MatchManifest,
    ParsedMatchHint,
    SortDecision,
    StreamingAtomicWriter,
    UnsafePathError,
    extract_capture_timestamp,
    is_plausible_capture_time,
    list_candidate_volume_roots,
    normalize_event_name,
    parse_manual_match_label,
    parse_video_match_label,
    validate_event_code,
)
from frc_match_core.models import utc_now
from frc_match_core.parser import _parse_iso_utc, _parse_optional_float
from frc_match_core.storage import (
    MIN_FREE_VIDEO_BYTES,
    DiskSpaceError,
    _unique_dest_path,
    ensure_disk_space,
    safe_join,
)

from ..config import CartConfig
from ..state import CartRuntimeState

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".avi"}
PUSH_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
ProgressCb = Callable[[int, int, float], None]
_SKIP_STORAGE_DIRS = frozenset({"$RECYCLE.BIN", "System Volume Information", ".Spotlight-V100", ".Trashes"})

# Bundle display names can contain spaces and colons (e.g. non-FMS "03-29 14:02"); filenames
# must stay portable and must never let a label introduce a path separator.
_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_FILENAME_PART_CHARS = 40
_MAX_FILENAME_STEM_CHARS = 96


def sanitize_filename_part(value: str) -> str:
    """Collapse every run of unsafe characters into a single `-` for use in a filename."""
    cleaned = _UNSAFE_FILENAME_CHARS.sub("-", value).strip("-.")
    return (cleaned or "UNKNOWN")[:_MAX_FILENAME_PART_CHARS].strip("-.") or "UNKNOWN"


@dataclass(slots=True)
class MediaDevice:
    adapter_name: str
    device_id: str
    label: str
    root_path: Path | None = None


@dataclass(slots=True)
class MediaClip:
    clip_id: str
    adapter_name: str
    device_id: str
    device_label: str
    filename: str
    remote_path: str
    size_bytes: int
    mtime_epoch: float
    on_cart: bool = False


class MediaIngestAdapter(ABC):
    """Pluggable adapter interface for pulling field-side match videos."""

    name: str

    @abstractmethod
    async def detect_devices(self, config: CartConfig) -> list[MediaDevice]:
        """Discover currently connected media devices handled by this adapter."""

    @abstractmethod
    async def list_clips(self, config: CartConfig, device: MediaDevice) -> list[MediaClip]:
        """List video clips available on `device` sorted newest first."""

    @abstractmethod
    async def pull_clip(
        self,
        config: CartConfig,
        device: MediaDevice,
        clip: MediaClip,
        dest: Path,
        progress_cb: ProgressCb | None = None,
    ) -> tuple[int, str]:
        """Copy `clip` atomically to `dest`, returning `(bytes_written, sha256)`."""

    async def notify_offload_complete(self, device: MediaDevice, match_label: str) -> None:
        """Optional hook to notify a smart device (e.g., Android companion broadcast)."""


class MassStorageAdapter(MediaIngestAdapter):
    """Ingests clips from mounted GoPro SD cards, USB-C recording SSDs, or watch directories."""

    name = "mass_storage"

    def _is_shuttle_volume(self, directory: Path) -> bool:
        return (directory / ".frc-shuttle.json").is_file()

    def _is_system_os_volume(self, directory: Path) -> bool:
        return (directory / "Windows").is_dir() or (directory / "Program Files").is_dir()

    def _has_media_content(self, directory: Path) -> bool:
        try:
            if (
                (directory / "DCIM").is_dir()
                or (directory / "FRCMatchVideo").is_dir()
                or (directory / "Match Footage").is_dir()
                or (directory / "PRIVATE").is_dir()
            ):
                return True
            for ext in ("*.mp4", "*.mov", "*.MP4", "*.MOV"):
                if any(directory.glob(ext)):
                    return True
        except OSError:
            return False
        return False

    def _candidate_roots(self, config: CartConfig) -> list[Path]:
        candidates: list[Path] = []
        seen: set[str] = set()

        def _add(p: Path) -> None:
            try:
                key = str(p.resolve()).lower() if platform.system() == "Windows" else str(p.resolve())
            except OSError:
                key = str(p)
            if key not in seen:
                seen.add(key)
                candidates.append(p)

        bases = list_candidate_volume_roots(
            config.media_watch_dirs,
            scan_system_drives=config.scan_system_drives,
        )
        for watch_dir in bases:
            try:
                if not watch_dir.exists() or self._is_shuttle_volume(watch_dir) or self._is_system_os_volume(watch_dir):
                    continue
                if self._has_media_content(watch_dir):
                    _add(watch_dir)
                elif watch_dir.is_dir():
                    for child in sorted(watch_dir.iterdir()):
                        if not child.is_dir() or child.name.startswith(".") or child.name in _SKIP_STORAGE_DIRS:
                            continue
                        if self._is_shuttle_volume(child) or self._is_system_os_volume(child):
                            continue
                        if self._has_media_content(child):
                            _add(child)
            except OSError:
                continue
        return candidates

    async def detect_devices(self, config: CartConfig) -> list[MediaDevice]:
        if not config.enable_mass_storage_adapter:
            return []
        roots = await asyncio.to_thread(self._candidate_roots, config)
        devices: list[MediaDevice] = []
        for root in roots:
            drive_tag = root.name or str(root).rstrip("\\/")
            devices.append(
                MediaDevice(
                    adapter_name=self.name,
                    device_id=f"storage:{drive_tag}",
                    label=f"SD/USB ({drive_tag})",
                    root_path=root,
                )
            )
        return devices

    def _list_clips_sync(self, device: MediaDevice) -> list[MediaClip]:
        if device.root_path is None or not device.root_path.exists():
            return []
        max_depth = 3
        root = device.root_path
        clips: list[MediaClip] = []
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                try:
                    depth = len(Path(dirpath).relative_to(root).parts)
                except ValueError:
                    dirnames[:] = []
                    continue
                if depth >= max_depth:
                    dirnames[:] = []
                else:
                    dirnames[:] = [
                        d
                        for d in dirnames
                        if not d.startswith(".") and d not in _SKIP_STORAGE_DIRS
                    ]
                for fname in filenames:
                    if fname.startswith("."):
                        continue
                    path = Path(dirpath) / fname
                    if path.suffix.lower() not in VIDEO_EXTENSIONS:
                        continue
                    try:
                        if not path.is_file():
                            continue
                        stat_res = path.stat()
                    except OSError:
                        continue
                    clips.append(
                        MediaClip(
                            clip_id=f"{device.device_id}::{path.as_posix()}",
                            adapter_name=self.name,
                            device_id=device.device_id,
                            device_label=device.label,
                            filename=path.name,
                            remote_path=str(path),
                            size_bytes=stat_res.st_size,
                            mtime_epoch=stat_res.st_mtime,
                        )
                    )
        except OSError:
            return clips
        clips.sort(key=lambda c: c.mtime_epoch, reverse=True)
        return clips

    async def list_clips(self, config: CartConfig, device: MediaDevice) -> list[MediaClip]:
        return await asyncio.to_thread(self._list_clips_sync, device)

    async def pull_clip(
        self,
        config: CartConfig,
        device: MediaDevice,
        clip: MediaClip,
        dest: Path,
        progress_cb: ProgressCb | None = None,
    ) -> tuple[int, str]:
        src = Path(clip.remote_path)
        total = src.stat().st_size
        started = time.monotonic()

        def _copy_sync() -> tuple[int, str]:
            with StreamingAtomicWriter(dest, expected_size=total) as writer:
                with open(src, "rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        writer.write(chunk)
                        if progress_cb is not None:
                            elapsed = max(0.001, time.monotonic() - started)
                            speed = (writer.bytes_written / (1024 * 1024)) / elapsed
                            progress_cb(writer.bytes_written, total, speed)
            return writer.bytes_written, writer.sha256

        return await asyncio.to_thread(_copy_sync)


class AndroidAdbAdapter(MediaIngestAdapter):
    """Zero-tap USB-C Android tablet ingest using pre-authorized ADB RSA keys."""

    name = "android_adb"
    SEARCH_DIRS = ("/sdcard/FRCMatchVideo", "/sdcard/DCIM/Camera", "/sdcard/Movies")

    async def _run_adb_impl(self, *args: str, timeout: float = 30.0) -> tuple[int, str, str]:
        adb_bin = shutil.which("adb")
        if adb_bin is None:
            return 127, "", "adb binary not installed"
        proc = await asyncio.create_subprocess_exec(
            adb_bin,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            return 124, "", f"adb {' '.join(args[:2])} timed out after {int(timeout)}s"
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise
        return proc.returncode or 0, out_b.decode(errors="replace"), err_b.decode(errors="replace")

    async def _run_adb(self, *args: str) -> tuple[int, str, str]:
        return await self._run_adb_impl(*args, timeout=30.0)

    async def _exec_adb(self, *args: str, timeout: float = 30.0) -> tuple[int, str, str]:
        if "_run_adb" in self.__dict__:
            return await asyncio.wait_for(self._run_adb(*args), timeout=timeout)
        return await self._run_adb_impl(*args, timeout=timeout)

    async def detect_devices(self, config: CartConfig) -> list[MediaDevice]:
        if not config.enable_adb_adapter or shutil.which("adb") is None:
            return []
        rc, out, _ = await self._exec_adb("devices", "-l", timeout=10.0)
        if rc != 0:
            return []
        devices: list[MediaDevice] = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                serial = parts[0]
                devices.append(
                    MediaDevice(
                        adapter_name=self.name,
                        device_id=f"adb:{serial}",
                        label=f"Android Tablet ({serial[:8]})",
                    )
                )
        return devices

    async def list_clips(self, config: CartConfig, device: MediaDevice) -> list[MediaClip]:
        serial = device.device_id.removeprefix("adb:")
        clips: list[MediaClip] = []
        for folder in self.SEARCH_DIRS:
            rc, out, _ = await self._exec_adb(
                "-s",
                serial,
                "shell",
                f"stat -c '%n|%s|%Y' {folder}/* 2>/dev/null || true",
                timeout=15.0,
            )
            if rc != 0:
                continue
            for line in out.splitlines():
                parts = line.strip().rsplit("|", 2)
                if len(parts) != 3:
                    continue
                rpath, size_str, mtime_str = parts
                fname = Path(rpath).name
                if Path(fname).suffix.lower() not in VIDEO_EXTENSIONS:
                    continue
                try:
                    size_val = int(size_str)
                    mtime_val = float(mtime_str)
                except ValueError:
                    continue
                clips.append(
                    MediaClip(
                        clip_id=f"{device.device_id}::{rpath}",
                        adapter_name=self.name,
                        device_id=device.device_id,
                        device_label=device.label,
                        filename=fname,
                        remote_path=rpath,
                        size_bytes=size_val,
                        mtime_epoch=mtime_val,
                    )
                )
        clips.sort(key=lambda c: c.mtime_epoch, reverse=True)
        return clips

    async def pull_clip(
        self,
        config: CartConfig,
        device: MediaDevice,
        clip: MediaClip,
        dest: Path,
        progress_cb: ProgressCb | None = None,
    ) -> tuple[int, str]:
        serial = device.device_id.removeprefix("adb:")
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Stage adb pull into a separate unique temp file so StreamingAtomicWriter's `.part` cleanup
        # does not delete the pulled clip before hashing and atomic promotion.
        adb_tmp = dest.parent / f".{dest.name}.{uuid.uuid4().hex[:8]}.adb.tmp"
        if adb_tmp.exists():
            adb_tmp.unlink(missing_ok=True)
        started = time.monotonic()
        try:
            rc, _, err = await self._exec_adb(
                "-s", serial, "pull", clip.remote_path, str(adb_tmp), timeout=180.0
            )
            if rc != 0 or not adb_tmp.is_file():
                raise RuntimeError(f"adb pull failed: {err.strip()}")

            size = adb_tmp.stat().st_size

            def _promote_sync() -> tuple[int, str]:
                with StreamingAtomicWriter(dest, expected_size=size) as writer:
                    with open(adb_tmp, "rb") as src_h:
                        while chunk := src_h.read(1024 * 1024):
                            writer.write(chunk)
                return writer.bytes_written, writer.sha256

            bytes_written, sha256 = await asyncio.to_thread(_promote_sync)
            if progress_cb is not None:
                elapsed = max(0.001, time.monotonic() - started)
                progress_cb(bytes_written, bytes_written, (bytes_written / (1024 * 1024)) / elapsed)
            return bytes_written, sha256
        finally:
            adb_tmp.unlink(missing_ok=True)

    async def notify_offload_complete(self, device: MediaDevice, match_label: str) -> None:
        serial = device.device_id.removeprefix("adb:")
        await self._exec_adb(
            "-s",
            serial,
            "shell",
            "am",
            "broadcast",
            "-a",
            "com.team118.MEDIA_OFFLOADED",
            "--es",
            "match",
            match_label,
            timeout=10.0,
        )


class IpadIfuseAdapter(MediaIngestAdapter):
    """Supported Linux adapter for USB-C iPad offload via libimobiledevice + ifuse."""

    name = "ipad_ifuse"

    async def detect_devices(self, config: CartConfig) -> list[MediaDevice]:
        if (
            not config.enable_ifuse_adapter
            or platform.system() != "Linux"
            or shutil.which("idevice_id") is None
            or shutil.which("ifuse") is None
        ):
            return []
        proc = await asyncio.create_subprocess_exec(
            "idevice_id",
            "-l",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            return []
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise
        if proc.returncode != 0:
            return []
        devices: list[MediaDevice] = []
        for udid in out_b.decode(errors="replace").splitlines():
            udid = udid.strip()
            if udid:
                devices.append(
                    MediaDevice(
                        adapter_name=self.name,
                        device_id=f"ipad:{udid}",
                        label=f"iPad ({udid[:8]})",
                    )
                )
        return devices

    def _mount_point(self, device: MediaDevice) -> Path:
        udid = device.device_id.removeprefix("ipad:")
        return Path(f"/tmp/carthub_ifuse_{udid[:12]}")

    @staticmethod
    def _unmount_sync(mnt: Path) -> None:
        res = subprocess.run(["fusermount", "-u", str(mnt)], check=False, timeout=10)
        if res.returncode != 0:
            subprocess.run(["fusermount", "-uz", str(mnt)], check=False, timeout=10)

    async def _mount_ifuse(self, udid: str, mnt: Path) -> None:
        proc = await asyncio.create_subprocess_exec(
            "ifuse",
            "-u",
            udid,
            str(mnt),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, err_b = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise RuntimeError("iPad mount timed out")
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise
        if proc.returncode != 0:
            raise RuntimeError(f"iPad locked or untrusted: {err_b.decode(errors='replace').strip()}")

    async def list_clips(self, config: CartConfig, device: MediaDevice) -> list[MediaClip]:
        udid = device.device_id.removeprefix("ipad:")
        mnt = self._mount_point(device)
        mnt.mkdir(parents=True, exist_ok=True)
        mounted_here = False
        try:
            await self._mount_ifuse(udid, mnt)
            mounted_here = True

            def _scan_sync() -> list[MediaClip]:
                dcim = mnt / "DCIM"
                if not dcim.is_dir():
                    return []
                found: list[MediaClip] = []
                for p in dcim.rglob("*"):
                    try:
                        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                            st = p.stat()
                            found.append(
                                MediaClip(
                                    clip_id=f"{device.device_id}::{p.relative_to(mnt).as_posix()}",
                                    adapter_name=self.name,
                                    device_id=device.device_id,
                                    device_label=device.label,
                                    filename=p.name,
                                    remote_path=str(p),
                                    size_bytes=st.st_size,
                                    mtime_epoch=st.st_mtime,
                                )
                            )
                    except OSError:
                        continue
                found.sort(key=lambda c: c.mtime_epoch, reverse=True)
                return found

            return await asyncio.to_thread(_scan_sync)
        finally:
            if mounted_here:
                await asyncio.to_thread(self._unmount_sync, mnt)

    async def pull_clip(
        self,
        config: CartConfig,
        device: MediaDevice,
        clip: MediaClip,
        dest: Path,
        progress_cb: ProgressCb | None = None,
    ) -> tuple[int, str]:
        udid = device.device_id.removeprefix("ipad:")
        mnt = self._mount_point(device)
        mnt.mkdir(parents=True, exist_ok=True)
        await self._mount_ifuse(udid, mnt)
        started = time.monotonic()
        try:
            def _copy_sync() -> tuple[int, str]:
                src = Path(clip.remote_path)
                total = src.stat().st_size
                with StreamingAtomicWriter(dest, expected_size=total) as writer:
                    with open(src, "rb") as handle:
                        while chunk := handle.read(1024 * 1024):
                            writer.write(chunk)
                            if progress_cb is not None:
                                elapsed = max(0.001, time.monotonic() - started)
                                speed = (writer.bytes_written / (1024 * 1024)) / elapsed
                                progress_cb(writer.bytes_written, total, speed)
                return writer.bytes_written, writer.sha256

            return await asyncio.to_thread(_copy_sync)
        finally:
            await asyncio.to_thread(self._unmount_sync, mnt)


class MediaIngestWorker:
    """Coordinates pluggable Field Video adapters with zero-tap auto-pull."""

    def __init__(
        self,
        state: CartRuntimeState,
        adapters: list[MediaIngestAdapter] | None = None,
        *,
        on_video_ingested: Callable[[str, BundleFileEntry], Awaitable[Any]] | None = None,
    ) -> None:
        self.state = state
        self._on_video_ingested = on_video_ingested
        self.adapters = adapters or [
            AndroidAdbAdapter(),
            MassStorageAdapter(),
            IpadIfuseAdapter(),
        ]
        self._stop_event = asyncio.Event()
        self._sync_lock = asyncio.Lock()
        self._was_connected = False

    def _build_target_filename(
        self,
        event_code: str,
        match_label: str,
        original_name: str,
        captured_at: datetime | None = None,
        camera_view: str | None = None,
    ) -> str:
        raw_ext = Path(original_name).suffix.lower()
        ext = raw_ext if raw_ext in VIDEO_EXTENSIONS else ".mp4"
        ts = captured_at if is_plausible_capture_time(captured_at) else utc_now()
        assert ts is not None
        stamp = ts.strftime("%Y%m%d_%H%M%S")
        clean_match = match_label if match_label not in ("READY", "PENDING") else "UNMATCHED"
        parts = [
            "field",
            sanitize_filename_part(event_code),
            sanitize_filename_part(clean_match),
        ]
        if camera_view:
            view_slug = sanitize_filename_part(camera_view.lower().replace(" ", "-"))
            if view_slug and view_slug != "UNKNOWN":
                parts.append(view_slug)
        parts.append(stamp)
        stem = "_".join(parts)
        return f"{stem[:_MAX_FILENAME_STEM_CHARS]}{ext}"

    async def list_all_clips(self) -> list[MediaClip]:
        cfg = self.state.config
        all_clips: list[MediaClip] = []
        for adapter in self.adapters:
            try:
                devices = await adapter.detect_devices(cfg)
            except Exception as exc:
                logger.debug("Media detect error (%s): %s", adapter.name, exc)
                continue
            for dev in devices:
                try:
                    clips = await adapter.list_clips(cfg, dev)
                except Exception as exc:
                    logger.warning("Media list error (%s / %s): %s", adapter.name, dev.label, exc)
                    continue
                for clip in clips:
                    clip.on_cart = await self.state.ledger.is_ingested(
                        clip.device_id, clip.filename, clip.size_bytes
                    )
                    all_clips.append(clip)
        all_clips.sort(key=lambda c: c.mtime_epoch, reverse=True)
        return all_clips

    async def sync_once(self, force_clip_ids: list[str] | None = None) -> int:
        async with self._sync_lock:
            cfg = self.state.config
            media = self.state.media_state

            detected_pairs: list[tuple[MediaIngestAdapter, MediaDevice]] = []
            for adapter in self.adapters:
                try:
                    for dev in await adapter.detect_devices(cfg):
                        detected_pairs.append((adapter, dev))
                except Exception as exc:
                    logger.debug("Media detect error (%s): %s", adapter.name, exc)

            if not detected_pairs:
                if self._was_connected:
                    self._was_connected = False
                    media.connected = False
                    media.status = "idle"
                    media.name = "Field Video"
                    media.files_completed = 0
                    media.current_file = None
                    media.bytes_done = 0
                    media.bytes_total = 0
                    media.progress_pct = 0.0
                    media.speed_mbps = 0.0
                    media.eta_seconds = None
                    media.error = None
                    media.detail = "Plug in tablet / SD / SSD"
                    await self.state.notify(force=True)
                return 0

            freshly_connected = not self._was_connected
            self._was_connected = True
            primary_adapter, primary_dev = detected_pairs[0]
            media.connected = True
            media.name = primary_dev.label
            if freshly_connected:
                media.status = "connecting"
                media.files_completed = 0
                media.progress_pct = 0.0
                media.error = None
                media.detail = f"Scanning {primary_dev.label}..."
                await self.state.notify(force=True)

            available: list[tuple[MediaIngestAdapter, MediaDevice, MediaClip]] = []
            for adapter, dev in detected_pairs:
                try:
                    clips = await adapter.list_clips(cfg, dev)
                except Exception as exc:
                    media.status = "attention"
                    media.error = str(exc)
                    media.detail = str(exc)
                    await self.state.notify(force=True)
                    return 0
                for clip in clips:
                    clip.on_cart = await self.state.ledger.is_ingested(
                        clip.device_id, clip.filename, clip.size_bytes
                    )
                    available.append((adapter, dev, clip))

            batch_stage_reason: str | None = None
            skipped_old_count = 0
            if force_clip_ids is not None:
                wanted = set(force_clip_ids)
                to_pull = [item for item in available if item[2].clip_id in wanted]
            elif cfg.auto_pull_media:
                cutoff = time.time() - (cfg.media_recency_minutes * 60)
                skipped_old_count = sum(
                    1
                    for item in available
                    if not item[2].on_cart and item[2].mtime_epoch < cutoff
                )
                recent_unsynced = [
                    item
                    for item in available
                    if not item[2].on_cart and item[2].mtime_epoch >= cutoff
                ]
                recent_unsynced.sort(key=lambda item: item[2].mtime_epoch, reverse=True)
                to_pull = recent_unsynced

                unlabeled_times: list[float] = []
                for adapter, _dev, clip in recent_unsynced:
                    local_src = Path(clip.remote_path) if adapter.name == "mass_storage" else None
                    sidecar = (
                        local_src.with_name(f"{local_src.stem}.match.json")
                        if local_src is not None
                        else None
                    )
                    if parse_video_match_label(clip.filename, sidecar_path=sidecar) is None:
                        cap_dt, _ = extract_capture_timestamp(
                            clip.filename, fallback_mtime_epoch=clip.mtime_epoch
                        )
                        unlabeled_times.append(cap_dt.timestamp() if cap_dt else clip.mtime_epoch)
                if len(unlabeled_times) >= 2 and (max(unlabeled_times) - min(unlabeled_times)) > 180.0:
                    batch_stage_reason = "Multiple clips detected — assign to matches"
            else:
                to_pull = []

            if not to_pull:
                if media.files_completed > 0:
                    new_status = "complete"
                    new_pct = 100.0
                    new_detail = "Safe to unplug media device"
                else:
                    new_status = "idle"
                    new_pct = media.progress_pct
                    if skipped_old_count > 0:
                        new_detail = (
                            f"Connected ({primary_dev.label}) · {skipped_old_count} older "
                            f"clip{'s' if skipped_old_count != 1 else ''} skipped "
                            f"(>{cfg.media_recency_minutes}m) — use Import video manually"
                        )
                    else:
                        new_detail = f"Connected ({primary_dev.label}) · No new clips"
                changed = (
                    media.status != new_status
                    or media.progress_pct != new_pct
                    or media.detail != new_detail
                )
                media.status = new_status
                media.progress_pct = new_pct
                media.detail = new_detail
                if changed:
                    await self.state.notify(force=False)
                return 0

            pulled = 0
            clip_errors: list[str] = []
            for adapter, dev, clip in to_pull:
                try:
                    await self._pull_one(adapter, dev, clip, force_stage_reason=batch_stage_reason)
                except asyncio.CancelledError:
                    raise
                except DiskSpaceError:
                    if pulled > 0:
                        self.state.shuttle_sync_event.set()
                    return pulled
                except Exception as exc:
                    logger.warning(
                        "Failed pulling media clip %s (%s): %s", clip.filename, dev.label, exc
                    )
                    clip_errors.append(f"{clip.filename}: {exc}")
                    continue
                pulled += 1
                try:
                    await adapter.notify_offload_complete(dev, self.state.session.display_name)
                except Exception:
                    pass

            if pulled > 0:
                self.state.shuttle_sync_event.set()
            if clip_errors:
                media.status = "error"
                media.error = clip_errors[-1]
                media.detail = (
                    f"Partial media sync ({pulled}/{len(to_pull)}) · {len(clip_errors)} failed"
                    if pulled > 0
                    else f"Media transfer error · {clip_errors[-1]}"
                )
                await self.state.notify(force=True)
                return pulled

            media.status = "complete"
            media.progress_pct = 100.0
            media.eta_seconds = 0.0
            media.detail = "Safe to unplug field media"
            await self.state.notify(force=True)
            return pulled

    async def _resolve_bundle_for_video(
        self,
        clip_filename: str,
        local_video_path: Path | None = None,
        mtime_epoch: float | None = None,
        force_stage_reason: str | None = None,
        explicit_hint: ParsedMatchHint | None = None,
    ) -> tuple[Path, MatchManifest, SortDecision, datetime | None]:
        """Resolve bundle for a field video using explicit hint, sidecar/tag, Active Match, or staging."""
        sidecar = (
            local_video_path.with_name(f"{local_video_path.stem}.match.json")
            if local_video_path is not None
            else None
        )
        hint = explicit_hint or parse_video_match_label(clip_filename, sidecar_path=sidecar)
        if hint is not None and hint.recorded_at_utc is not None:
            captured_at: datetime | None = hint.recorded_at_utc
        else:
            captured_at, _ = extract_capture_timestamp(
                clip_filename,
                fallback_mtime_epoch=mtime_epoch,
            )
            if captured_at is None and mtime_epoch is None:
                captured_at = utc_now()

        async with self.state.session_lock:
            active_ev = self.state.active_event.event_code
            active_yr = self.state.active_event.season_year
            active_lbl = self.state.active_match_label

            if hint is not None:
                ev = active_ev
                if hint.event_code and hint.source == "sidecar":
                    try:
                        ev = normalize_event_name(hint.event_code, season_year=hint.season_year or active_yr)
                    except UnsafePathError:
                        ev = active_ev
                yr = hint.season_year or active_yr
                bdir, manifest = self.state.store.ensure_bundle(
                    event_code=ev,
                    season_year=yr,
                    match_type=hint.match_type,
                    match_number=hint.match_number,
                    display_name=hint.match_id,
                    bundle_kind="match",
                )
                decision = SortDecision(
                    target_kind="match",
                    event_code=manifest.event_code,
                    season_year=manifest.season_year,
                    match_type=manifest.match_type,
                    match_number=manifest.match_number,
                    display_name=manifest.display_name,
                    event_dir=manifest.event_dir,
                    match_dir=manifest.match_dir,
                    bundle_id=manifest.bundle_id,
                    confidence="verified",
                    reason=f"Tagged video ({hint.source})",
                )
                return bdir, manifest, decision, captured_at

            if force_stage_reason is not None or active_lbl is None:
                bdir, manifest = self.state.ensure_staging_bundle()
                decision = SortDecision(
                    target_kind="staged",
                    event_code=manifest.event_code,
                    season_year=manifest.season_year,
                    display_name=manifest.display_name,
                    event_dir=manifest.event_dir,
                    match_dir=manifest.match_dir,
                    bundle_id=manifest.bundle_id,
                    confidence="needs_review",
                    reason=force_stage_reason or "No Active Match set",
                )
                return bdir, manifest, decision, captured_at

            if self.state.has_unresolved_staged_files():
                bdir, manifest = self.state.ensure_staging_bundle()
                decision = SortDecision(
                    target_kind="staged",
                    event_code=manifest.event_code,
                    season_year=manifest.season_year,
                    display_name=manifest.display_name,
                    event_dir=manifest.event_dir,
                    match_dir=manifest.match_dir,
                    bundle_id=manifest.bundle_id,
                    confidence="needs_review",
                    reason="Pending match triage",
                )
                return bdir, manifest, decision, captured_at

            bdir, manifest = self.state.ensure_active_match_bundle()
            now_utc = utc_now()
            old_fv = any(
                f.category == "field_video"
                and (now_utc - (f.ingested_at if f.ingested_at.tzinfo else f.ingested_at.replace(tzinfo=timezone.utc)))
                > timedelta(minutes=5)
                for f in manifest.files
            )
            if old_fv:
                bdir, manifest = self.state.ensure_staging_bundle()
                decision = SortDecision(
                    target_kind="staged",
                    event_code=manifest.event_code,
                    season_year=manifest.season_year,
                    display_name=manifest.display_name,
                    event_dir=manifest.event_dir,
                    match_dir=manifest.match_dir,
                    bundle_id=manifest.bundle_id,
                    confidence="needs_review",
                    reason=f"{active_lbl} already has field video — verify match",
                )
                return bdir, manifest, decision, captured_at

            decision = SortDecision(
                target_kind="match",
                event_code=manifest.event_code,
                season_year=manifest.season_year,
                match_type=manifest.match_type,
                match_number=manifest.match_number,
                display_name=manifest.display_name,
                event_dir=manifest.event_dir,
                match_dir=manifest.match_dir,
                bundle_id=manifest.bundle_id,
                confidence="verified",
                reason=f"Active match ({active_lbl})",
            )
            return bdir, manifest, decision, captured_at

    async def _pull_one(
        self,
        adapter: MediaIngestAdapter,
        dev: MediaDevice,
        clip: MediaClip,
        *,
        force_stage_reason: str | None = None,
    ) -> None:
        cfg = self.state.config
        media = self.state.media_state
        try:
            needed = clip.size_bytes * 2 if adapter.name == "adb" else clip.size_bytes
            ensure_disk_space(
                cfg.archive_dir,
                needed_bytes=needed,
                min_free_bytes=MIN_FREE_VIDEO_BYTES,
                label="Cart NVMe",
            )
        except DiskSpaceError as exc:
            self.state.invalidate_disk_usage_cache()
            media.status = "error"
            media.error = str(exc)
            media.detail = "Low disk space on Cart NVMe"
            await self.state.notify(force=True)
            raise
        local_src = Path(clip.remote_path) if adapter.name == "mass_storage" else None
        sidecar = (
            local_src.with_name(f"{local_src.stem}.match.json")
            if local_src is not None
            else None
        )
        hint = parse_video_match_label(clip.filename, sidecar_path=sidecar)
        bdir, manifest, decision, captured_at = await self._resolve_bundle_for_video(
            clip.filename,
            local_video_path=local_src,
            mtime_epoch=clip.mtime_epoch,
            force_stage_reason=force_stage_reason,
            explicit_hint=hint,
        )

        target_name = self._build_target_filename(
            manifest.event_code,
            manifest.display_name,
            clip.filename,
            captured_at=captured_at,
            camera_view=hint.camera_view if hint is not None else None,
        )
        rel_path = f"video/{target_name}"
        dest = _unique_dest_path(safe_join(bdir, rel_path))
        rel_path = dest.relative_to(bdir).as_posix()

        media.status = "transferring"
        media.current_file = clip.filename
        media.bytes_done = 0
        media.bytes_total = clip.size_bytes
        media.progress_pct = 0.0
        media.error = None
        media.detail = f"Pulling {clip.filename}"
        await self.state.notify(force=True)

        loop = asyncio.get_running_loop()

        def _schedule_notify() -> None:
            if not loop.is_closed():
                loop.create_task(self.state.notify(force=False))

        def on_progress(done: int, total: int, speed_mbps: float) -> None:
            media.bytes_done = done
            media.bytes_total = total
            media.speed_mbps = round(speed_mbps, 2)
            media.progress_pct = round((done / total) * 100.0, 1) if total > 0 else 100.0
            media.eta_seconds = (
                round(((total - done) / (1024 * 1024)) / speed_mbps, 1)
                if speed_mbps > 0.05 and total > done
                else 0.0
            )
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_schedule_notify)
                except RuntimeError:
                    pass

        try:
            bytes_written, sha256 = await adapter.pull_clip(cfg, dev, clip, dest, on_progress)
        except OSError as exc:
            if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                self.state.invalidate_disk_usage_cache()
                media.status = "error"
                media.error = str(exc)
                media.detail = "Low disk space on Cart NVMe"
                await self.state.notify(force=True)
                if isinstance(exc, DiskSpaceError):
                    raise
                raise DiskSpaceError(str(exc), path=dest) from exc
            raise

        entry = BundleFileEntry(
            relative_path=rel_path,
            category="field_video",
            source_device=dev.device_id,
            original_filename=clip.filename,
            size_bytes=bytes_written,
            sha256=sha256,
            ingested_at=utc_now(),
            captured_at=captured_at,
            sort_confidence=decision.confidence,
            sort_reason=decision.reason,
            suggested_match_label=decision.suggested_match_label,
            suggested_event_code=decision.suggested_event_code,
            camera_view=hint.camera_view if hint is not None else None,
            title_card_seconds=hint.title_card_seconds if hint is not None else None,
            duration_seconds=hint.duration_seconds if hint is not None else None,
        )
        try:
            updated_manifest = self.state.store.record_file(bdir, entry)
        except OSError as exc:
            if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                await self._cleanup_empty_bundle_if_unused(
                    manifest.bundle_id, bdir, committed_dest=dest
                )
                self.state.invalidate_disk_usage_cache()
                media.status = "error"
                media.error = str(exc)
                media.detail = "Low disk space on Cart NVMe"
                await self.state.notify(force=True)
                if isinstance(exc, DiskSpaceError):
                    raise
                raise DiskSpaceError(str(exc), path=dest) from exc
            raise
        await self.state.ledger.mark_ingested(
            source_id=dev.device_id,
            original_name=clip.filename,
            size_bytes=bytes_written,
            mtime_epoch=clip.mtime_epoch,
            sha256=sha256,
            bundle_id=updated_manifest.bundle_id,
            relative_path=rel_path,
        )
        if decision.target_kind != "staged":
            await self.state.record_arrival(
                manifest=updated_manifest,
                relative_path=rel_path,
                filename=clip.filename,
                category="field_video",
                sort_confidence=decision.confidence,
                sort_reason=decision.reason,
                suggested_match_label=decision.suggested_match_label,
                captured_at=captured_at,
            )
            if self._on_video_ingested is not None:
                await self._on_video_ingested(updated_manifest.bundle_id, entry)
        media.files_completed += 1
        media.bytes_done = bytes_written
        media.progress_pct = 100.0

    def _build_duplicate_ack(
        self, row: dict[str, Any]
    ) -> dict[str, Any] | None:
        found = self.state.store.get_bundle(str(row["bundle_id"]))
        if found is None:
            return None
        bdir, manifest = found
        rel_path = str(row["relative_path"])
        orig_sha = str(row["sha256"])
        file_entry = next((f for f in manifest.files if f.relative_path == rel_path), None)
        transcoded = False
        if file_entry is None:
            # Handle pushed field_video replaced with sibling .mp4 by CartTranscodeWorker.
            mp4_rel = str(Path(rel_path).with_suffix(".mp4")).replace("\\", "/")
            cand = next((f for f in manifest.files if f.relative_path == mp4_rel), None)
            if cand is not None and cand.source_device.endswith(":ffmpeg"):
                file_entry = cand
                rel_path = mp4_rel
                transcoded = True
        if file_entry is None:
            return None
        try:
            target = safe_join(bdir, rel_path)
        except UnsafePathError:
            return None
        if not target.is_file():
            return None
        if file_entry.sha256.lower() != orig_sha.lower() and file_entry.source_device.endswith(
            ":ffmpeg"
        ):
            transcoded = True
        # Always echo the original ledger SHA-256 on duplicate ACK so Field Recorder's
        # ack check converges instead of retrying endlessly after Cart-side transcoding.
        return {
            "status": "duplicate",
            "deduplicated": True,
            "transcoded": transcoded,
            "bundle_id": manifest.bundle_id,
            "event_dir": manifest.event_dir,
            "display_name": manifest.display_name,
            "relative_path": rel_path,
            "sha256": orig_sha if transcoded else file_entry.sha256,
            "size_bytes": int(row["size_bytes"]) if transcoded else file_entry.size_bytes,
            "camera_view": file_entry.camera_view,
            "title_card_seconds": file_entry.title_card_seconds,
            "duration_seconds": file_entry.duration_seconds,
        }

    async def ingest_pushed_clip(
        self,
        filename: str,
        file_stream: BinaryIO,
        *,
        metadata: dict[str, Any] | None = None,
        expected_size: int | None = None,
        expected_sha256: str | None = None,
        source_device: str = "field-recorder",
    ) -> dict[str, Any]:
        """Ingest a field-side clip pushed over LAN HTTP with SHA-256 verification and ACK."""
        meta = metadata or {}
        raw_sha = expected_sha256 or meta.get("sha256")
        norm_sha256: str | None = None
        if raw_sha is not None and str(raw_sha).strip():
            cand = str(raw_sha).strip().lower()
            if not _SHA256_HEX_RE.match(cand):
                raise ValueError("Invalid SHA-256 digest format (expected 64 hex characters).")
            norm_sha256 = cand

        effective_device = str(meta.get("device_id") or source_device).strip() or "field-recorder"
        if norm_sha256 is not None:
            dup = await self.state.ledger.get_ingested_by_sha256(norm_sha256)
            if dup is not None:
                ack = self._build_duplicate_ack(dup)
                if ack is not None:
                    return ack
        elif expected_size is not None:
            dup = await self.state.ledger.get_ingested_record(effective_device, filename, expected_size)
            if dup is not None:
                ack = self._build_duplicate_ack(dup)
                if ack is not None:
                    return ack

        from frc_match_core.parser import normalize_match_type_and_number

        raw_type = str(meta.get("match_type") or "").strip().upper()
        raw_num = meta.get("match_number")
        parsed_num: int | None = None
        if raw_type and raw_num is not None and not isinstance(raw_num, bool):
            try:
                if isinstance(raw_num, float) and not raw_num.is_integer():
                    raise ValueError("non-integer float")
                if isinstance(raw_num, str) and not raw_num.strip().isdigit():
                    raise ValueError("non-integer string")
                norm_pair = normalize_match_type_and_number(raw_type, int(raw_num))
                if norm_pair is not None:
                    raw_type, parsed_num = norm_pair
            except (TypeError, ValueError):
                parsed_num = None
        if (raw_type not in ("P", "Q", "E") or parsed_num is None) and isinstance(
            meta.get("match_label"), str
        ):
            parsed_manual = parse_manual_match_label(meta["match_label"])
            if parsed_manual is not None:
                raw_type, parsed_num = parsed_manual

        raw_ev = str(meta.get("event_code") or "").strip()
        valid_ev: str | None = None
        if raw_ev:
            try:
                valid_ev = validate_event_code(raw_ev.upper())
            except UnsafePathError:
                valid_ev = None

        raw_year = meta.get("season_year")
        season_year: int | None = None
        if raw_year is not None and not isinstance(raw_year, bool):
            try:
                yr_val = int(raw_year)
                if 2000 <= yr_val <= 2100:
                    season_year = yr_val
            except (TypeError, ValueError):
                season_year = None

        raw_view = meta.get("camera_view") or meta.get("view")
        camera_view = raw_view.strip() if isinstance(raw_view, str) and raw_view.strip() else None
        title_card_s = _parse_optional_float(
            meta.get("title_card_seconds"), min_value=0.0, strict_gt=False
        )
        duration_s = _parse_optional_float(
            meta.get("duration_seconds"), min_value=0.0, strict_gt=True
        )
        recorded_at = _parse_iso_utc(meta.get("recorded_at_utc"))

        explicit_hint: ParsedMatchHint | None = None
        if raw_type in ("P", "Q", "E") and parsed_num is not None:
            explicit_hint = ParsedMatchHint(
                match_type=raw_type,  # type: ignore[arg-type]
                match_number=parsed_num,
                event_code=valid_ev,
                season_year=season_year,
                source="sidecar",
                camera_view=camera_view,
                title_card_seconds=title_card_s,
                duration_seconds=duration_s,
                recorded_at_utc=recorded_at,
            )

        media = self.state.media_state
        try:
            ensure_disk_space(
                self.state.config.archive_dir,
                needed_bytes=expected_size or 0,
                min_free_bytes=MIN_FREE_VIDEO_BYTES,
                label="Cart NVMe",
            )
        except DiskSpaceError as exc:
            self.state.invalidate_disk_usage_cache()
            media.status = "error"
            media.current_file = filename
            media.error = str(exc)
            media.detail = "Low disk space on Cart NVMe"
            await self.state.notify(force=True)
            raise
        bdir, manifest, decision, captured_at = await self._resolve_bundle_for_video(
            filename,
            explicit_hint=explicit_hint,
        )
        if explicit_hint is None and recorded_at is not None:
            captured_at = recorded_at
        effective_view = camera_view or (
            explicit_hint.camera_view if explicit_hint is not None else None
        )
        target_name = self._build_target_filename(
            manifest.event_code,
            manifest.display_name,
            filename,
            captured_at=captured_at,
            camera_view=effective_view,
        )
        rel_path = f"video/{target_name}"
        dest = _unique_dest_path(safe_join(bdir, rel_path))
        rel_path = dest.relative_to(bdir).as_posix()

        media.connected = True
        media.name = effective_device
        media.status = "transferring"
        media.current_file = filename
        media.bytes_done = 0
        media.bytes_total = expected_size or 0
        media.progress_pct = 0.0
        media.error = None
        media.detail = f"Receiving {filename} from Field Recorder"
        await self.state.notify(force=True)

        def _write() -> tuple[int, str]:
            try:
                file_stream.seek(0)
            except Exception:
                pass
            max_bytes = 20 * 1024 * 1024 * 1024
            total_written = 0
            with StreamingAtomicWriter(dest, expected_size=expected_size) as writer:
                while chunk := file_stream.read(1024 * 1024):
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise ValueError("Field video exceeds maximum allowed size (20 GB).")
                    writer.write(chunk)
            return writer.bytes_written, writer.sha256

        try:
            bytes_written, sha256 = await asyncio.to_thread(_write)
        except Exception as exc:
            await self._cleanup_empty_bundle_if_unused(
                manifest.bundle_id, bdir, committed_dest=None
            )
            is_low_disk = isinstance(exc, DiskSpaceError) or (
                isinstance(exc, OSError) and exc.errno == errno.ENOSPC
            )
            if is_low_disk:
                self.state.invalidate_disk_usage_cache()
            media.status = "error"
            media.error = str(exc)
            media.detail = (
                "Low disk space on Cart NVMe"
                if is_low_disk
                else f"Upload failed ({filename})"
            )
            await self.state.notify(force=True)
            raise
        if norm_sha256 is not None and sha256.lower() != norm_sha256:
            await self._cleanup_empty_bundle_if_unused(
                manifest.bundle_id, bdir, committed_dest=dest
            )
            media.status = "error"
            media.error = "SHA-256 checksum mismatch"
            media.detail = f"Rejected {filename} (checksum mismatch)"
            await self.state.notify(force=True)
            raise ValueError("SHA-256 checksum mismatch")

        entry = BundleFileEntry(
            relative_path=rel_path,
            category="field_video",
            source_device=effective_device,
            original_filename=filename,
            size_bytes=bytes_written,
            sha256=sha256,
            ingested_at=utc_now(),
            captured_at=captured_at,
            sort_confidence=decision.confidence,
            sort_reason=decision.reason,
            suggested_match_label=decision.suggested_match_label,
            suggested_event_code=decision.suggested_event_code,
            camera_view=effective_view,
            title_card_seconds=title_card_s,
            duration_seconds=duration_s,
        )
        try:
            updated_manifest = self.state.store.record_file(bdir, entry)
        except OSError as exc:
            is_low_disk = isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC
            if is_low_disk:
                await self._cleanup_empty_bundle_if_unused(
                    manifest.bundle_id, bdir, committed_dest=dest
                )
                self.state.invalidate_disk_usage_cache()
                media.status = "error"
                media.error = str(exc)
                media.detail = "Low disk space on Cart NVMe"
                await self.state.notify(force=True)
            raise
        await self.state.ledger.mark_ingested(
            source_id=effective_device,
            original_name=filename,
            size_bytes=bytes_written,
            mtime_epoch=time.time(),
            sha256=sha256,
            bundle_id=updated_manifest.bundle_id,
            relative_path=rel_path,
        )
        if decision.target_kind != "staged":
            await self.state.record_arrival(
                manifest=updated_manifest,
                relative_path=rel_path,
                filename=filename,
                category="field_video",
                sort_confidence=decision.confidence,
                sort_reason=decision.reason,
                suggested_match_label=decision.suggested_match_label,
                captured_at=captured_at,
            )
            if self._on_video_ingested is not None:
                await self._on_video_ingested(updated_manifest.bundle_id, entry)
        media.files_completed += 1
        media.bytes_done = bytes_written
        media.bytes_total = bytes_written
        media.progress_pct = 100.0
        media.status = "complete"
        media.detail = f"{updated_manifest.display_name} received from Field Recorder"
        self.state.shuttle_sync_event.set()
        await self.state.notify(force=True)
        return {
            "status": "ingested",
            "deduplicated": False,
            "bundle_id": updated_manifest.bundle_id,
            "event_dir": updated_manifest.event_dir,
            "display_name": updated_manifest.display_name,
            "relative_path": rel_path,
            "sha256": sha256,
            "size_bytes": bytes_written,
            "camera_view": effective_view,
            "title_card_seconds": title_card_s,
            "duration_seconds": duration_s,
        }

    async def _cleanup_empty_bundle_if_unused(
        self, bundle_id: str, bdir: Path, *, committed_dest: Path | None = None
    ) -> None:
        if committed_dest is not None:
            try:
                committed_dest.unlink(missing_ok=True)
            except OSError:
                pass
        async with self.state.session_lock:
            def _check_and_delete() -> None:
                current = self.state.store.get_bundle(bundle_id)
                if current is None:
                    return
                cur_manifest = current[1]
                if (
                    cur_manifest.files
                    or cur_manifest.bundle_kind == "staged"
                    or cur_manifest.event_code == "_STAGING"
                ):
                    return
                if bdir.exists() and any(
                    p.is_file() and p.name != "manifest.json" for p in bdir.rglob("*")
                ):
                    return
                self.state.store.delete_bundle(bundle_id)

            await asyncio.to_thread(_check_and_delete)

    async def ingest_uploaded_stream(
        self, filename: str, file_stream: BinaryIO, expected_size: int | None = None
    ) -> BundleFileEntry:
        """Fallback HTTP upload endpoint handler for field video."""
        media = self.state.media_state
        try:
            ensure_disk_space(
                self.state.config.archive_dir,
                needed_bytes=expected_size or 0,
                min_free_bytes=MIN_FREE_VIDEO_BYTES,
                label="Cart NVMe",
            )
        except DiskSpaceError as exc:
            self.state.invalidate_disk_usage_cache()
            media.status = "error"
            media.current_file = filename
            media.error = str(exc)
            media.detail = "Low disk space on Cart NVMe"
            await self.state.notify(force=True)
            raise
        bdir, manifest, decision, captured_at = await self._resolve_bundle_for_video(filename)
        target_name = self._build_target_filename(
            manifest.event_code, manifest.display_name, filename, captured_at=captured_at
        )
        rel_path = f"video/{target_name}"
        dest = _unique_dest_path(safe_join(bdir, rel_path))
        rel_path = dest.relative_to(bdir).as_posix()

        media.connected = True
        media.status = "transferring"
        media.current_file = filename
        media.detail = f"Uploading {filename}"
        await self.state.notify(force=True)

        def _write() -> tuple[int, str]:
            try:
                file_stream.seek(0)
            except Exception:
                pass
            with StreamingAtomicWriter(dest, expected_size=expected_size) as writer:
                while chunk := file_stream.read(1024 * 1024):
                    writer.write(chunk)
            return writer.bytes_written, writer.sha256

        try:
            bytes_written, sha256 = await asyncio.to_thread(_write)
        except Exception as exc:
            await self._cleanup_empty_bundle_if_unused(
                manifest.bundle_id, bdir, committed_dest=None
            )
            is_low_disk = isinstance(exc, DiskSpaceError) or (
                isinstance(exc, OSError) and exc.errno == errno.ENOSPC
            )
            if is_low_disk:
                self.state.invalidate_disk_usage_cache()
            media.status = "error"
            media.error = str(exc)
            media.detail = (
                "Low disk space on Cart NVMe"
                if is_low_disk
                else f"Upload failed ({filename})"
            )
            await self.state.notify(force=True)
            raise
        entry = BundleFileEntry(
            relative_path=rel_path,
            category="field_video",
            source_device="http-upload",
            original_filename=filename,
            size_bytes=bytes_written,
            sha256=sha256,
            ingested_at=utc_now(),
            captured_at=captured_at,
            sort_confidence=decision.confidence,
            sort_reason=decision.reason,
            suggested_match_label=decision.suggested_match_label,
            suggested_event_code=decision.suggested_event_code,
        )
        try:
            updated_manifest = self.state.store.record_file(bdir, entry)
        except OSError as exc:
            is_low_disk = isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC
            if is_low_disk:
                await self._cleanup_empty_bundle_if_unused(
                    manifest.bundle_id, bdir, committed_dest=dest
                )
                self.state.invalidate_disk_usage_cache()
                media.status = "error"
                media.error = str(exc)
                media.detail = "Low disk space on Cart NVMe"
                await self.state.notify(force=True)
            raise
        if decision.target_kind != "staged":
            await self.state.record_arrival(
                manifest=updated_manifest,
                relative_path=rel_path,
                filename=filename,
                category="field_video",
                sort_confidence=decision.confidence,
                sort_reason=decision.reason,
                suggested_match_label=decision.suggested_match_label,
                captured_at=captured_at,
            )
            if self._on_video_ingested is not None:
                await self._on_video_ingested(updated_manifest.bundle_id, entry)
        media.files_completed += 1
        media.bytes_done = bytes_written
        media.bytes_total = bytes_written
        media.progress_pct = 100.0
        media.status = "complete"
        media.detail = "Upload complete · Safe to review"
        self.state.shuttle_sync_event.set()
        await self.state.notify(force=True)
        return entry

    async def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as exc:
                logger.exception("MediaIngestWorker error: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.state.config.probe_interval_seconds
                )
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
