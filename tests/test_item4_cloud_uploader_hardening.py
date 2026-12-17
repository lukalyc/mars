"""Regression tests for Item 4: CloudUploadWorker overflow, circuit breaker, cleanup & flags."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    TransferLedger,
    compute_file_sha256,
)
from pit_agent.cloud_uploader import CloudUploadWorker, _QueuedUpload
from pit_agent.config import PitConfig
from pit_agent.sync_engine import PitLiveStatus


def _seed_bundle(
    archive: Path,
    bundle_id: str = "2026_Manor_Q1",
    filenames: list[str] | None = None,
) -> tuple[Path, MatchManifest]:
    store = BundleStore(archive)
    bdir = store.bundle_path("2026_Manor", "Q1")
    bdir.mkdir(parents=True, exist_ok=True)
    entries: list[BundleFileEntry] = []
    for name in filenames or ["robot/log.wpilog"]:
        fpath = bdir / name
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_bytes(f"payload-{name}".encode())
        entries.append(
            BundleFileEntry(
                relative_path=name,
                category="robot_log",
                original_filename=Path(name).name,
                size_bytes=fpath.stat().st_size,
                sha256=compute_file_sha256(fpath),
                source_device="roborio",
            )
        )
    manifest = MatchManifest(
        bundle_id=bundle_id,
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_Manor",
        match_dir="Q1",
        files=entries,
    )
    store.save_manifest(bdir, manifest)
    return bdir, manifest


@pytest.mark.asyncio
async def test_high_attempt_backoff_does_not_overflow_and_caps_at_max(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    bdir, manifest = _seed_bundle(archive)
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()
    status = PitLiveStatus()

    async def always_fail(_p: Path, _r: str) -> None:
        raise RuntimeError("offline")

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_base_backoff_seconds=5.0,
        rclone_max_backoff_seconds=120.0,
    )
    worker = CloudUploadWorker(cfg, store, ledger, status, upload_executor=always_fail)
    try:
        assert worker._compute_backoff(700) == 120.0
        assert worker._compute_backoff(10_000) == 120.0

        # Enqueue a task at attempt=700 (previously raised OverflowError in 3**700)
        entry = manifest.files[0]
        task = _QueuedUpload(
            priority=10,
            seq=1,
            bundle_id=manifest.bundle_id,
            event_dir=manifest.event_dir,
            match_dir=manifest.match_dir,
            local_path=bdir / entry.relative_path,
            relative_path=entry.relative_path,
            sha256=entry.sha256,
            attempt=700,
        )
        worker._enqueued_keys.add((task.bundle_id, task.relative_path, task.sha256))
        await worker._queue.put(task)

        assert await worker.process_next() is True
        assert status.upload_failed_count == 1
        assert len(worker._retry_timers) == 1
    finally:
        worker.stop()


@pytest.mark.asyncio
async def test_run_loop_survives_unexpected_exception(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    _seed_bundle(archive)
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()
    status = PitLiveStatus()

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
    )

    calls = 0
    recovered = asyncio.Event()

    async def noop_upload(_p: Path, _r: str) -> None:
        return None

    worker = CloudUploadWorker(
        cfg, store, ledger, status, upload_executor=noop_upload, reprobe_interval_seconds=60.0
    )
    orig_process_next = worker.process_next

    async def flaky_process_next() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("unexpected crash inside worker iteration")
        res = await orig_process_next()
        if calls >= 2:
            recovered.set()
        return res

    with patch.object(worker, "process_next", side_effect=flaky_process_next):
        runner = asyncio.create_task(worker.run())
        try:
            await asyncio.wait_for(recovered.wait(), timeout=3.0)
            assert calls >= 2
            assert not runner.done()
        finally:
            worker.stop()
            await runner


@pytest.mark.asyncio
async def test_offline_circuit_breaker_prevents_back_to_back_storm_in_run(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    _seed_bundle(
        archive,
        filenames=[
            "robot/a.wpilog",
            "robot/b.wpilog",
            "robot/c.wpilog",
            "robot/d.wpilog",
            "robot/e.wpilog",
        ],
    )
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()
    status = PitLiveStatus()

    attempts = 0
    online = False

    async def flaky_remote(_p: Path, _r: str) -> None:
        nonlocal attempts
        attempts += 1
        if not online:
            raise RuntimeError("DNS lookup failed")

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_base_backoff_seconds=0.35,
        rclone_max_backoff_seconds=2.0,
    )
    worker = CloudUploadWorker(
        cfg, store, ledger, status, upload_executor=flaky_remote, reprobe_interval_seconds=60.0
    )
    runner = asyncio.create_task(worker.run())
    try:
        # While offline, circuit breaker must prevent firing all 6 queued items back-to-back
        await asyncio.sleep(0.18)
        assert attempts == 1

        # Come back online: after cooldown expires, worker resumes and uploads remaining files
        online = True
        for _ in range(40):
            if status.upload_completed_count >= 5:
                break
            await asyncio.sleep(0.05)
        assert status.upload_completed_count >= 5
        assert worker._consecutive_failures == 0
    finally:
        worker.stop()
        await runner


@pytest.mark.asyncio
async def test_deleted_moved_and_local_only_skipped_in_process_next_and_requeue(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "archive"
    bdir, manifest = _seed_bundle(
        archive, filenames=["robot/deleted.wpilog", "robot/kept.wpilog"]
    )
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()
    status = PitLiveStatus()

    uploaded: list[str] = []

    async def rec_upload(_p: Path, remote_dest: str) -> None:
        uploaded.append(remote_dest)

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
    )
    worker = CloudUploadWorker(cfg, store, ledger, status, upload_executor=rec_upload)
    await worker.enqueue_bundle(bdir, manifest)

    # 1) Delete one file on disk before process_next runs -> must skip it without error and still upload kept file
    (bdir / "robot/deleted.wpilog").unlink()
    await worker.drain_queue()
    assert not any("deleted.wpilog" in dest for dest in uploaded)
    assert any("kept.wpilog" in dest for dest in uploaded)
    # _enqueued_keys must be empty after success + stale drop
    assert worker._enqueued_keys == set()

    # 2) Flip bundle to local_only -> _requeue_failed AND process_next must drop without uploading
    manifest.drive_approval = "local_only"
    store.save_manifest(bdir, manifest)
    kept_entry = next(f for f in manifest.files if f.relative_path == "robot/kept.wpilog")
    stale_task = _QueuedUpload(
        priority=10,
        seq=50,
        bundle_id=manifest.bundle_id,
        event_dir=manifest.event_dir,
        match_dir=manifest.match_dir,
        local_path=bdir / kept_entry.relative_path,
        relative_path=kept_entry.relative_path,
        sha256=kept_entry.sha256,
        attempt=2,
    )
    worker._failed_keys.add((manifest.bundle_id, kept_entry.relative_path))
    status.upload_failed_count = 1
    await worker._requeue_failed(stale_task)
    assert worker._queue.empty()
    assert worker._failed_keys == set()
    assert status.upload_failed_count == 0

    # Also test process_next directly on a local_only queued task
    uploaded.clear()
    await worker._queue.put(stale_task)
    assert await worker.process_next() is True
    assert uploaded == []

    # 3) Deleted bundle -> _requeue_failed drops cleanly
    store.delete_bundle(manifest.bundle_id)
    await worker._requeue_failed(stale_task)
    assert worker._queue.empty()


@pytest.mark.asyncio
async def test_stop_cancels_retry_timers_and_terminates_active_subprocess(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    bdir, manifest = _seed_bundle(archive)
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()
    status = PitLiveStatus()

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_base_backoff_seconds=30.0,
    )

    # Part A: retry timers cancelled on stop()
    async def fail_once(_p: Path, _r: str) -> None:
        raise RuntimeError("offline")

    w1 = CloudUploadWorker(cfg, store, ledger, status, upload_executor=fail_once)
    await w1.enqueue_bundle(bdir, manifest)
    await w1.process_next()
    assert len(w1._retry_timers) == 1
    timer = next(iter(w1._retry_timers))
    assert not timer.cancelled()
    w1.stop()
    assert timer.cancelled()
    assert len(w1._retry_timers) == 0

    # Part B: active subprocess terminated on stop() + rclone flags & stdout=DEVNULL verified
    started = asyncio.Event()
    terminated = False
    captured_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    class HangingProc:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.stderr = self
            self._done = asyncio.Event()

        async def readline(self) -> bytes:
            started.set()
            await self._done.wait()
            return b""

        async def wait(self) -> int:
            await self._done.wait()
            return self.returncode if self.returncode is not None else -15

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

        def terminate(self) -> None:
            nonlocal terminated
            terminated = True
            self.returncode = -15
            self._done.set()

        def kill(self) -> None:
            self.terminate()

    async def fake_exec(*args: object, **kwargs: object) -> HangingProc:
        captured_calls.append((args, kwargs))
        return HangingProc()

    with (
        patch("pit_agent.cloud_uploader.shutil.which", return_value="/usr/bin/rclone"),
        patch("pit_agent.cloud_uploader.asyncio.create_subprocess_exec", side_effect=fake_exec),
    ):
        w2 = CloudUploadWorker(cfg, store, ledger, PitLiveStatus())
        copy_task = asyncio.create_task(
            w2._run_rclone_copyto(bdir / "robot/log.wpilog", "team118-gdrive:root/a")
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        w2.stop()
        with pytest.raises(RuntimeError):
            await copy_task
        assert terminated is True

        # Verify copyto flags & stdout=DEVNULL
        copy_args, copy_kwargs = captured_calls[0]
        assert "--contimeout=15s" in copy_args
        assert "--timeout=60s" in copy_args
        assert "--tpslimit=4" in copy_args
        assert copy_kwargs.get("stdout") == asyncio.subprocess.DEVNULL

        # Verify delete flags & stdout=DEVNULL
        await w2._run_rclone_delete("team118-gdrive:root/a", is_dir=False)
        del_args, del_kwargs = captured_calls[1]
        assert "--contimeout=15s" in del_args
        assert "--timeout=60s" in del_args
        assert del_kwargs.get("stdout") == asyncio.subprocess.DEVNULL


@pytest.mark.asyncio
async def test_cleanup_moved_or_deleted_purges_failed_and_enqueued_keys(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    bdir, manifest = _seed_bundle(archive, filenames=["robot/a.wpilog", "robot/b.wpilog"])
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()
    status = PitLiveStatus()

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
    )
    worker = CloudUploadWorker(cfg, store, ledger, status)

    ea, eb = manifest.files[0], manifest.files[1]
    worker._failed_keys.add((manifest.bundle_id, ea.relative_path))
    worker._failed_keys.add((manifest.bundle_id, eb.relative_path))
    worker._enqueued_keys.add((manifest.bundle_id, ea.relative_path, ea.sha256))
    worker._enqueued_keys.add((manifest.bundle_id, eb.relative_path, eb.sha256))
    status.upload_failed_count = 2

    # Move single file -> only that file purged
    await worker.cleanup_moved_or_deleted(manifest, moved_paths=[ea.relative_path])
    assert (manifest.bundle_id, ea.relative_path) not in worker._failed_keys
    assert (manifest.bundle_id, eb.relative_path) in worker._failed_keys
    assert status.upload_failed_count == 1
    assert not any(k[1] == ea.relative_path for k in worker._enqueued_keys)

    # Delete whole bundle -> remaining file purged and count hits 0
    await worker.cleanup_moved_or_deleted(manifest, deleted_bundle=True)
    assert worker._failed_keys == set()
    assert worker._enqueued_keys == set()
    assert status.upload_failed_count == 0


@pytest.mark.skipif(os.name != "posix", reason="POSIX SIGTERM trap test")
@pytest.mark.asyncio
async def test_sigterm_ignoring_real_subprocess_killed_on_stop_and_cancel(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    bdir, _ = _seed_bundle(archive)
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()

    def _make_stub(name: str, ready_file: Path) -> Path:
        stub = tmp_path / name
        stub.write_text(
            f"#!{sys.executable}\n"
            "import pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"pathlib.Path({str(ready_file)!r}).write_text('ready')\n"
            "sys.stderr.write('0%\\n')\n"
            "sys.stderr.flush()\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        return stub

    async def _wait_ready(ready_file: Path) -> None:
        for _ in range(100):
            if ready_file.is_file():
                return
            await asyncio.sleep(0.02)
        raise AssertionError("Stub subprocess did not signal readiness")

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
    )

    # 1) stop() escalates SIGTERM -> SIGKILL within ~0.5s
    ready1 = tmp_path / "ready1"
    stub1 = _make_stub("fake_rclone_stop.py", ready1)
    with patch("pit_agent.cloud_uploader.shutil.which", return_value=str(stub1)):
        w1 = CloudUploadWorker(cfg, store, ledger, PitLiveStatus())
        t1 = asyncio.create_task(
            w1._run_rclone_copyto(bdir / "robot/log.wpilog", "team118-gdrive:root/a")
        )
        await _wait_ready(ready1)
        assert len(w1._active_procs) == 1
        proc1 = next(iter(w1._active_procs))
        w1.stop()
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(t1, timeout=3.0)
        assert proc1.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(proc1.pid, 0)

    # 2) Task cancellation (CancelledError) escalates SIGTERM -> SIGKILL + reaps on copyto & delete
    ready2 = tmp_path / "ready2"
    stub2 = _make_stub("fake_rclone_cancel_copy.py", ready2)
    with patch("pit_agent.cloud_uploader.shutil.which", return_value=str(stub2)):
        w2 = CloudUploadWorker(cfg, store, ledger, PitLiveStatus())
        t2 = asyncio.create_task(
            w2._run_rclone_copyto(bdir / "robot/log.wpilog", "team118-gdrive:root/b")
        )
        await _wait_ready(ready2)
        proc2 = next(iter(w2._active_procs))
        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t2, timeout=3.0)
        assert proc2.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(proc2.pid, 0)

    ready3 = tmp_path / "ready3"
    stub3 = _make_stub("fake_rclone_cancel_del.py", ready3)
    with patch("pit_agent.cloud_uploader.shutil.which", return_value=str(stub3)):
        w3 = CloudUploadWorker(cfg, store, ledger, PitLiveStatus())
        t3 = asyncio.create_task(w3._run_rclone_delete("team118-gdrive:root/c", is_dir=False))
        await _wait_ready(ready3)
        proc3 = next(iter(w3._active_procs))
        t3.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t3, timeout=3.0)
        assert proc3.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(proc3.pid, 0)


@pytest.mark.asyncio
async def test_pending_retry_timer_skips_already_synced_file_and_ineligible_error_not_stored(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "archive"
    bdir, manifest = _seed_bundle(archive, filenames=["robot/log.wpilog"])
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()
    status = PitLiveStatus()

    should_fail = True
    log_attempts = 0

    async def flaky_exec(local_path: Path, _remote: str) -> None:
        nonlocal log_attempts
        if local_path.name == "log.wpilog":
            log_attempts += 1
        if should_fail:
            raise RuntimeError("transient network error")

    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_base_backoff_seconds=0.15,
        rclone_max_backoff_seconds=1.0,
    )
    worker = CloudUploadWorker(cfg, store, ledger, status, upload_executor=flaky_exec)

    # 1) Initial attempt fails -> schedules retry timer (~0.15s)
    await worker.enqueue_bundle(bdir, manifest)
    await worker.drain_queue()
    assert log_attempts == 1
    assert len(worker._retry_timers) >= 1

    # 2) Network recovers and manual retry succeeds BEFORE timer fires
    should_fail = False
    await worker.enqueue_all_pending()
    await worker.drain_queue()
    assert log_attempts == 2
    entry = manifest.files[0]
    assert await ledger.is_synced(manifest.bundle_id, entry.relative_path, "google_drive", entry.sha256)

    # 3) Wait for the old retry timer to fire -> MUST NOT duplicate-upload!
    await asyncio.sleep(0.25)
    await worker.drain_queue()
    assert log_attempts == 2
    assert worker._failed_keys == set()
    assert status.upload_failed_count == 0
    worker.stop()

    # 4) Polish check: file deleted mid-upload must NOT pollute status.upload_last_error
    archive2 = tmp_path / "archive2"
    bdir2, manifest2 = _seed_bundle(archive2, filenames=["robot/vanish.wpilog"])
    store2 = BundleStore(archive2)
    status2 = PitLiveStatus()

    async def vanish_and_fail(local_path: Path, _remote: str) -> None:
        local_path.unlink(missing_ok=True)
        raise RuntimeError("file vanished mid-transfer")

    w2 = CloudUploadWorker(cfg, store2, ledger, status2, upload_executor=vanish_and_fail)
    await w2.enqueue_bundle(bdir2, manifest2)
    await w2.process_next()
    assert status2.upload_last_error is None
    assert status2.upload_failed_count == 0
    w2.stop()

