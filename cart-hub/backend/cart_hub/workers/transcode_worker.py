"""Background FFmpeg worker on Cart Hub normalizing Limelight `.avi` and HDR/HEVC field videos.

Running conversion on the Cart PC ensures driver debrief tablets receive directly playable
H.264 (`yuv420p`) `.mp4` clips over Gigabit Ethernet, while never blocking
`robot_safe_to_power_off` once raw files are safely verified on Cart NVMe.

Policy:
- `limelight_video` `.avi` stays **additive** (both `.avi` and `.mp4` remain in the bundle).
- `field_video` clips are probed via `ffprobe`: already-compliant SDR H.264 `yuv420p` `.mp4`
  clips are skipped untouched; HDR/HEVC/non-MP4 clips are transcoded to canonical BT.709 SDR
  H.264 `.mp4` and **replace** the raw file in the bundle so storage and Drive uploads do not
  double.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from frc_match_core import BundleEditOp, BundleFileEntry, MatchManifest, compute_file_sha256
from frc_match_core.models import utc_now
from frc_match_core.storage import (
    MIN_FREE_VIDEO_BYTES,
    DiskSpaceError,
    UnsafePathError,
    _replace_with_retry,
    ensure_disk_space,
    safe_join,
)
from frc_match_core.video_transcode import (
    VideoColorInfo,
    build_mp4_transcode_args,
    ffmpeg_supports_zscale_tonemap,
    mark_encoder_failed,
    needs_field_video_transcode,
    probe_video_color,
    resolve_video_encoder,
)

from ..state import CartRuntimeState

logger = logging.getLogger(__name__)

# Callable(src_file, part_mp4_dest) -> succeeded
TranscodeExecutor = Callable[[Path, Path], Awaitable[bool]]

FIELD_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"})

TranscodeClassification = Literal[
    "convertible",
    "already_converted",
    "already_queued",
    "not_convertible",
    "ffmpeg_unavailable",
    "bundle_missing",
]


class CartTranscodeWorker:
    """Converts Limelight `.avi` and non-compliant `field_video` clips to H.264 `.mp4` on Cart Hub."""

    DISK_RETRY_INTERVAL_SECONDS = 30.0

    def __init__(
        self,
        state: CartRuntimeState,
        *,
        transcode_executor: TranscodeExecutor | None = None,
    ) -> None:
        self.state = state
        self._transcode_executor = transcode_executor
        self._queue: asyncio.PriorityQueue[tuple[int, int, str, BundleFileEntry]] = (
            asyncio.PriorityQueue()
        )
        self._seq = itertools.count()
        self._queued_keys: set[tuple[str, str]] = set()
        self._queued_categories: dict[tuple[str, str], str] = {}
        self._in_flight_keys: set[tuple[str, str]] = set()
        self._clean_field_keys: set[tuple[str, str, str]] = set()
        self._queued_bundle_ids: list[str] = []
        self._active_bundle_id: str | None = None
        self._active_rel_path: str | None = None
        self._active_category: str | None = None
        self._disk_deferred: bool = False
        self._disk_deferred_needed_bytes: int = 0
        self._last_disk_retry_mono: float = 0.0
        self._stop_event = asyncio.Event()
        self._sync_status_fields()

    def is_ffmpeg_available(self) -> bool:
        if not self.state.config.ffmpeg_enabled:
            return False
        if self._transcode_executor is not None:
            return True
        return shutil.which(self.state.config.ffmpeg_executable) is not None

    @staticmethod
    def _is_limelight_avi(entry: BundleFileEntry) -> bool:
        return entry.category == "limelight_video" and entry.original_filename.lower().endswith(
            ".avi"
        )

    @staticmethod
    def _is_field_video(entry: BundleFileEntry) -> bool:
        if entry.category != "field_video":
            return False
        ext = Path(entry.relative_path or entry.original_filename).suffix.lower()
        return ext in FIELD_VIDEO_EXTENSIONS

    @classmethod
    def _is_convertible_entry(cls, entry: BundleFileEntry) -> bool:
        if cls._is_limelight_avi(entry):
            return True
        if cls._is_field_video(entry) and not entry.source_device.endswith(":ffmpeg"):
            return True
        return False

    @staticmethod
    def _priority_for_entry(entry: BundleFileEntry) -> int:
        # Fast Limelight .avi clips always run ahead of large 4K60 field_video clips.
        return 0 if entry.category == "limelight_video" else 1

    @staticmethod
    def _mp4_relative_path(entry: BundleFileEntry) -> str:
        """Sibling `.mp4` path this entry would transcode into (POSIX separators)."""
        return str(Path(entry.relative_path).with_suffix(".mp4")).replace("\\", "/")

    def _resolve_bundle(
        self, bundle_id: str, entry: BundleFileEntry
    ) -> tuple[Path, MatchManifest] | None:
        """Locate the bundle directory, following provisional -> active match merges by SHA-256."""
        found = self.state.store.get_bundle(bundle_id)
        if found is not None:
            return found
        for manifest in self.state.store.list_bundles():
            if any(
                f.sha256 == entry.sha256 and f.original_filename == entry.original_filename
                for f in manifest.files
            ):
                bdir = self.state.store.bundle_path(manifest.event_dir, manifest.match_dir)
                return bdir, manifest
        return None

    def pending_bundle_ids(self) -> list[str]:
        ids: list[str] = []
        if self._active_bundle_id:
            ids.append(self._active_bundle_id)
        for bid in self._queued_bundle_ids:
            if bid not in ids:
                ids.append(bid)
        return ids

    def pending_limelight_bundle_ids(self) -> list[str]:
        ids: list[str] = []
        if self._active_bundle_id and self._active_category == "limelight_video":
            ids.append(self._active_bundle_id)
        for (bid, _rel), cat in sorted(self._queued_categories.items()):
            if cat == "limelight_video" and bid not in ids:
                ids.append(bid)
        return ids

    def pending_field_file_refs(self) -> list[tuple[str, str]]:
        refs: set[tuple[str, str]] = set()
        for key, cat in self._queued_categories.items():
            if cat == "field_video":
                refs.add((key[0], key[1].replace("\\", "/")))
        if self._active_category == "field_video":
            for bid, rel in self._in_flight_keys:
                refs.add((bid, rel.replace("\\", "/")))
            if self._active_bundle_id and self._active_rel_path:
                refs.add((self._active_bundle_id, self._active_rel_path.replace("\\", "/")))
        return sorted(refs)

    def pending_file_refs(self) -> list[tuple[str, str]]:
        refs: set[tuple[str, str]] = set()
        for bid, rel in self._queued_keys:
            refs.add((bid, rel.replace("\\", "/")))
        for bid, rel in self._in_flight_keys:
            refs.add((bid, rel.replace("\\", "/")))
        if self._active_bundle_id and self._active_rel_path:
            refs.add((self._active_bundle_id, self._active_rel_path.replace("\\", "/")))
        return sorted(refs)

    def _sync_status_fields(self) -> None:
        self.state.ffmpeg_available = self.is_ffmpeg_available()
        self.state.ffmpeg_pending_count = self._queue.qsize()
        self.state.ffmpeg_pending_bundles = self.pending_bundle_ids()
        self.state.ffmpeg_pending_files = set(self.pending_file_refs())

    def _classify_entry(
        self, bundle_id: str, entry: BundleFileEntry
    ) -> tuple[TranscodeClassification, tuple[Path, MatchManifest] | None]:
        """Shared policy check returning the verdict plus the resolved bundle (if any)."""
        if self._is_field_video(entry) and entry.source_device.endswith(":ffmpeg"):
            return "already_converted", None
        if not self._is_convertible_entry(entry):
            return "not_convertible", None
        if not self.is_ffmpeg_available():
            return "ffmpeg_unavailable", None

        resolved = self._resolve_bundle(bundle_id, entry)
        if resolved is None:
            return "bundle_missing", None
        _, manifest = resolved

        if self._is_limelight_avi(entry):
            mp4_rel = self._mp4_relative_path(entry)
            if any(f.relative_path.replace("\\", "/") == mp4_rel for f in manifest.files):
                return "already_converted", resolved
        elif self._is_field_video(entry):
            norm_rel = entry.relative_path.replace("\\", "/")
            clean_key = (manifest.bundle_id, norm_rel, entry.sha256)
            if clean_key in self._clean_field_keys:
                return "already_converted", resolved
            mp4_rel = self._mp4_relative_path(entry)
            if mp4_rel != norm_rel and any(
                f.relative_path.replace("\\", "/") == mp4_rel
                and f.source_device.endswith(":ffmpeg")
                for f in manifest.files
            ):
                return "already_converted", resolved

        key = (manifest.bundle_id, entry.relative_path.replace("\\", "/"))
        if key in self._queued_keys or key in self._in_flight_keys:
            return "already_queued", resolved
        return "convertible", resolved

    def classify_entry(self, bundle_id: str, entry: BundleFileEntry) -> TranscodeClassification:
        """Read-only policy verdict for HTTP callers."""
        return self._classify_entry(bundle_id, entry)[0]

    async def enqueue_bundle_entry(self, bundle_id: str, entry: BundleFileEntry) -> bool:
        """Queue a Limelight `.avi` or non-compliant `field_video` for background MP4 transcoding."""
        outcome, resolved = self._classify_entry(bundle_id, entry)
        if outcome == "ffmpeg_unavailable":
            self._sync_status_fields()
            return False
        if outcome != "convertible" or resolved is None:
            return False
        bundle_dir, manifest = resolved
        if manifest.bundle_kind in ("staged", "unsorted"):
            return False

        norm_rel = entry.relative_path.replace("\\", "/")
        if self._is_field_video(entry) and self._transcode_executor is None:
            ffmpeg_bin = shutil.which(self.state.config.ffmpeg_executable)
            if ffmpeg_bin is None:
                self._sync_status_fields()
                return False
            try:
                src = safe_join(bundle_dir, norm_rel)
            except UnsafePathError:
                return False
            if not src.is_file():
                return False
            info = await probe_video_color(src, ffmpeg_bin=ffmpeg_bin, timeout_seconds=3.0)
            if not needs_field_video_transcode(src, info):
                if not info.probe_failed:
                    self._clean_field_keys.add((manifest.bundle_id, norm_rel, entry.sha256))
                return False

        key = (manifest.bundle_id, norm_rel)
        if key in self._queued_keys or key in self._in_flight_keys:
            return False

        self._queued_keys.add(key)
        self._queued_categories[key] = entry.category
        self._queued_bundle_ids.append(manifest.bundle_id)
        await self._queue.put(
            (self._priority_for_entry(entry), next(self._seq), manifest.bundle_id, entry)
        )
        self._sync_status_fields()
        await self.state.notify(force=True)
        return True

    async def enqueue_existing_pending(self) -> int:
        """Scan Cart archive and enqueue Limelight `.avi` and pending `field_video` clips."""
        if not self.is_ffmpeg_available():
            self._sync_status_fields()
            return 0
        added = 0
        for manifest in self.state.store.list_bundles():
            if manifest.bundle_kind in ("staged", "unsorted"):
                continue
            for entry in manifest.files:
                if await self.enqueue_bundle_entry(manifest.bundle_id, entry):
                    added += 1
        return added

    async def _execute_ffmpeg_cmd(self, cmd: list[str], src: Path, part_dest: Path) -> tuple[bool, str]:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        timeout = max(5.0, float(self.state.config.ffmpeg_timeout_seconds))
        try:
            _, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            part_dest.unlink(missing_ok=True)
            self.state.ffmpeg_last_error = f"FFmpeg timed out on {src.name} after {int(timeout)}s"
            logger.warning("Cart FFmpeg transcode timed out for %s after %ss", src.name, int(timeout))
            return False, "timeout"
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            part_dest.unlink(missing_ok=True)
            raise

        err_msg = err_b.decode(errors="replace").strip()
        if proc.returncode != 0 or not part_dest.is_file():
            return False, err_msg
        return True, ""

    async def _run_ffmpeg_subprocess(
        self,
        src: Path,
        part_dest: Path,
        *,
        is_field_video: bool = False,
        pre_probed_color: VideoColorInfo | None = None,
    ) -> bool:
        ffmpeg_bin = shutil.which(self.state.config.ffmpeg_executable)
        if ffmpeg_bin is None:
            return False

        color = pre_probed_color or await probe_video_color(src, ffmpeg_bin=ffmpeg_bin)
        supports_zscale = (
            await ffmpeg_supports_zscale_tonemap(ffmpeg_bin) if color.is_hdr else False
        )
        encoder = await resolve_video_encoder(ffmpeg_bin, self.state.config.video_encoder)
        cmd = build_mp4_transcode_args(
            ffmpeg_bin,
            src,
            part_dest,
            color,
            supports_zscale=supports_zscale,
            preset="veryfast",
            crf=23,
            encoder=encoder,
            map_audio=is_field_video,
        )
        ok, err_msg = await self._execute_ffmpeg_cmd(cmd, src, part_dest)
        if not ok and encoder != "libx264" and err_msg != "timeout":
            logger.warning(
                "Hardware encoder %s failed on %s (%s); demoting for session and retrying with libx264",
                encoder,
                src.name,
                err_msg[-200:],
            )
            mark_encoder_failed(ffmpeg_bin, encoder)
            part_dest.unlink(missing_ok=True)
            fallback_cmd = build_mp4_transcode_args(
                ffmpeg_bin,
                src,
                part_dest,
                color,
                supports_zscale=supports_zscale,
                preset="veryfast",
                crf=23,
                encoder="libx264",
                map_audio=is_field_video,
            )
            ok, err_msg = await self._execute_ffmpeg_cmd(fallback_cmd, src, part_dest)

        if not ok:
            if err_msg != "timeout":
                self.state.ffmpeg_last_error = f"FFmpeg failed on {src.name}: {err_msg[-240:]}"
                logger.warning("Cart FFmpeg transcode failed for %s: %s", src.name, err_msg)
            return False
        return True

    def _build_output_entry(
        self,
        source_entry: BundleFileEntry,
        *,
        effective_dest_rel: str,
        file_size: int,
        sha256: str,
        is_field_video: bool,
    ) -> BundleFileEntry:
        dest_name = Path(effective_dest_rel).name
        if is_field_video:
            orig_stem = Path(source_entry.original_filename).stem
            new_orig_name = (
                source_entry.original_filename
                if source_entry.original_filename.lower().endswith(".mp4")
                else f"{orig_stem}.mp4"
            )
            return source_entry.model_copy(
                update={
                    "relative_path": effective_dest_rel,
                    "source_device": (
                        source_entry.source_device
                        if source_entry.source_device.endswith(":ffmpeg")
                        else f"{source_entry.source_device}:ffmpeg"
                    ),
                    "original_filename": new_orig_name,
                    "size_bytes": file_size,
                    "sha256": sha256,
                }
            )
        return BundleFileEntry(
            relative_path=effective_dest_rel,
            category="limelight_video",
            source_device=f"{source_entry.source_device}:ffmpeg",
            original_filename=dest_name,
            size_bytes=file_size,
            sha256=sha256,
            ingested_at=utc_now(),
        )

    @staticmethod
    def _sha256_and_size_with_retry(
        path: Path, *, attempts: int = 12, delay_s: float = 0.1
    ) -> tuple[str, int]:
        import time as _time

        last_exc: Exception | None = None
        for idx in range(max(1, attempts)):
            try:
                digest = compute_file_sha256(path)
                size = path.stat().st_size
                return digest, size
            except PermissionError as exc:
                last_exc = exc
                if idx + 1 >= attempts:
                    raise
                _time.sleep(delay_s)
        raise last_exc or PermissionError(f"Could not read {path}")

    def _delete_file_with_retry(
        self, bundle_id: str, relative_path: str, *, attempts: int = 8, delay_s: float = 0.1
    ) -> bool:
        import time as _time

        for idx in range(max(1, attempts)):
            try:
                return self.state.store.delete_file(bundle_id, relative_path)
            except PermissionError as exc:
                if idx + 1 >= attempts:
                    logger.warning(
                        "Could not remove replaced raw clip %s/%s (file locked): %s",
                        bundle_id,
                        relative_path,
                        exc,
                    )
                    return False
                _time.sleep(delay_s)
        return False

    def _claim_in_flight(self, bundle_id: str, entry: BundleFileEntry) -> tuple[str, str]:
        """Atomically move a queued key into in-flight before discarding queued state."""
        norm_rel = entry.relative_path.replace("\\", "/")
        key = (bundle_id, norm_rel)
        self._in_flight_keys.add(key)
        self._active_bundle_id = bundle_id
        self._active_rel_path = norm_rel
        self._active_category = entry.category
        self._queued_keys.discard(key)
        self._queued_categories.pop(key, None)
        if bundle_id in self._queued_bundle_ids:
            self._queued_bundle_ids.remove(bundle_id)
        return key

    async def process_one(
        self,
        bundle_id: str,
        entry: BundleFileEntry,
        *,
        already_claimed: bool = False,
    ) -> BundleFileEntry | None:
        norm_src_rel = entry.relative_path.replace("\\", "/")
        in_flight_keys: set[tuple[str, str]] = set()
        if already_claimed:
            in_flight_keys.add((bundle_id, norm_src_rel))
        else:
            initial_key = (bundle_id, norm_src_rel)
            in_flight_keys.add(initial_key)
            self._in_flight_keys.add(initial_key)
            self._active_bundle_id = bundle_id
            self._active_rel_path = norm_src_rel
            self._active_category = entry.category
            self._sync_status_fields()

        part_dest: Path | None = None
        try:
            if not self.is_ffmpeg_available():
                self._sync_status_fields()
                return None

            resolved = self._resolve_bundle(bundle_id, entry)
            if resolved is None:
                return None
            bundle_dir, manifest = resolved
            if (
                manifest.bundle_id != bundle_id
                and manifest.bundle_kind in ("staged", "unsorted")
            ):
                return None

            is_field = self._is_field_video(entry)
            matched_pre = next(
                (
                    f
                    for f in manifest.files
                    if f.relative_path.replace("\\", "/") == norm_src_rel
                    and (not entry.sha256 or f.sha256 == entry.sha256)
                ),
                None,
            )
            if matched_pre is None and manifest.bundle_id != bundle_id:
                matched_pre = next(
                    (
                        f
                        for f in manifest.files
                        if f.sha256 == entry.sha256
                        and f.original_filename == entry.original_filename
                    ),
                    None,
                )
            if matched_pre is None:
                return None

            effective_pre_rel = matched_pre.relative_path.replace("\\", "/")
            for extra_key in (
                (manifest.bundle_id, norm_src_rel),
                (manifest.bundle_id, effective_pre_rel),
            ):
                in_flight_keys.add(extra_key)
                self._in_flight_keys.add(extra_key)
            self._active_bundle_id = manifest.bundle_id
            self._active_rel_path = effective_pre_rel
            self._active_category = matched_pre.category
            self._sync_status_fields()

            dest_rel = str(Path(effective_pre_rel).with_suffix(".mp4")).replace("\\", "/")
            if not is_field and any(
                f.relative_path.replace("\\", "/") == dest_rel for f in manifest.files
            ):
                return None
            if is_field and matched_pre.source_device.endswith(":ffmpeg"):
                return None
            if (
                is_field
                and dest_rel != effective_pre_rel
                and any(f.relative_path.replace("\\", "/") == dest_rel for f in manifest.files)
            ):
                logger.info(
                    "Skipping field video transcode for %s/%s: sibling %s already exists",
                    manifest.bundle_id,
                    effective_pre_rel,
                    dest_rel,
                )
                return None

            try:
                src = safe_join(bundle_dir, effective_pre_rel)
                dest = safe_join(bundle_dir, dest_rel)
            except UnsafePathError:
                return None
            if not src.is_file():
                return None

            probed_color: VideoColorInfo | None = None
            if is_field and self._transcode_executor is None:
                ffmpeg_bin = shutil.which(self.state.config.ffmpeg_executable)
                if ffmpeg_bin is None:
                    return None
                probed_color = await probe_video_color(src, ffmpeg_bin=ffmpeg_bin)
                if probed_color.probe_timed_out:
                    self.state.ffmpeg_last_error = f"ffprobe timed out on {src.name}; retry later"
                    logger.warning("ffprobe timed out for %s; skipping without caching clean", src.name)
                    return None
                if not needs_field_video_transcode(src, probed_color):
                    if not probed_color.probe_failed:
                        self._clean_field_keys.add(
                            (manifest.bundle_id, effective_pre_rel, matched_pre.sha256)
                        )
                    return None

            try:
                src_size = src.stat().st_size
                ensure_disk_space(
                    dest.parent,
                    needed_bytes=src_size,
                    min_free_bytes=MIN_FREE_VIDEO_BYTES,
                    label="Cart NVMe",
                )
            except DiskSpaceError as exc:
                self._disk_deferred = True
                self._disk_deferred_needed_bytes = (
                    min(self._disk_deferred_needed_bytes, src_size)
                    if self._disk_deferred_needed_bytes > 0
                    else src_size
                )
                self._last_disk_retry_mono = time.monotonic()
                self.state.ffmpeg_last_error = "Low disk space on Cart NVMe; skipping conversion"
                logger.warning("Skipping transcode of %s: %s", src.name, exc)
                return None

            part_dest = dest.parent / f".{dest.name}.{uuid.uuid4().hex[:8]}.part"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if part_dest.exists():
                part_dest.unlink(missing_ok=True)

            self.state.ffmpeg_active_file = src.name
            self.state.ffmpeg_last_error = None
            self._sync_status_fields()
            await self.state.notify(force=True)

            if self._transcode_executor is not None:
                ok = await self._transcode_executor(src, part_dest)
            else:
                ok = await self._run_ffmpeg_subprocess(
                    src,
                    part_dest,
                    is_field_video=is_field,
                    pre_probed_color=probed_color,
                )

            if not ok or not part_dest.is_file():
                part_dest.unlink(missing_ok=True)
                return None

            post_resolved = self._resolve_bundle(manifest.bundle_id, entry)
            if post_resolved is None:
                part_dest.unlink(missing_ok=True)
                return None
            final_dir, final_manifest = post_resolved
            if (
                final_manifest.bundle_id != manifest.bundle_id
                and final_manifest.bundle_kind in ("staged", "unsorted")
            ):
                part_dest.unlink(missing_ok=True)
                return None

            matched_post = next(
                (
                    f
                    for f in final_manifest.files
                    if f.relative_path.replace("\\", "/") == effective_pre_rel
                    and (not entry.sha256 or f.sha256 == entry.sha256)
                ),
                None,
            )
            if matched_post is None and final_manifest.bundle_id != manifest.bundle_id:
                matched_post = next(
                    (
                        f
                        for f in final_manifest.files
                        if f.sha256 == entry.sha256
                        and f.original_filename == entry.original_filename
                    ),
                    None,
                )
            if matched_post is None:
                part_dest.unlink(missing_ok=True)
                return None

            effective_src_rel = matched_post.relative_path.replace("\\", "/")
            effective_dest_rel = str(Path(effective_src_rel).with_suffix(".mp4")).replace("\\", "/")
            same_path_replace = is_field and effective_dest_rel == effective_src_rel
            if (
                not same_path_replace
                and any(
                    f.relative_path.replace("\\", "/") == effective_dest_rel
                    for f in final_manifest.files
                )
            ):
                part_dest.unlink(missing_ok=True)
                return None
            try:
                post_src = safe_join(final_dir, effective_src_rel)
                final_dest = safe_join(final_dir, effective_dest_rel)
            except UnsafePathError:
                part_dest.unlink(missing_ok=True)
                return None
            if not post_src.is_file():
                part_dest.unlink(missing_ok=True)
                return None
            final_dest.parent.mkdir(parents=True, exist_ok=True)

            # Isolate replace PermissionError from post-replace hashing so a transient AV lock
            # after os.replace never leaves manifest.json with the stale pre-transcode SHA-256.
            try:
                await asyncio.to_thread(
                    _replace_with_retry,
                    part_dest,
                    final_dest,
                    attempts=12 if same_path_replace else 5,
                    delay_s=0.1 if same_path_replace else 0.05,
                )
            except PermissionError as exc:
                self.state.ffmpeg_last_error = (
                    f"Output locked replacing {final_dest.name}; retry later"
                )
                logger.warning("Could not replace %s (file locked): %s", final_dest, exc)
                part_dest.unlink(missing_ok=True)
                return None
            except FileNotFoundError:
                part_dest.unlink(missing_ok=True)
                return None

            try:
                sha256, file_size = await asyncio.to_thread(
                    self._sha256_and_size_with_retry, final_dest
                )
            except (PermissionError, FileNotFoundError) as exc:
                self.state.ffmpeg_last_error = (
                    f"Transcoded {final_dest.name} but could not verify hash ({exc})"
                )
                logger.warning("Post-replace hash read failed for %s: %s", final_dest, exc)
                return None

            pre_commit = self.state.store.get_bundle(final_manifest.bundle_id)
            if pre_commit is None:
                if not same_path_replace:
                    final_dest.unlink(missing_ok=True)
                return None
            commit_dir, commit_manifest = pre_commit
            try:
                commit_src = safe_join(commit_dir, effective_src_rel)
            except UnsafePathError:
                if not same_path_replace:
                    final_dest.unlink(missing_ok=True)
                return None
            if (
                not any(
                    f.relative_path.replace("\\", "/") == effective_src_rel
                    and (not entry.sha256 or f.sha256 == entry.sha256)
                    for f in commit_manifest.files
                )
                or not commit_src.is_file()
            ):
                if not same_path_replace:
                    final_dest.unlink(missing_ok=True)
                return None
            if (
                not same_path_replace
                and any(
                    f.relative_path.replace("\\", "/") == effective_dest_rel
                    for f in commit_manifest.files
                )
            ):
                return None

            old_sha = matched_post.sha256
            mp4_entry = self._build_output_entry(
                matched_post,
                effective_dest_rel=effective_dest_rel,
                file_size=file_size,
                sha256=sha256,
                is_field_video=is_field,
            )
            try:
                self.state.store.record_file(commit_dir, mp4_entry)
            except FileNotFoundError:
                if not same_path_replace:
                    final_dest.unlink(missing_ok=True)
                return None

            # Only field_video replaces raw input; Limelight .avi stays additive.
            if is_field and not same_path_replace:
                deleted = await asyncio.to_thread(
                    self._delete_file_with_retry, commit_manifest.bundle_id, effective_src_rel
                )
                if deleted:
                    await self.state.ledger.record_edit(
                        BundleEditOp(
                            op_id=uuid.uuid4().hex,
                            origin="cart",
                            op_type="delete_file",
                            src_bundle_id=commit_manifest.bundle_id,
                            src_relative_path=effective_src_rel,
                            file_sha256=old_sha,
                        )
                    )

            self.state.shuttle_sync_event.set()
            logger.info(
                "Cart converted %s clip %s -> %s (%.1f MB) in %s",
                "field" if is_field else "Limelight",
                src.name,
                final_dest.name,
                mp4_entry.size_bytes / (1024 * 1024),
                commit_manifest.bundle_id,
            )
            return mp4_entry
        finally:
            for k in in_flight_keys:
                self._in_flight_keys.discard(k)
            if part_dest is not None:
                part_dest.unlink(missing_ok=True)
            self._active_bundle_id = None
            self._active_rel_path = None
            self._active_category = None
            self.state.ffmpeg_active_file = None
            self._sync_status_fields()
            try:
                await self.state.notify(force=True)
            except asyncio.CancelledError:
                pass

    async def drain_once(self) -> int:
        """Process all currently queued transcode jobs synchronously (useful for tests)."""
        converted = 0
        while not self._queue.empty():
            _prio, _seq, bundle_id, entry = self._queue.get_nowait()
            self._claim_in_flight(bundle_id, entry)
            try:
                res = await self.process_one(bundle_id, entry, already_claimed=True)
                if res is not None:
                    converted += 1
            finally:
                self._queue.task_done()
                self._sync_status_fields()
        return converted

    async def maybe_retry_disk_deferred(self) -> int:
        """Re-enqueue pending transcodes once Cart NVMe recovers free space."""
        if not self._disk_deferred or not self._queue.empty():
            return 0
        now = time.monotonic()
        if (now - self._last_disk_retry_mono) < self.DISK_RETRY_INTERVAL_SECONDS:
            return 0
        self._last_disk_retry_mono = now
        try:
            ensure_disk_space(
                self.state.store.root,
                needed_bytes=self._disk_deferred_needed_bytes,
                min_free_bytes=MIN_FREE_VIDEO_BYTES,
                label="Cart NVMe",
            )
        except (DiskSpaceError, OSError):
            return 0
        queued = await self.enqueue_existing_pending()
        self._disk_deferred = False
        self._disk_deferred_needed_bytes = 0
        if (
            queued == 0
            and self.state.ffmpeg_last_error == "Low disk space on Cart NVMe; skipping conversion"
        ):
            self.state.ffmpeg_last_error = None
            await self.state.notify(force=True)
        return queued

    async def run(self) -> None:
        await self.enqueue_existing_pending()
        while not self._stop_event.is_set():
            try:
                _prio, _seq, bundle_id, entry = await asyncio.wait_for(
                    self._queue.get(), timeout=1.0
                )
            except asyncio.TimeoutError:
                if self._stop_event.is_set():
                    break
                try:
                    await self.maybe_retry_disk_deferred()
                except Exception as exc:
                    logger.exception("CartTranscodeWorker disk retry failure: %s", exc)
                continue
            self._claim_in_flight(bundle_id, entry)
            try:
                await self.process_one(bundle_id, entry, already_claimed=True)
            except Exception as exc:
                self.state.ffmpeg_last_error = str(exc)
                logger.exception("CartTranscodeWorker failure: %s", exc)
            finally:
                self._queue.task_done()
                self._sync_status_fields()
                await self.state.notify(force=True)

    def stop(self) -> None:
        self._stop_event.set()
