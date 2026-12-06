"""Background FFmpeg worker converting Limelight MJPEG `.avi` clips to web-ready `.mp4`."""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path

from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    compute_file_sha256,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import UnsafePathError, safe_join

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
    ) -> None:
        self.config = config
        self.store = store
        self.status = status
        self._on_mp4_ready = on_mp4_ready
        self._on_status_change = on_status_change
        self._queue: asyncio.Queue[tuple[Path, str, BundleFileEntry]] = asyncio.Queue()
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
                await self._queue.put((bundle_dir, manifest.bundle_id, entry))
        self.status.ffmpeg_pending_count = self._queue.qsize()
        if self._on_status_change:
            await self._on_status_change()

    async def process_one(self, bundle_dir: Path, bundle_id: str, entry: BundleFileEntry) -> BundleFileEntry | None:
        ffmpeg_bin = shutil.which(self.config.ffmpeg_executable)
        self.status.ffmpeg_available = ffmpeg_bin is not None
        if ffmpeg_bin is None:
            return None

        dest_rel = str(Path(entry.relative_path).with_suffix(".mp4")).replace("\\", "/")
        try:
            src = safe_join(bundle_dir, entry.relative_path)
            dest = safe_join(bundle_dir, dest_rel)
        except UnsafePathError:
            return None
        if not src.is_file():
            return None
        part_dest = dest.parent / f".{dest.name}.part"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if part_dest.exists():
            part_dest.unlink(missing_ok=True)

        self.status.ffmpeg_active_file = src.name
        if self._on_status_change:
            await self._on_status_change()

        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            "-y",
            "-i",
            str(src),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(part_dest),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err_b = await proc.communicate()
        self.status.ffmpeg_active_file = None

        if proc.returncode != 0 or not part_dest.is_file():
            part_dest.unlink(missing_ok=True)
            logger.warning("FFmpeg transcode failed for %s: %s", src.name, err_b.decode(errors="replace"))
            return None

        part_dest.replace(dest)
        sha256 = await asyncio.to_thread(compute_file_sha256, dest)
        mp4_entry = BundleFileEntry(
            relative_path=dest_rel,
            category="limelight_video",
            source_device=f"{entry.source_device}:ffmpeg",
            original_filename=dest.name,
            size_bytes=dest.stat().st_size,
            sha256=sha256,
            ingested_at=utc_now(),
        )
        updated_manifest = self.store.record_file(bundle_dir, mp4_entry)
        if self._on_mp4_ready is not None:
            await self._on_mp4_ready(bundle_dir, updated_manifest, mp4_entry)
        return mp4_entry

    async def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                bundle_dir, bundle_id, entry = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            try:
                await self.process_one(bundle_dir, bundle_id, entry)
            except Exception as exc:
                logger.exception("PostProcessWorker failure: %s", exc)
            finally:
                self._queue.task_done()
                self.status.ffmpeg_pending_count = self._queue.qsize()
                if self._on_status_change:
                    await self._on_status_change()

    def stop(self) -> None:
        self._stop_event.set()
