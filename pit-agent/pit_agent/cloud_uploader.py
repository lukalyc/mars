"""Priority-ordered rclone Google Shared Drive upload worker with retry backoff."""

from __future__ import annotations

import asyncio
import itertools
import logging
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from frc_match_core import (
    BundleStore,
    MatchManifest,
    TransferLedger,
    compute_file_sha256,
)
from frc_match_core.storage import UnsafePathError, safe_join, safe_path_segment

from .config import PitConfig
from .sync_engine import PitLiveStatus

logger = logging.getLogger(__name__)


def priority_for_file(category: str, relative_path: str) -> int:
    """Return 3-tier upload priority (lower number uploads first).

    Tier 1: `.wpilog` telemetry logs and `manifest.json`
    Tier 2: Field-side match video
    Tier 3: Limelight clips (.mp4 before .avi), manifests, bootlogs
    """
    if category in ("robot_log", "hoot_log", "ds_log") or relative_path == "manifest.json":
        return 10
    if category == "field_video":
        return 20
    if category == "limelight_video" and relative_path.lower().endswith(".mp4"):
        return 30
    if category == "limelight_video":
        return 35
    return 40


@dataclass(order=True)
class _QueuedUpload:
    priority: int
    seq: int
    bundle_id: str = field(compare=False)
    event_dir: str = field(compare=False)
    match_dir: str = field(compare=False)
    local_path: Path = field(compare=False)
    relative_path: str = field(compare=False)
    sha256: str = field(compare=False)
    attempt: int = field(default=0, compare=False)


UploadExecutor = Callable[[Path, str], Awaitable[None]]
_RCLONE_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)%")


class CloudUploadWorker:
    """Uploads match bundles to Google Shared Drive in strict priority order via `rclone`."""

    def __init__(
        self,
        config: PitConfig,
        store: BundleStore,
        ledger: TransferLedger,
        status: PitLiveStatus,
        *,
        upload_executor: UploadExecutor | None = None,
        on_status_change: Callable[[], Awaitable[None]] | None = None,
        reprobe_interval_seconds: float = 30.0,
    ) -> None:
        self.config = config
        self.store = store
        self.ledger = ledger
        self.status = status
        self._upload_executor = upload_executor
        self._on_status_change = on_status_change
        self._reprobe_interval_seconds = reprobe_interval_seconds
        self._last_reprobe_mono = time.monotonic()
        self._queue: asyncio.PriorityQueue[_QueuedUpload] = asyncio.PriorityQueue()
        self._enqueued_keys: set[tuple[str, str, str]] = set()
        self._failed_keys: set[tuple[str, str]] = set()
        self._seq = itertools.count()
        self._stop_event = asyncio.Event()
        self.status.rclone_available = self.is_rclone_available()

    def resolved_rclone_path(self) -> str | None:
        return shutil.which(self.config.rclone_executable)

    def is_rclone_available(self) -> bool:
        if not self.config.rclone_enabled or not self.config.rclone_remote.strip():
            return False
        return bool(self._upload_executor is not None or self.resolved_rclone_path())

    async def recheck_rclone(self, *, force_notify: bool = False) -> bool:
        now_avail = self.is_rclone_available()
        prev = self.status.rclone_available
        self.status.rclone_available = now_avail
        self._last_reprobe_mono = time.monotonic()
        if not prev and now_avail:
            queued = await self.enqueue_all_pending()
            logger.info(
                "rclone became available: rclone_path=%s queued=%d",
                self.resolved_rclone_path(),
                queued,
            )
        if now_avail != prev or force_notify:
            if self._on_status_change:
                await self._on_status_change()
        return now_avail

    def remote_dest_path(self, event_dir: str, match_dir: str, relative_path: str) -> str:
        remote = self.config.rclone_remote.rstrip("/")
        root = self.config.rclone_root_folder.strip("/")
        rel = relative_path.replace("\\", "/").lstrip("/")
        # Names come from the Cart manifest: keep uploads inside the configured Drive folder
        for part in [event_dir, match_dir, *rel.split("/")]:
            safe_path_segment(part)
        if root:
            return f"{remote}/{root}/{event_dir}/{match_dir}/{rel}"
        return f"{remote}/{event_dir}/{match_dir}/{rel}"

    async def enqueue_bundle(self, bundle_dir: Path, manifest: MatchManifest) -> int:
        if not self.config.rclone_enabled:
            return 0
        added = 0
        for entry in manifest.files:
            try:
                local_file = safe_join(bundle_dir, entry.relative_path)
            except UnsafePathError:
                logger.warning("Skipping unsafe cloud upload path in %s: %r", manifest.bundle_id, entry.relative_path)
                continue
            if not local_file.is_file():
                continue
            if await self.ledger.is_synced(
                manifest.bundle_id, entry.relative_path, "google_drive", entry.sha256
            ):
                continue
            key = (manifest.bundle_id, entry.relative_path, entry.sha256)
            if key in self._enqueued_keys:
                continue
            self._enqueued_keys.add(key)
            await self._queue.put(
                _QueuedUpload(
                    priority=priority_for_file(entry.category, entry.relative_path),
                    seq=next(self._seq),
                    bundle_id=manifest.bundle_id,
                    event_dir=manifest.event_dir,
                    match_dir=manifest.match_dir,
                    local_path=local_file,
                    relative_path=entry.relative_path,
                    sha256=entry.sha256,
                )
            )
            added += 1

        # Also queue manifest.json at Tier 1 (right after robot_log) so Web Portal sees metadata immediately
        manifest_path = bundle_dir / "manifest.json"
        if manifest_path.is_file():
            m_hash = await asyncio.to_thread(compute_file_sha256, manifest_path)
            key = (manifest.bundle_id, "manifest.json", m_hash)
            if key not in self._enqueued_keys and not await self.ledger.is_synced(
                manifest.bundle_id, "manifest.json", "google_drive", m_hash
            ):
                self._enqueued_keys.add(key)
                await self._queue.put(
                    _QueuedUpload(
                        priority=15,
                        seq=next(self._seq),
                        bundle_id=manifest.bundle_id,
                        event_dir=manifest.event_dir,
                        match_dir=manifest.match_dir,
                        local_path=manifest_path,
                        relative_path="manifest.json",
                        sha256=m_hash,
                    )
                )
                added += 1

        self.status.upload_pending_count = self._queue.qsize()
        if self._on_status_change:
            await self._on_status_change()
        return added

    async def enqueue_all_pending(self) -> int:
        total = 0
        for manifest in self.store.list_bundles():
            bdir = self.store.bundle_path(manifest.event_dir, manifest.match_dir)
            total += await self.enqueue_bundle(bdir, manifest)
        return total

    async def _run_rclone_copyto(self, local_path: Path, remote_dest: str) -> None:
        if self._upload_executor is not None:
            await self._upload_executor(local_path, remote_dest)
            return

        rclone_bin = shutil.which(self.config.rclone_executable)
        if rclone_bin is None:
            raise RuntimeError("rclone binary not found in PATH")

        proc = await asyncio.create_subprocess_exec(
            rclone_bin,
            "copyto",
            str(local_path),
            remote_dest,
            "--transfers=2",
            "--retries=2",
            "--stats=1s",
            "--stats-one-line",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        err_lines: list[str] = []
        if proc.stderr is not None:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                err_lines.append(line)
                if len(err_lines) > 25:
                    err_lines.pop(0)
                match = _RCLONE_PCT_RE.search(line)
                if match:
                    pct = float(match.group(1))
                    if self.status.upload_active_pct != pct:
                        self.status.upload_active_pct = pct
                        if self._on_status_change:
                            await self._on_status_change()
        if proc.stdout is not None:
            await proc.stdout.read()
        await proc.wait()
        if proc.returncode != 0:
            raise RuntimeError("\n".join(err_lines).strip() or f"rclone exit {proc.returncode}")

    async def process_next(self) -> bool:
        """Process a single highest-priority upload item. Returns False if queue is empty."""
        try:
            task = self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return False

        key = (task.bundle_id, task.relative_path, task.sha256)
        fail_key = (task.bundle_id, task.relative_path)
        self.status.upload_active_file = f"{task.bundle_id}/{task.relative_path}"
        self.status.upload_active_pct = None
        self.status.upload_pending_count = self._queue.qsize()
        if self._on_status_change:
            await self._on_status_change()

        remote_dest = self.remote_dest_path(task.event_dir, task.match_dir, task.relative_path)
        try:
            await self._run_rclone_copyto(task.local_path, remote_dest)
            await self.ledger.mark_sync_status(
                bundle_id=task.bundle_id,
                relative_path=task.relative_path,
                target="google_drive",
                sha256=task.sha256,
                status="complete",
                increment_attempts=True,
            )
            self._failed_keys.discard(fail_key)
            self.status.upload_failed_count = len(self._failed_keys)
            self.status.upload_completed_count += 1
            self.status.upload_last_error = None
            await self._refresh_bundle_cloud_status(task.bundle_id)
        except Exception as exc:
            err_msg = str(exc)
            logger.warning("Upload failed (%s): %s", task.relative_path, err_msg)
            self.status.upload_last_error = err_msg
            self._failed_keys.add(fail_key)
            self.status.upload_failed_count = len(self._failed_keys)
            await self.ledger.mark_sync_status(
                bundle_id=task.bundle_id,
                relative_path=task.relative_path,
                target="google_drive",
                sha256=task.sha256,
                status="failed",
                last_error=err_msg,
                increment_attempts=True,
            )
            self._enqueued_keys.discard(key)
            backoff = min(
                self.config.rclone_max_backoff_seconds,
                self.config.rclone_base_backoff_seconds * (3**task.attempt),
            )
            loop = asyncio.get_running_loop()
            loop.call_later(
                backoff,
                lambda t=task: loop.create_task(self._requeue_failed(t)),
            )
        finally:
            self.status.upload_active_file = None
            self.status.upload_active_pct = None
            self.status.upload_pending_count = self._queue.qsize()
            self._queue.task_done()
            if self._on_status_change:
                await self._on_status_change()
        return True

    async def _requeue_failed(self, prev: _QueuedUpload) -> None:
        if self._stop_event.is_set():
            return
        key = (prev.bundle_id, prev.relative_path, prev.sha256)
        if key in self._enqueued_keys:
            return
        self._enqueued_keys.add(key)
        await self._queue.put(
            _QueuedUpload(
                priority=prev.priority,
                seq=next(self._seq),
                bundle_id=prev.bundle_id,
                event_dir=prev.event_dir,
                match_dir=prev.match_dir,
                local_path=prev.local_path,
                relative_path=prev.relative_path,
                sha256=prev.sha256,
                attempt=prev.attempt + 1,
            )
        )
        self.status.upload_pending_count = self._queue.qsize()
        if self._on_status_change:
            await self._on_status_change()

    async def _refresh_bundle_cloud_status(self, bundle_id: str) -> None:
        found = self.store.get_bundle(bundle_id)
        if found is None:
            return
        _, manifest = found
        all_done = True
        for entry in manifest.files:
            if not await self.ledger.is_synced(
                bundle_id, entry.relative_path, "google_drive", entry.sha256
            ):
                all_done = False
                break
        if all_done and manifest.files:
            self.store.update_sync_state(bundle_id, google_drive="complete")

    async def drain_queue(self) -> int:
        """Synchronously process all currently queued items in strict priority order."""
        count = 0
        while await self.process_next():
            count += 1
        return count

    async def run(self) -> None:
        queued = await self.enqueue_all_pending()
        self.status.rclone_available = self.is_rclone_available()
        self._last_reprobe_mono = time.monotonic()
        rclone_path = self.resolved_rclone_path()
        log_fn = (
            logger.warning
            if self.config.rclone_enabled and not self.status.rclone_available
            else logger.info
        )
        log_fn(
            "CloudUploadWorker startup: rclone_enabled=%s rclone_available=%s rclone_path=%s remote=%s queued=%d",
            self.config.rclone_enabled,
            self.status.rclone_available,
            rclone_path,
            self.config.rclone_remote,
            queued,
        )
        while not self._stop_event.is_set():
            if (time.monotonic() - self._last_reprobe_mono) >= self._reprobe_interval_seconds:
                await self.recheck_rclone()
            did_work = await self.process_next() if self.status.rclone_available else False
            if not did_work:
                wait_timeout = min(1.0, max(0.01, self._reprobe_interval_seconds))
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=wait_timeout)
                except asyncio.TimeoutError:
                    pass

    def stop(self) -> None:
        self._stop_event.set()
