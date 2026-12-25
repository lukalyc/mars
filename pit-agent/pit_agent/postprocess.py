"""Background FFmpeg worker converting Limelight MJPEG `.avi` clips to web-ready `.mp4`."""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    compute_file_sha256,
)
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
    build_mp4_transcode_args,
    ffmpeg_supports_zscale_tonemap,
    mark_encoder_failed,
    probe_video_color,
    resolve_video_encoder,
)

from .config import PitConfig
from .sync_engine import PitLiveStatus

logger = logging.getLogger(__name__)


class PostProcessWorker:
    """Transcodes ingested Limelight `.avi` files to H.264 `.mp4` on the Pit PC."""

    def __init__(
        self,
        config: PitConfig,
        store: BundleStore,
        status: PitLiveStatus,
        *,
        on_mp4_ready: Callable[[Path, MatchManifest, BundleFileEntry], Awaitable[None]] | None = None,
        on_status_change: Callable[[], Awaitable[None]] | None = None,
        ffmpeg_timeout_seconds: float = 300.0,
    ) -> None:
        self.config = config
        self.store = store
        self.status = status
        self._on_mp4_ready = on_mp4_ready
        self._on_status_change = on_status_change
        self._ffmpeg_timeout_seconds = max(5.0, float(ffmpeg_timeout_seconds))
        self._queue: asyncio.Queue[tuple[Path, str, BundleFileEntry]] = asyncio.Queue()
        self._queued_keys: set[tuple[str, str]] = set()
        self._in_flight_keys: set[tuple[str, str]] = set()
        self._stop_event = asyncio.Event()
        self.status.ffmpeg_enabled = self.config.ffmpeg_enabled
        self.status.ffmpeg_available = self.is_ffmpeg_available()

    def is_ffmpeg_available(self) -> bool:
        return bool(self.config.ffmpeg_enabled and shutil.which(self.config.ffmpeg_executable))

    async def enqueue_bundle_entries(
        self, bundle_dir: Path, manifest: MatchManifest, entries: list[BundleFileEntry]
    ) -> None:
        if not self.config.ffmpeg_enabled:
            return
        for entry in entries:
            if entry.category == "limelight_video" and entry.original_filename.lower().endswith(".avi"):
                mp4_rel = str(Path(entry.relative_path).with_suffix(".mp4")).replace("\\", "/")
                if any(f.relative_path == mp4_rel for f in manifest.files):
                    continue
                key = (manifest.bundle_id, entry.relative_path)
                if key in self._queued_keys or key in self._in_flight_keys:
                    continue
                self._queued_keys.add(key)
                await self._queue.put((bundle_dir, manifest.bundle_id, entry))
        self.status.ffmpeg_pending_count = self._queue.qsize()
        if self._on_status_change:
            await self._on_status_change()

    async def process_one(self, bundle_dir: Path, bundle_id: str, entry: BundleFileEntry) -> BundleFileEntry | None:
        if not self.config.ffmpeg_enabled:
            return None
        ffmpeg_bin = shutil.which(self.config.ffmpeg_executable)
        self.status.ffmpeg_available = ffmpeg_bin is not None
        if ffmpeg_bin is None:
            return None

        resolved_pre = self.store.get_bundle(bundle_id)
        if resolved_pre is None:
            return None
        current_dir, current_manifest = resolved_pre

        norm_src_rel = entry.relative_path.replace("\\", "/")
        if not any(
            f.relative_path == norm_src_rel and (not entry.sha256 or f.sha256 == entry.sha256)
            for f in current_manifest.files
        ):
            return None

        dest_rel = str(Path(norm_src_rel).with_suffix(".mp4")).replace("\\", "/")
        if any(f.relative_path == dest_rel for f in current_manifest.files):
            return None

        try:
            src = safe_join(current_dir, norm_src_rel)
            dest = safe_join(current_dir, dest_rel)
        except UnsafePathError:
            return None
        if not src.is_file():
            return None

        try:
            ensure_disk_space(
                dest.parent,
                needed_bytes=src.stat().st_size,
                min_free_bytes=MIN_FREE_VIDEO_BYTES,
                label="Pit archive disk",
            )
        except DiskSpaceError as exc:
            logger.warning("Skipping Pit transcode of %s: %s", src.name, exc)
            return None

        in_flight_key = (bundle_id, entry.relative_path)
        self._in_flight_keys.add(in_flight_key)
        part_dest = dest.parent / f".{dest.name}.{uuid.uuid4().hex[:8]}.part"
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if part_dest.exists():
                part_dest.unlink(missing_ok=True)

            self.status.ffmpeg_active_file = src.name
            if self._on_status_change:
                await self._on_status_change()

            color = await probe_video_color(src, ffmpeg_bin=ffmpeg_bin)
            supports_zscale = (
                await ffmpeg_supports_zscale_tonemap(ffmpeg_bin) if color.is_hdr else False
            )
            encoder = await resolve_video_encoder(ffmpeg_bin, self.config.video_encoder)

            async def _run_encode(enc: str) -> tuple[int, bytes, bool]:
                cmd = build_mp4_transcode_args(
                    ffmpeg_bin,
                    src,
                    part_dest,
                    color,
                    supports_zscale=supports_zscale,
                    preset="veryfast",
                    crf=23,
                    encoder=enc,
                )
                sub = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    _, err_bytes = await asyncio.wait_for(
                        sub.communicate(), timeout=self._ffmpeg_timeout_seconds
                    )
                    return int(sub.returncode or 0), err_bytes, False
                except asyncio.TimeoutError:
                    try:
                        sub.kill()
                        await sub.wait()
                    except Exception:
                        pass
                    part_dest.unlink(missing_ok=True)
                    logger.warning(
                        "Pit FFmpeg transcode timed out for %s after %ss",
                        src.name,
                        int(self._ffmpeg_timeout_seconds),
                    )
                    return -1, b"", True
                except asyncio.CancelledError:
                    try:
                        sub.kill()
                        await sub.wait()
                    except Exception:
                        pass
                    part_dest.unlink(missing_ok=True)
                    raise

            rc, err_b, timed_out = await _run_encode(encoder)
            if timed_out:
                return None
            if (rc != 0 or not part_dest.is_file()) and encoder != "libx264":
                logger.warning(
                    "Pit hardware encoder %s failed for %s; demoting and retrying with libx264",
                    encoder,
                    src.name,
                )
                mark_encoder_failed(ffmpeg_bin, encoder)
                part_dest.unlink(missing_ok=True)
                rc, err_b, timed_out = await _run_encode("libx264")
                if timed_out:
                    return None

            if rc != 0 or not part_dest.is_file():
                part_dest.unlink(missing_ok=True)
                logger.warning(
                    "FFmpeg transcode failed for %s: %s",
                    src.name,
                    err_b.decode(errors="replace"),
                )
                return None

            resolved_post = self.store.get_bundle(bundle_id)
            if resolved_post is None:
                part_dest.unlink(missing_ok=True)
                return None
            final_dir, final_manifest = resolved_post
            try:
                post_src = safe_join(final_dir, norm_src_rel)
                final_dest = safe_join(final_dir, dest_rel)
            except UnsafePathError:
                part_dest.unlink(missing_ok=True)
                return None
            if (
                not any(
                    f.relative_path == norm_src_rel
                    and (not entry.sha256 or f.sha256 == entry.sha256)
                    for f in final_manifest.files
                )
                or not post_src.is_file()
                or any(f.relative_path == dest_rel for f in final_manifest.files)
            ):
                part_dest.unlink(missing_ok=True)
                return None
            final_dest.parent.mkdir(parents=True, exist_ok=True)

            try:
                await asyncio.to_thread(_replace_with_retry, part_dest, final_dest)
                sha256 = await asyncio.to_thread(compute_file_sha256, final_dest)
                file_size = final_dest.stat().st_size
            except FileNotFoundError:
                part_dest.unlink(missing_ok=True)
                return None

            pre_commit = self.store.get_bundle(bundle_id)
            if pre_commit is None:
                final_dest.unlink(missing_ok=True)
                return None
            commit_dir, commit_manifest = pre_commit
            try:
                commit_src = safe_join(commit_dir, norm_src_rel)
            except UnsafePathError:
                final_dest.unlink(missing_ok=True)
                return None
            if (
                not any(
                    f.relative_path == norm_src_rel
                    and (not entry.sha256 or f.sha256 == entry.sha256)
                    for f in commit_manifest.files
                )
                or not commit_src.is_file()
            ):
                final_dest.unlink(missing_ok=True)
                return None
            if any(f.relative_path == dest_rel for f in commit_manifest.files):
                return None

            mp4_entry = BundleFileEntry(
                relative_path=dest_rel,
                category="limelight_video",
                source_device=f"{entry.source_device}:ffmpeg",
                original_filename=final_dest.name,
                size_bytes=file_size,
                sha256=sha256,
                ingested_at=utc_now(),
            )
            try:
                updated_manifest = self.store.record_file(commit_dir, mp4_entry)
            except FileNotFoundError:
                final_dest.unlink(missing_ok=True)
                return None
            if self._on_mp4_ready is not None:
                await self._on_mp4_ready(commit_dir, updated_manifest, mp4_entry)
            return mp4_entry
        finally:
            self._in_flight_keys.discard(in_flight_key)
            self.status.ffmpeg_active_file = None
            part_dest.unlink(missing_ok=True)

    async def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                bundle_dir, bundle_id, entry = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            self._queued_keys.discard((bundle_id, entry.relative_path))
            try:
                await self.process_one(bundle_dir, bundle_id, entry)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("PostProcessWorker failure: %s", exc)
            finally:
                self._queue.task_done()
                self.status.ffmpeg_pending_count = self._queue.qsize()
                if self._on_status_change:
                    try:
                        await self._on_status_change()
                    except asyncio.CancelledError:
                        pass

    def stop(self) -> None:
        self._stop_event.set()
