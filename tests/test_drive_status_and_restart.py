"""Tests for Google Shared Drive sync status tracking and UI service restart endpoints."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from fastapi.testclient import TestClient
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    TransferLedger,
    compute_file_sha256,
    launch_detached_service_restart,
)
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.cloud_uploader import CloudUploadWorker
from pit_agent.config import PitConfig
from pit_agent.sync_engine import PitLiveStatus


def _make_sample_bundle(archive_root: Path, bundle_id: str = "2026_TXMAN_Q1") -> tuple[Path, MatchManifest]:
    store = BundleStore(archive_root)
    bdir = store.bundle_path("2026_TXMAN", "Q1")
    bdir.mkdir(parents=True, exist_ok=True)
    log_path = bdir / "robot.wpilog"
    log_path.write_bytes(b"wpilog-test-bytes")
    sha = compute_file_sha256(log_path)
    manifest = MatchManifest(
        bundle_id=bundle_id,
        event_code="TXMAN",
        season_year=2026,
        display_name="Q1",
        event_dir="2026_TXMAN",
        match_dir="Q1",
        files=[
            BundleFileEntry(
                relative_path="robot.wpilog",
                category="robot_log",
                original_filename="robot.wpilog",
                size_bytes=log_path.stat().st_size,
                sha256=sha,
                source_device="roborio",
            )
        ],
    )
    store.save_manifest(bdir, manifest)
    return bdir, manifest


def test_is_rclone_available_requires_enabled_and_remote(tmp_path: Path) -> None:
    store = BundleStore(tmp_path / "archive")
    ledger = TransferLedger(tmp_path / "ledger.db")

    async def noop_upload(_p: Path, _r: str) -> None:
        return None

    cfg_disabled = PitConfig(
        archive_root=str(tmp_path / "archive"),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=False,
        rclone_remote="team118-gdrive:",
    )
    w1 = CloudUploadWorker(cfg_disabled, store, ledger, PitLiveStatus(), upload_executor=noop_upload)
    assert w1.is_rclone_available() is False

    cfg_blank_remote = PitConfig(
        archive_root=str(tmp_path / "archive"),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="   ",
    )
    w2 = CloudUploadWorker(cfg_blank_remote, store, ledger, PitLiveStatus(), upload_executor=noop_upload)
    assert w2.is_rclone_available() is False

    cfg_ok = PitConfig(
        archive_root=str(tmp_path / "archive"),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
    )
    w3 = CloudUploadWorker(cfg_ok, store, ledger, PitLiveStatus(), upload_executor=noop_upload)
    assert w3.is_rclone_available() is True


def test_failed_keys_cleared_on_retry_and_requeue_notifies(tmp_path: Path) -> None:
    async def run() -> None:
        archive = tmp_path / "archive"
        bdir, manifest = _make_sample_bundle(archive)
        store = BundleStore(archive)
        ledger = TransferLedger(tmp_path / "ledger.db")
        await ledger.init()
        status = PitLiveStatus()

        should_fail = True
        notifications = 0

        async def on_change() -> None:
            nonlocal notifications
            notifications += 1

        async def flaky_upload(_p: Path, _r: str) -> None:
            if should_fail:
                raise RuntimeError("network offline")

        cfg = PitConfig(
            archive_root=str(archive),
            ledger_db=str(tmp_path / "ledger.db"),
            rclone_enabled=True,
            rclone_remote="team118-gdrive:",
            rclone_base_backoff_seconds=10,
        )
        worker = CloudUploadWorker(
            cfg, store, ledger, status, upload_executor=flaky_upload, on_status_change=on_change
        )
        await worker.enqueue_bundle(bdir, manifest)

        # First attempt fails -> upload_failed_count == 1
        assert await worker.process_next() is True
        assert status.upload_failed_count == 1
        assert status.upload_completed_count == 0
        assert status.upload_last_error == "network offline"

        # Requeue manually and verify _on_status_change fires
        prev_notifs = notifications
        task_item = next(iter(worker._failed_keys))
        assert task_item == (manifest.bundle_id, "robot.wpilog")

        # Simulate retry succeeding
        should_fail = False
        await worker.enqueue_bundle(bdir, manifest)
        assert await worker.process_next() is True
        assert status.upload_failed_count == 0
        assert status.upload_completed_count == 1
        assert status.upload_last_error is None
        assert notifications > prev_notifs

        # Test _requeue_failed directly notifies on_status_change
        from pit_agent.cloud_uploader import _QueuedUpload

        dummy = _QueuedUpload(
            priority=10,
            seq=999,
            bundle_id=manifest.bundle_id,
            event_dir=manifest.event_dir,
            match_dir=manifest.match_dir,
            local_path=bdir / "robot.wpilog",
            relative_path="robot.wpilog",
            sha256=manifest.files[0].sha256,
            attempt=0,
        )
        worker._enqueued_keys.discard((dummy.bundle_id, dummy.relative_path, dummy.sha256))
        before_requeue = notifications
        await worker._requeue_failed(dummy)
        assert notifications == before_requeue + 1

    asyncio.run(run())


def test_rclone_stderr_percentage_streaming(tmp_path: Path) -> None:
    async def run() -> None:
        archive = tmp_path / "archive"
        bdir, manifest = _make_sample_bundle(archive)
        store = BundleStore(archive)
        ledger = TransferLedger(tmp_path / "ledger.db")
        await ledger.init()
        status = PitLiveStatus()
        seen_pcts: list[float | None] = []

        async def on_change() -> None:
            seen_pcts.append(status.upload_active_pct)

        class FakeStream:
            def __init__(self, lines: list[bytes]) -> None:
                self._lines = list(lines)

            async def readline(self) -> bytes:
                if not self._lines:
                    return b""
                return self._lines.pop(0)

            async def read(self) -> bytes:
                return b""

        class FakeProc:
            def __init__(self) -> None:
                self.returncode = 0
                self.stdout = FakeStream([])
                self.stderr = FakeStream(
                    [
                        b"Transferred:   0 B / 10 MiB, 0%, 0 B/s, ETA -\n",
                        b"Transferred:   4.2 MiB / 10 MiB, 42%, 2.1 MiB/s, ETA 3s\n",
                        b"Transferred:   10 MiB / 10 MiB, 100%, 5.0 MiB/s, ETA 0s\n",
                    ]
                )

            async def wait(self) -> int:
                return 0

        async def fake_exec(*args: object, **kwargs: object) -> FakeProc:
            assert "--stats=1s" in args
            assert "--stats-one-line" in args
            return FakeProc()

        cfg = PitConfig(
            archive_root=str(archive),
            ledger_db=str(tmp_path / "ledger.db"),
            rclone_enabled=True,
            rclone_remote="team118-gdrive:",
        )
        with (
            patch("pit_agent.cloud_uploader.shutil.which", return_value="rclone"),
            patch("pit_agent.cloud_uploader.asyncio.create_subprocess_exec", side_effect=fake_exec),
        ):
            worker = CloudUploadWorker(cfg, store, ledger, status, on_status_change=on_change)
            await worker.enqueue_bundle(bdir, manifest)
            assert await worker.process_next() is True

        assert 42.0 in seen_pcts
        assert 100.0 in seen_pcts
        assert status.upload_active_pct is None

    asyncio.run(run())


def test_cart_hub_restart_endpoint_and_kiosk_guard(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    def fake_restart(role: str, install_root: str) -> None:
        calls.append((role, install_root))

    cfg = CartConfig(
        archive_root=str(tmp_path / "archive"),
        ledger_db=str(tmp_path / "ledger.db"),
        install_root=r"C:\Team118",
    )
    ctrl = CartHubController(cfg, restart_executor=fake_restart)
    app = create_cart_app(cfg, controller=ctrl, start_workers=False)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        resp = client.post("/api/system/restart")
        assert resp.status_code == 202
        assert resp.json() == {"status": "restarting", "role": "Cart"}
        assert calls == [("Cart", r"C:\Team118")]

    with TestClient(app, client=("10.1.18.50", 50000)) as remote_client:
        resp = remote_client.post("/api/system/restart")
        assert resp.status_code == 403

    def failing_restart(_role: str, _root: str) -> None:
        raise RuntimeError("Neither Windows service nor scheduled task 'Team118-CartHub' is installed.")

    ctrl_fail = CartHubController(cfg, restart_executor=failing_restart)
    app_fail = create_cart_app(cfg, controller=ctrl_fail, start_workers=False)
    with TestClient(app_fail, client=("127.0.0.1", 50000)) as client:
        resp = client.post("/api/system/restart")
        assert resp.status_code == 409
        assert "Team118-CartHub" in resp.json()["detail"]


def test_pit_agent_restart_endpoint(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    def fake_restart(role: str, install_root: str) -> None:
        calls.append((role, install_root))

    cfg = PitConfig(
        archive_root=str(tmp_path / "archive"),
        ledger_db=str(tmp_path / "ledger.db"),
        install_root=r"C:\Team118",
    )
    ctrl = PitAgentController(cfg, restart_executor=fake_restart)
    app = create_pit_app(cfg, controller=ctrl, start_workers=False)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        resp = client.post("/api/system/restart")
        assert resp.status_code == 202
        assert resp.json() == {"status": "restarting", "role": "Pit"}
        assert calls == [("Pit", r"C:\Team118")]

    def failing_restart(_role: str, _root: str) -> None:
        raise RuntimeError("Neither Windows service nor scheduled task 'Team118-PitAgent' is installed.")

    ctrl_fail = PitAgentController(cfg, restart_executor=failing_restart)
    app_fail = create_pit_app(cfg, controller=ctrl_fail, start_workers=False)
    with TestClient(app_fail, client=("127.0.0.1", 50000)) as client:
        resp = client.post("/api/system/restart")
        assert resp.status_code == 409
        assert "Team118-PitAgent" in resp.json()["detail"]


def test_launch_detached_service_restart_errors() -> None:
    with pytest.raises(ValueError, match="Unknown role"):
        launch_detached_service_restart("Robot", r"C:\Team118")  # type: ignore[arg-type]

    with (
        patch("frc_match_core.updater.platform.system", return_value="Windows"),
        patch(
            "frc_match_core.updater.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="none\n"),
        ),
    ):
        with pytest.raises(RuntimeError, match="Neither Windows service nor scheduled task"):
            launch_detached_service_restart("Cart", r"C:\Team118")
