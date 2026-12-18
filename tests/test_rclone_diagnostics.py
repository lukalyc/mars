"""Tests for rclone startup logging, periodic re-probing, and diagnostics recheck endpoint."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    TransferLedger,
    compute_file_sha256,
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


def test_startup_log_includes_rclone_path_and_queued_count(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        archive = tmp_path / "archive"
        _make_sample_bundle(archive)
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

        with patch("pit_agent.cloud_uploader.shutil.which", return_value=None):
            worker = CloudUploadWorker(cfg, store, ledger, status)

            async def stop_soon() -> None:
                await asyncio.sleep(0.05)
                worker.stop()

            with caplog.at_level(logging.INFO, logger="pit_agent.cloud_uploader"):
                await asyncio.gather(worker.run(), stop_soon())

        startup_records = [r for r in caplog.records if "CloudUploadWorker startup:" in r.message]
        assert len(startup_records) == 1
        rec = startup_records[0]
        assert rec.levelno == logging.WARNING
        assert "rclone_enabled=True" in rec.message
        assert "rclone_available=False" in rec.message
        assert "rclone_path=None" in rec.message
        assert "queued=2" in rec.message

    asyncio.run(run())


def test_timer_reprobe_transitions_false_to_true_and_true_to_false(tmp_path: Path) -> None:
    async def run() -> None:
        archive = tmp_path / "archive"
        _make_sample_bundle(archive)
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

        notifications = 0

        async def on_change() -> None:
            nonlocal notifications
            notifications += 1

        which_result: str | None = None

        def fake_which(exe: str) -> str | None:
            if exe == cfg.rclone_executable:
                return which_result
            return None

        with patch("pit_agent.cloud_uploader.shutil.which", side_effect=fake_which):
            worker = CloudUploadWorker(
                cfg,
                store,
                ledger,
                status,
                on_status_change=on_change,
                reprobe_interval_seconds=0.05,
            )
            assert status.rclone_available is False

            # Prevent actual subprocess execution when items are dequeued after False -> True
            uploaded: list[str] = []

            async def fake_copyto(_local: Path, remote_dest: str) -> None:
                uploaded.append(remote_dest)

            with patch.object(worker, "_run_rclone_copyto", side_effect=fake_copyto):
                task = asyncio.create_task(worker.run())
                try:
                    await asyncio.sleep(0.08)
                    assert status.rclone_available is False
                    assert uploaded == []

                    # Make rclone appear in PATH -> timer re-probe transitions False -> True
                    which_result = "/usr/bin/rclone"
                    for _ in range(40):
                        if status.rclone_available and len(uploaded) >= 2:
                            break
                        await asyncio.sleep(0.05)

                    assert status.rclone_available is True
                    assert len(uploaded) == 2
                    assert notifications >= 1

                    # Remove rclone from PATH -> timer re-probe transitions True -> False
                    which_result = None
                    for _ in range(30):
                        if not status.rclone_available:
                            break
                        await asyncio.sleep(0.05)

                    assert status.rclone_available is False
                finally:
                    worker.stop()
                    await task

    asyncio.run(run())


def test_recheck_rclone_enqueues_pending_on_false_to_true(tmp_path: Path) -> None:
    async def run() -> None:
        archive = tmp_path / "archive"
        _make_sample_bundle(archive)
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

        which_result: str | None = None
        with patch("pit_agent.cloud_uploader.shutil.which", side_effect=lambda _e: which_result):
            worker = CloudUploadWorker(cfg, store, ledger, status)
            assert status.rclone_available is False
            assert status.upload_pending_count == 0

            which_result = "C:\\Program Files\\rclone\\rclone.exe"
            avail = await worker.recheck_rclone()
            assert avail is True
            assert status.rclone_available is True
            assert status.upload_pending_count == 2

            which_result = None
            avail_after = await worker.recheck_rclone()
            assert avail_after is False
            assert status.rclone_available is False

    asyncio.run(run())


def test_post_diagnostics_recheck_clears_disabled_state(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    _make_sample_bundle(archive)
    cfg = PitConfig(
        archive_root=str(archive),
        ledger_db=str(tmp_path / "ledger.db"),
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        ffmpeg_enabled=True,
    )

    which_map: dict[str, str | None] = {"rclone": None, "ffmpeg": None}

    def fake_which(exe: str) -> str | None:
        return which_map.get(exe)

    with (
        patch("pit_agent.cloud_uploader.shutil.which", side_effect=fake_which),
        patch("pit_agent.postprocess.shutil.which", side_effect=fake_which),
        patch("pit_agent.app.shutil.which", side_effect=fake_which),
    ):
        ctrl = PitAgentController(cfg)
        assert ctrl.status.rclone_available is False
        assert ctrl.status.ffmpeg_available is False

        app = create_pit_app(controller=ctrl)

        async def slow_copyto(_local: Path, _remote: str) -> None:
            await asyncio.sleep(0.5)

        with (
            patch.object(ctrl.cloud_uploader, "_run_rclone_copyto", side_effect=slow_copyto),
            TestClient(app, client=("127.0.0.1", 50000)) as client,
        ):
            # Make rclone and ffmpeg available without restarting the service
            which_map["rclone"] = "C:\\rclone\\rclone.exe"
            which_map["ffmpeg"] = "C:\\ffmpeg\\ffmpeg.exe"

            resp = client.post("/api/diagnostics/recheck")
            assert resp.status_code == 200
            data = resp.json()
            assert data["rclone_available"] is True
            assert data["rclone_path"] == "C:\\rclone\\rclone.exe"
            assert data["upload_pending_count"] >= 1
            assert ctrl.status.rclone_available is True
            assert ctrl.status.ffmpeg_available is True
