"""Tests for Competition-in-a-Box Simulator, Fake TBA v3, and local mock Drive."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import BundleFileEntry, compute_file_sha256
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig
from pit_agent.tba_client import TbaScheduleWorker

from tools.competition_sim import CompetitionSimulator, create_sim_app


@pytest.mark.asyncio
async def test_local_mock_drive_upload_and_delete(tmp_path: Path) -> None:
    mock_drive = tmp_path / "mock_drive"
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        rclone_enabled=True,
        rclone_remote=f"local:{mock_drive}",
        rclone_root_folder="FRC_MatchData_TEST",
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    assert pit_ctrl.cloud_uploader.is_rclone_available() is True

    # 1) Normal FMS match -> auto-uploads to local mock Drive
    bdir, manifest = pit_ctrl.store.ensure_bundle(
        event_code="TXSIM",
        season_year=2026,
        match_type="Q",
        match_number=42,
        display_name="Q42",
    )
    log_path = bdir / "robot" / "FRC_20260329_143001_TXSIM_Q42.wpilog"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(b"WPILOG_DATA" + os.urandom(64))
    manifest = pit_ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="robot/FRC_20260329_143001_TXSIM_Q42.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename=log_path.name,
            size_bytes=log_path.stat().st_size,
            sha256=compute_file_sha256(log_path),
        ),
    )

    # 2) Test Run -> local_only, must NOT upload to local mock Drive
    tdir, tmanifest = pit_ctrl.store.ensure_bundle(
        event_code="UNMATCHED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="03-29 14:00",
        event_dir="UNMATCHED",
        match_dir="20260329_140000",
        bundle_kind="test",
    )
    t_path = tdir / "robot" / "FRC_20260329_140000.wpilog"
    t_path.parent.mkdir(parents=True, exist_ok=True)
    t_path.write_bytes(b"WPILOG_TEST" + os.urandom(64))
    tmanifest = pit_ctrl.store.record_file(
        tdir,
        BundleFileEntry(
            relative_path="robot/FRC_20260329_140000.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename=t_path.name,
            size_bytes=t_path.stat().st_size,
            sha256=compute_file_sha256(t_path),
        ),
    )

    await pit_ctrl.cloud_uploader.enqueue_bundle(bdir, manifest)
    await pit_ctrl.cloud_uploader.enqueue_bundle(tdir, tmanifest)
    await pit_ctrl.cloud_uploader.drain_queue()

    uploaded_log = (
        mock_drive
        / "FRC_MatchData_TEST"
        / "2026_TXSIM"
        / "Q42"
        / "robot"
        / "FRC_20260329_143001_TXSIM_Q42.wpilog"
    )
    assert uploaded_log.is_file()
    assert not (mock_drive / "FRC_MatchData_TEST" / "UNMATCHED").exists()

    # Delete Q42 via Pit API -> local mock Drive copy must be purged!
    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pit_app), base_url="http://127.0.0.1:8090"
    ) as pit_api:
        del_res = await pit_api.delete("/api/matches/2026_TXSIM_Q42")
        assert del_res.status_code == 200

    assert not uploaded_log.exists()


@pytest.mark.asyncio
async def test_pit_tba_worker_against_competition_sim_fake_tba(tmp_path: Path) -> None:
    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
    )
    sim_app = create_sim_app(sim)

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        tba_api_key="sim-drill-key",
        tba_base_url="http://sim/api/v3",
        tba_enabled=True,
        active_event_year=datetime.now(timezone.utc).year,
        enable_mdns=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sim_app), base_url="http://sim"
    ) as sim_client:
        worker = TbaScheduleWorker(pit_ctrl.config, pit_ctrl.store, pit_ctrl.status, http_client=sim_client)
        snap = await worker.refresh_once()
        assert snap.active_event_code == "TXSIM"
        assert len(snap.matches) == 10

        # Publish playoffs -> 2 new elimination matches appear
        sim.playoffs_published = True
        snap2 = await worker.refresh_once()
        assert len(snap2.matches) == 12

        # Take fake TBA offline (503) -> keeps cached schedule + records error cleanly
        sim.tba_online = False
        snap3 = await worker.refresh_once()
        assert snap3.active_event_code == "TXSIM"
        assert len(snap3.matches) == 12
        assert snap3.last_error is not None


@pytest.mark.asyncio
async def test_competition_sim_drills_end_to_end_with_cart_and_pit(tmp_path: Path) -> None:
    mock_drive = tmp_path / "mock_drive"
    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
        rio_host="127.0.0.1",
        rio_port=0,
        ll_front_port=0,
        ll_back_port=0,
        mock_drive_dir=mock_drive,
    )

    # Start simulator sub-servers on ephemeral ports
    await sim.set_robot_connected(True)
    assert sim._rio_server is not None
    assert sim._ll_front_server is not None

    try:
        cart_cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host="127.0.0.1",
            roborio_port=sim._rio_server.port,
            limelights=[],
            media_watch_dirs=[str(sim.media_staging_dir)],
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            auto_pull_non_fms_logs=True,
        )
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()

        pit_cfg = PitConfig(
            archive_root=str(tmp_path / "pit_archive"),
            data_dir=str(tmp_path / "pit_data"),
            enable_mdns=False,
            rclone_enabled=True,
            rclone_remote=f"local:{mock_drive}",
            rclone_root_folder="FRC_MatchData_TEST",
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()

        # Drill 3a + 3b: Video before robot -> staged -> robot lands -> assign to Q14
        await cart_ctrl.state.set_active_event("TXSIM", season_year=datetime.now(timezone.utc).year, source="pit")
        await cart_ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=14)
        await sim.run_drill("video_before_robot", camera_target="staging")
        assert await cart_ctrl.media_worker.sync_once() == 1

        await sim.run_drill("video_before_robot_land_rio", camera_target="staging")
        assert await cart_ctrl.robot_worker.sync_once() >= 1
        q14 = cart_ctrl.store.get_bundle(f"{datetime.now(timezone.utc).year}_TXSIM_Q14") or next(
            (
                (cart_ctrl.store.bundle_path(m.event_dir, m.match_dir), m)
                for m in cart_ctrl.store.list_bundles()
                if m.display_name == "Q14"
            ),
            None,
        )
        assert q14 is not None
        assert {f.category for f in q14[1].files} >= {"robot_log", "field_video"}

        # Drill 4: Broken camera clock -> Needs Review (not uploaded to Drive)
        await sim.run_drill("bogus_clock", camera_target="staging")
        clips = await cart_ctrl.media_worker.list_all_clips()
        bogus_clip = next(c for c in clips if "20200101" in c.filename)
        assert await cart_ctrl.media_worker.sync_once(force_clip_ids=[bogus_clip.clip_id]) == 1

        # Drill 7: Non-FMS Test Run -> local_only (not uploaded to Drive)
        await sim.run_drill("non_fms_test_run", camera_target="staging")
        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        assert await cart_ctrl.robot_worker.sync_once() >= 1

        # Sync Cart -> Pit and drain local mock Drive
        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app), base_url="http://cart-hub"
        ) as cart_api:
            await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)

        await pit_ctrl.cloud_uploader.drain_queue()
        drive_root = mock_drive / "FRC_MatchData_TEST"
        assert (drive_root / f"{datetime.now(timezone.utc).year}_TXSIM" / "Q14").is_dir()
        assert not (drive_root / "UNMATCHED").exists()
    finally:
        await sim.set_robot_connected(False)
