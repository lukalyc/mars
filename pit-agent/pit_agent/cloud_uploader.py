"""Priority-ordered rclone Google Shared Drive upload worker with retry backoff."""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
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
    is_wpilog_overflow_segment,
    should_upload_to_drive,
)
from frc_match_core.storage import UnsafePathError, safe_join, safe_path_segment

from .config import PitConfig
from .sync_engine import PitLiveStatus

logger = logging.getLogger(__name__)


def priority_for_file(
    category: str,
    relative_path: str,
    original_filename: str | None = None,
) -> int:
    """Return upload priority tiers (lower number uploads first).

    Tier 1 (10): Primary `.wpilog`/`.wpilogxz`, `.hoot`, and DS logs (`manifest.json`
        in this helper; `enqueue_bundle` queues `manifest.json` at priority `15`)
    Tier 2 (20): Field-side match video
    Tier 2.5 (25): Overflow `.wpilog`/`.wpilogxz` segments (`.2+`)
    Tier 3 (30/35): Limelight clips (`.mp4` at `30`, `.avi` at `35`)
    Tier 4 (40): Other files (`limelight_manifest`, bootlogs)
    """
    filename = relative_path.replace("\\", "/").rsplit("/", 1)[-1]
    orig_name = (
        original_filename.replace("\\", "/").rsplit("/", 1)[-1]
        if original_filename
        else ""
    )
    if category in ("robot_log", "ds_log") and (
        is_wpilog_overflow_segment(filename)
        or (orig_name and is_wpilog_overflow_segment(orig_name))
    ):
        return 25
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
DeleteExecutor = Callable[[str, bool], Awaitable[None]]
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
        delete_executor: DeleteExecutor | None = None,
        on_status_change: Callable[[], Awaitable[None]] | None = None,
        reprobe_interval_seconds: float = 30.0,
    ) -> None:
        self.config = config
        self.store = store
        self.ledger = ledger
        self.status = status
        self._upload_executor = upload_executor
        self._delete_executor = delete_executor
        self._on_status_change = on_status_change
        self._reprobe_interval_seconds = reprobe_interval_seconds
        self._last_reprobe_mono = time.monotonic()
        self._queue: asyncio.PriorityQueue[_QueuedUpload] = asyncio.PriorityQueue()
        self._enqueued_keys: set[tuple[str, str, str]] = set()
        self._failed_keys: set[tuple[str, str]] = set()
        self._retry_timers: set[asyncio.TimerHandle] = set()
        self._retry_tasks: set[asyncio.Task[None]] = set()
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._consecutive_failures: int = 0
        self._cooldown_until_mono: float = 0.0
        self._seq = itertools.count()
        self._stop_event = asyncio.Event()
        self.status.rclone_enabled = self.config.rclone_enabled
        self.status.rclone_path = self.resolved_rclone_path()
        self.status.rclone_available = self.is_rclone_available()

    def _compute_backoff(self, attempt: int) -> float:
        """Compute bounded exponential retry delay without risking float OverflowError."""
        capped_exp = min(max(0, attempt), 16)
        return float(
            min(
                self.config.rclone_max_backoff_seconds,
                self.config.rclone_base_backoff_seconds * (3**capped_exp),
            )
        )

    def _is_task_still_eligible(self, task: _QueuedUpload) -> bool:
        """Return True iff the queued file still exists on disk and its bundle is uploadable."""
        if not task.local_path.is_file():
            return False
        found = self.store.get_bundle(task.bundle_id)
        if found is None:
            return False
        _, manifest = found
        if manifest.event_dir != task.event_dir or manifest.match_dir != task.match_dir:
            return False
        if not should_upload_to_drive(manifest):
            return False
        if task.relative_path != "manifest.json":
            if not any(f.relative_path == task.relative_path for f in manifest.files):
                return False
        return True

    def _local_remote_root(self) -> Path | None:
        raw = self.config.rclone_remote.strip()
        if raw.lower().startswith("local:"):
            base = raw[len("local:") :].strip()
            if base:
                return Path(base)
        return None

    def _resolve_local_remote_target(self, remote_dest: str) -> Path | None:
        root = self._local_remote_root()
        if root is None:
            return None
        prefix = self.config.rclone_remote.rstrip("/")
        if not remote_dest.startswith(prefix):
            return None
        rel = remote_dest[len(prefix) :].lstrip("/")
        if not rel:
            return root
        return safe_join(root, rel)

    def resolved_rclone_path(self) -> str | None:
        return shutil.which(self.config.rclone_executable)

    def resolved_rclone_config_path(self) -> str | None:
        configured = (self.config.rclone_config_file or "").strip()
        if configured:
            return configured
        env_cfg = os.environ.get("RCLONE_CONFIG", "").strip()
        if env_cfg:
            return env_cfg
        if os.name == "nt":
            program_data = os.environ.get("ProgramData") or r"C:\ProgramData"
            candidate = os.path.join(program_data, "Team118", "rclone.conf")
            if os.path.isfile(candidate):
                return candidate
        return None

    def _resolve_rclone_config_args(self) -> list[str]:
        cfg = self.resolved_rclone_config_path()
        return ["--config", cfg] if cfg else []

    def is_rclone_available(self) -> bool:
        if not self.config.rclone_enabled or not self.config.rclone_remote.strip():
            return False
        return bool(
            self._upload_executor is not None
            or self._local_remote_root() is not None
            or self.resolved_rclone_path()
        )

    async def recheck_rclone(self, *, force_notify: bool = False) -> bool:
        now_enabled = self.config.rclone_enabled
        now_path = self.resolved_rclone_path()
        now_avail = self.is_rclone_available()
        prev = self.status.rclone_available
        prev_enabled = self.status.rclone_enabled
        prev_path = self.status.rclone_path
        self.status.rclone_enabled = now_enabled
        self.status.rclone_path = now_path
        self.status.rclone_available = now_avail
        self._last_reprobe_mono = time.monotonic()
        if not prev and now_avail:
            self._consecutive_failures = 0
            self._cooldown_until_mono = 0.0
            queued = await self.enqueue_all_pending()
            logger.info(
                "rclone became available: rclone_path=%s queued=%d",
                now_path,
                queued,
            )
        if now_avail != prev or now_enabled != prev_enabled or now_path != prev_path or force_notify:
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

    def refresh_review_counts(self, bundles: list[MatchManifest] | None = None) -> None:
        source_bundles = bundles if bundles is not None else self.store.list_bundles()
        active = [m for m in source_bundles if m.files]
        self.status.needs_review_count = sum(
            1
            for m in active
            if m.drive_approval == "pending_review"
            or any(f.sort_confidence == "needs_review" for f in m.files)
        )
        self.status.local_only_count = sum(
            1 for m in active if m.drive_approval == "local_only" or m.bundle_kind == "test"
        )

    async def enqueue_bundle(self, bundle_dir: Path, manifest: MatchManifest) -> int:
        self.refresh_review_counts()
        if not self.config.rclone_enabled:
            return 0
        if not should_upload_to_drive(manifest):
            if self._on_status_change:
                await self._on_status_change()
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
                    priority=priority_for_file(
                        entry.category,
                        entry.relative_path,
                        entry.original_filename,
                    ),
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

    async def _run_rclone_delete(self, remote_dest: str, *, is_dir: bool = False) -> None:
        if self._delete_executor is not None:
            await self._delete_executor(remote_dest, is_dir)
            return
        local_target = self._resolve_local_remote_target(remote_dest)
        if local_target is not None:
            def _local_del() -> None:
                if is_dir:
                    shutil.rmtree(local_target, ignore_errors=True)
                else:
                    local_target.unlink(missing_ok=True)
                parent = local_target.parent
                local_root = self._local_remote_root()
                if (
                    local_root is not None
                    and parent.exists()
                    and parent != local_root
                    and not any(parent.iterdir())
                ):
                    parent.rmdir()

            await asyncio.to_thread(_local_del)
            return
        if not self.config.rclone_enabled:
            return
        rclone_bin = shutil.which(self.config.rclone_executable)
        if rclone_bin is None:
            return
        subcmd = "purge" if is_dir else "deletefile"
        proc = await asyncio.create_subprocess_exec(
            rclone_bin,
            subcmd,
            "--contimeout=15s",
            "--timeout=60s",
            *self._resolve_rclone_config_args(),
            "--",
            remote_dest,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._active_procs.add(proc)
        try:
            _, err_b = await proc.communicate()
        except asyncio.CancelledError:
            await self._terminate_and_reap(proc)
            raise
        finally:
            self._active_procs.discard(proc)
        if proc.returncode != 0:
            logger.debug("rclone %s %s skipped: %s", subcmd, remote_dest, err_b.decode(errors="replace").strip())

    @staticmethod
    def _terminate_process(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    @staticmethod
    def _force_kill_if_alive(
        proc: asyncio.subprocess.Process,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        if proc.returncode is not None:
            return
        try:
            proc.kill()
        except ProcessLookupError:
            return
        except Exception:
            return
        if loop is not None and not loop.is_closed():
            try:
                reap_task = loop.create_task(proc.wait())
                reap_task.add_done_callback(
                    lambda t: t.exception() if not t.cancelled() else None
                )
            except Exception:
                pass

    @classmethod
    async def _terminate_and_reap(
        cls,
        proc: asyncio.subprocess.Process,
        grace_seconds: float = 0.5,
    ) -> None:
        if proc.returncode is not None:
            return
        cls._terminate_process(proc)
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
            return
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            raise
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                return
            except Exception:
                return
            try:
                await proc.wait()
            except Exception:
                pass

    def remote_bundle_dir_path(self, event_dir: str, match_dir: str) -> str:
        remote = self.config.rclone_remote.rstrip("/")
        root = self.config.rclone_root_folder.strip("/")
        safe_path_segment(event_dir)
        safe_path_segment(match_dir)
        if root:
            return f"{remote}/{root}/{event_dir}/{match_dir}"
        return f"{remote}/{event_dir}/{match_dir}"

    async def cleanup_moved_or_deleted(
        self,
        old_manifest: MatchManifest,
        *,
        moved_paths: list[str] | None = None,
        deleted_bundle: bool = False,
    ) -> None:
        """Delete old Google Drive copies when a file is moved or a bundle is reassigned/deleted."""
        if deleted_bundle:
            self._failed_keys = {
                fk for fk in self._failed_keys if fk[0] != old_manifest.bundle_id
            }
            self._enqueued_keys = {
                ek for ek in self._enqueued_keys if ek[0] != old_manifest.bundle_id
            }
            self.status.upload_failed_count = len(self._failed_keys)
            if await self.ledger.has_any_synced(old_manifest.bundle_id, "google_drive"):
                try:
                    remote_dir = self.remote_bundle_dir_path(
                        old_manifest.event_dir, old_manifest.match_dir
                    )
                    await self._run_rclone_delete(remote_dir, is_dir=True)
                except Exception as exc:
                    logger.debug("Remote bundle purge skipped: %s", exc)
            await self.ledger.delete_bundle_records(old_manifest.bundle_id)
            self.refresh_review_counts()
            return

        for rel in moved_paths or []:
            norm_rel = rel.replace("\\", "/")
            self._failed_keys.discard((old_manifest.bundle_id, norm_rel))
            self._enqueued_keys = {
                ek
                for ek in self._enqueued_keys
                if not (ek[0] == old_manifest.bundle_id and ek[1] == norm_rel)
            }
            entry = next((e for e in old_manifest.files if e.relative_path == norm_rel), None)
            if entry is not None and await self.ledger.is_synced(
                old_manifest.bundle_id, norm_rel, "google_drive", entry.sha256
            ):
                try:
                    remote_file = self.remote_dest_path(
                        old_manifest.event_dir, old_manifest.match_dir, norm_rel
                    )
                    await self._run_rclone_delete(remote_file, is_dir=False)
                except Exception as exc:
                    logger.debug("Remote file delete skipped: %s", exc)
            await self.ledger.delete_file_records(
                old_manifest.bundle_id, norm_rel, target="google_drive"
            )
        self.status.upload_failed_count = len(self._failed_keys)

    async def _run_rclone_copyto(self, local_path: Path, remote_dest: str) -> None:
        if self._upload_executor is not None:
            await self._upload_executor(local_path, remote_dest)
            return
        local_target = self._resolve_local_remote_target(remote_dest)
        if local_target is not None:
            def _local_copy() -> None:
                local_target.parent.mkdir(parents=True, exist_ok=True)
                tmp = local_target.with_name(f".{local_target.name}.tmp")
                shutil.copy2(local_path, tmp)
                os.replace(tmp, local_target)

            await asyncio.to_thread(_local_copy)
            return

        rclone_bin = shutil.which(self.config.rclone_executable)
        if rclone_bin is None:
            raise RuntimeError("rclone binary not found in PATH")

        proc = await asyncio.create_subprocess_exec(
            rclone_bin,
            "copyto",
            "--transfers=2",
            "--retries=2",
            "--contimeout=15s",
            "--timeout=60s",
            "--tpslimit=4",
            "--stats=1s",
            "--stats-one-line",
            *self._resolve_rclone_config_args(),
            "--",
            str(local_path),
            remote_dest,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._active_procs.add(proc)
        err_lines: list[str] = []
        try:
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
            await proc.wait()
        except asyncio.CancelledError:
            await self._terminate_and_reap(proc)
            raise
        finally:
            self._active_procs.discard(proc)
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
        if not self._is_task_still_eligible(task) or await self.ledger.is_synced(
            task.bundle_id, task.relative_path, "google_drive", task.sha256
        ):
            self._enqueued_keys.discard(key)
            self._failed_keys.discard(fail_key)
            self.status.upload_failed_count = len(self._failed_keys)
            self.status.upload_pending_count = self._queue.qsize()
            self._queue.task_done()
            if self._on_status_change:
                await self._on_status_change()
            return True

        self.status.upload_active_file = f"{task.bundle_id}/{task.relative_path}"
        self.status.upload_active_pct = None
        self.status.upload_pending_count = self._queue.qsize()
        if self._on_status_change:
            await self._on_status_change()

        try:
            remote_dest = self.remote_dest_path(task.event_dir, task.match_dir, task.relative_path)
            await self._run_rclone_copyto(task.local_path, remote_dest)
            await self.ledger.mark_sync_status(
                bundle_id=task.bundle_id,
                relative_path=task.relative_path,
                target="google_drive",
                sha256=task.sha256,
                status="complete",
                increment_attempts=True,
            )
            self._enqueued_keys.discard(key)
            self._failed_keys.discard(fail_key)
            self._consecutive_failures = 0
            self._cooldown_until_mono = 0.0
            self.status.upload_failed_count = len(self._failed_keys)
            self.status.upload_completed_count += 1
            self.status.upload_last_error = None
            await self._refresh_bundle_cloud_status(task.bundle_id)
        except Exception as exc:
            err_msg = str(exc)
            logger.warning("Upload failed (%s): %s", task.relative_path, err_msg)
            self._enqueued_keys.discard(key)
            if self._is_task_still_eligible(task):
                self.status.upload_last_error = err_msg
                self._consecutive_failures += 1
                self._cooldown_until_mono = time.monotonic() + self._compute_backoff(
                    self._consecutive_failures - 1
                )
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
                if not self._stop_event.is_set():
                    backoff = self._compute_backoff(task.attempt)
                    loop = asyncio.get_running_loop()
                    handle_box: list[asyncio.TimerHandle] = []

                    def _schedule_requeue(t: _QueuedUpload = task) -> None:
                        if handle_box:
                            self._retry_timers.discard(handle_box[0])
                        if self._stop_event.is_set():
                            return
                        rtask = loop.create_task(self._requeue_failed(t))
                        self._retry_tasks.add(rtask)
                        rtask.add_done_callback(self._retry_tasks.discard)

                    handle = loop.call_later(backoff, _schedule_requeue)
                    handle_box.append(handle)
                    self._retry_timers.add(handle)
            else:
                self._failed_keys.discard(fail_key)
                self.status.upload_failed_count = len(self._failed_keys)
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
        fail_key = (prev.bundle_id, prev.relative_path)
        if not self._is_task_still_eligible(prev) or await self.ledger.is_synced(
            prev.bundle_id, prev.relative_path, "google_drive", prev.sha256
        ):
            self._enqueued_keys.discard(key)
            self._failed_keys.discard(fail_key)
            self.status.upload_failed_count = len(self._failed_keys)
            if self._on_status_change:
                await self._on_status_change()
            return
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
        bdir, manifest = found
        all_done = True
        for entry in manifest.files:
            if not await self.ledger.is_synced(
                bundle_id, entry.relative_path, "google_drive", entry.sha256
            ):
                all_done = False
                break
        if all_done and manifest.files:
            manifest_path = bdir / "manifest.json"
            if manifest_path.is_file():
                m_hash = await asyncio.to_thread(compute_file_sha256, manifest_path)
                if not await self.ledger.is_synced(
                    bundle_id, "manifest.json", "google_drive", m_hash
                ):
                    all_done = False
        if all_done and manifest.files and manifest.sync_state.google_drive != "complete":
            self.store.update_sync_state(bundle_id, google_drive="complete")

    async def drain_queue(self) -> int:
        """Synchronously process all currently queued items in strict priority order."""
        count = 0
        while await self.process_next():
            count += 1
        return count

    async def run(self) -> None:
        queued = await self.enqueue_all_pending()
        rclone_path = self.resolved_rclone_path()
        self.status.rclone_enabled = self.config.rclone_enabled
        self.status.rclone_path = rclone_path
        self.status.rclone_available = self.is_rclone_available()
        self._last_reprobe_mono = time.monotonic()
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
            try:
                if (time.monotonic() - self._last_reprobe_mono) >= self._reprobe_interval_seconds:
                    await self.recheck_rclone()
                now_mono = time.monotonic()
                if now_mono < self._cooldown_until_mono:
                    remaining = self._cooldown_until_mono - now_mono
                    wait_timeout = min(remaining, 1.0, max(0.01, self._reprobe_interval_seconds))
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=wait_timeout)
                    except asyncio.TimeoutError:
                        pass
                    continue
                did_work = await self.process_next() if self.status.rclone_available else False
                if not did_work:
                    wait_timeout = min(1.0, max(0.01, self._reprobe_interval_seconds))
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=wait_timeout)
                    except asyncio.TimeoutError:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unexpected error in CloudUploadWorker loop; continuing")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass

    def stop(self) -> None:
        self._stop_event.set()
        for handle in list(self._retry_timers):
            handle.cancel()
        self._retry_timers.clear()
        for rtask in list(self._retry_tasks):
            rtask.cancel()
        self._retry_tasks.clear()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        for proc in list(self._active_procs):
            self._terminate_process(proc)
            if proc.returncode is None:
                if loop is not None and not loop.is_closed():
                    loop.call_later(0.5, self._force_kill_if_alive, proc, loop)
                else:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        self._active_procs.clear()
