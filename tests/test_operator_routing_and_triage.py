"""Tests for operator-driven match routing, .wpilog inspection, clustering, Unsorted vault, and batch moves."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import (
    ShuttleMarker,
    StagedFileItem,
    build_synthetic_wpilog,
    group_staged_runs,
    inspect_wpilog,
)
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig

from tools.debrief_sync_client import DebriefSyncClient
from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_media_drop import create_mock_video
from tools.mock_roborio_sftp import MockRoboRioServer


def _init_shuttle(shuttle_dir: Path) -> None:
    shuttle_dir.mkdir(parents=True, exist_ok=True)
    marker = ShuttleMarker(team_number=118, shuttle_id="test-shuttle")
    (shuttle_dir / ".frc-shuttle.json").write_text(marker.model_dump_json(), encoding="utf-8")


def test_wpilog_inspector_enabled_disabled_auto_and_synthetic(tmp_path: Path) -> None:
    # 1) Disabled-only log -> was_enabled is False
    disabled_log = build_synthetic_wpilog(
        tmp_path / "disabled.wpilog", enabled_segments=[], total_duration_s=45.0, fms_attached=False
    )
    insp_dis = inspect_wpilog(disabled_log)
    assert insp_dis.valid_wpilog is True
    assert insp_dis.was_enabled is False
    assert insp_dis.enabled_duration_seconds == 0.0
    assert insp_dis.had_autonomous is False
    assert insp_dis.had_teleop is False

    # 2) Auto-only practice log -> had_autonomous=True, had_teleop=False
    auto_log = build_synthetic_wpilog(
        tmp_path / "auto.wpilog", enabled_segments=[(2.0, 17.0, True)], total_duration_s=25.0, fms_attached=False
    )
    insp_auto = inspect_wpilog(auto_log)
    assert insp_auto.valid_wpilog is True
    assert insp_auto.was_enabled is True
    assert insp_auto.enabled_duration_seconds == pytest.approx(15.0, abs=0.1)
    assert insp_auto.had_autonomous is True
    assert insp_auto.had_teleop is False

    # 3) Full match log -> auto + teleop
    match_log = build_synthetic_wpilog(
        tmp_path / "match.wpilog",
        enabled_segments=[(5.0, 20.0, True), (23.0, 158.0, False)],
        total_duration_s=165.0,
        fms_attached=True,
    )
    insp_match = inspect_wpilog(match_log)
    assert insp_match.was_enabled is True
    assert insp_match.had_autonomous is True
    assert insp_match.had_teleop is True
    assert insp_match.enabled_duration_seconds == pytest.approx(150.0, abs=0.1)
    assert insp_match.fms_attached is True

    # 4) Non-DS dummy file -> was_enabled is None (unknown)
    dummy = tmp_path / "dummy.wpilog"
    dummy.write_bytes(b"WPILOG\x00\x01\x00\x00\x00\x00" + os.urandom(128))
    insp_dummy = inspect_wpilog(dummy)
    assert insp_dummy.valid_wpilog is True
    assert insp_dummy.was_enabled is None


def test_clustering_groups_reboot_logs_hoot_ds_and_bogus_limelight() -> None:
    now = datetime.now(timezone.utc)
    t_q40 = now - timedelta(minutes=5)
    t_q20 = now - timedelta(minutes=45)

    files = [
        StagedFileItem(
            relative_path="robot/FRC_20260329_143000_TXMAN_Q40.wpilog",
            original_filename="FRC_20260329_143000_TXMAN_Q40.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=100_000,
            captured_at=t_q40,
            fms_match_label="Q40",
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=145.0,
        ),
        # Mid-match reboot produces a second Q40 .wpilog
        StagedFileItem(
            relative_path="robot/FRC_20260329_143100_TXMAN_Q40.wpilog",
            original_filename="FRC_20260329_143100_TXMAN_Q40.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=80_000,
            captured_at=t_q40 + timedelta(seconds=60),
            fms_match_label="Q40",
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=30.0,
        ),
        StagedFileItem(
            relative_path="robot/q40.hoot",
            original_filename="q40.hoot",
            category="hoot_log",
            source_device="roborio",
            size_bytes=50_000,
            captured_at=t_q40 + timedelta(seconds=10),
        ),
        StagedFileItem(
            relative_path="robot/FRC_20260329_135000_TXMAN_Q20.wpilog",
            original_filename="FRC_20260329_135000_TXMAN_Q20.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=95_000,
            captured_at=t_q20,
            fms_match_label="Q20",
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=150.0,
        ),
        # Bogus 1970 Limelight clock -> must land in unstamped_clips
        StagedFileItem(
            relative_path="limelight/ll-front/rewind_19700101_000010.avi",
            original_filename="rewind_19700101_000010.avi",
            category="limelight_video",
            source_device="limelight:ll-front",
            size_bytes=120_000,
            captured_at=datetime(1970, 1, 1, 0, 0, 10, tzinfo=timezone.utc),
        ),
    ]

    groups = group_staged_runs(files, active_match_label="Q40", now=now)
    assert len(groups) == 3
    q40_g = next(g for g in groups if g.suggested_match_label == "Q40")
    assert q40_g.matches_active is True
    assert len(q40_g.files) == 3  # 2 Q40 wpilogs + 1 hoot

    q20_g = next(g for g in groups if g.suggested_match_label == "Q20")
    assert q20_g.is_mismatch is True

    unstamped = next(g for g in groups if g.group_kind == "unstamped_clips")
    assert len(unstamped.files) == 1


@pytest.mark.asyncio
async def test_pit_active_event_sync_disabled_unsorted_vault_and_rescue(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    # 1 disabled-only FMS log and 1 enabled FMS log
    build_synthetic_wpilog(
        rio_logs / "FRC_20260329_140000_TXMAN_Q42.wpilog",
        enabled_segments=[],
        total_duration_s=20.0,
    )
    build_synthetic_wpilog(
        rio_logs / "FRC_20260329_143000_TXMAN_Q42.wpilog",
        enabled_segments=[(2.0, 152.0, True)],
        total_duration_s=160.0,
    )
    # Pad files above min_log_size_bytes (50 KB)
    for p in rio_logs.iterdir():
        data = p.read_bytes()
        if len(data) < 60_000:
            p.write_bytes(data + b"\x00" * (60_000 - len(data)))

    mock_drive = tmp_path / "mock_drive"
    shuttle_dir = tmp_path / "shuttle"
    _init_shuttle(shuttle_dir)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cart_cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            shuttle_mount_paths=[str(shuttle_dir)],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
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
            scan_system_drives=False,
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()

        # Pit sets Active Event to "Manor" (case-preserved -> 2026_Manor)
        pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pit_app), base_url="http://127.0.0.1:8090"
        ) as pit_api:
            ev_res = await pit_api.post("/api/event", json={"event_code": "Manor", "season_year": 2026})
            assert ev_res.status_code == 200
            assert ev_res.json()["event_code"] == "Manor"

        # Cart sets Active Match Q42, syncs with Pit so Pit pushes "Manor"
        await cart_ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)
        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app), base_url="http://cart-hub"
        ) as cart_api:
            await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)
        assert cart_ctrl.state.active_event.event_code == "Manor"

        # Robot connects: pulls both logs -> disabled log auto-parks in _UNSORTED, enabled log -> 2026_Manor/Q42
        pulled = await cart_ctrl.robot_worker.sync_once()
        assert pulled == 2

        q42 = cart_ctrl.store.get_bundle("2026_Manor_Q42")
        assert q42 is not None
        assert len(q42[1].files) == 1
        assert "143000" in q42[1].files[0].original_filename
        # FMS code TXMAN did NOT split into a 2026_TXMAN folder!
        assert cart_ctrl.store.get_bundle("2026_TXMAN_Q42") is None

        unsorted = [b for b in cart_ctrl.store.list_bundles() if b.bundle_kind == "unsorted"]
        assert len(unsorted) == 1
        assert "140000" in unsorted[0].files[0].original_filename

        # Pit syncs from Cart -> receives BOTH Q42 and _UNSORTED, uploads ONLY Q42 to Drive
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app), base_url="http://cart-hub"
        ) as cart_api:
            await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)
        await pit_ctrl.cloud_uploader.drain_queue()

        drive_root = mock_drive / "FRC_MatchData_TEST"
        assert (drive_root / "2026_Manor" / "Q42").is_dir()
        assert not (drive_root / "_UNSORTED").exists()

        # Pit operator opens Unsorted vault and rescues the file to P5 -> replicates & uploads to Drive!
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pit_app), base_url="http://127.0.0.1:8090"
        ) as pit_api:
            u_list = (await pit_api.get("/api/unsorted")).json()
            assert len(u_list) == 1
            move_res = await pit_api.post(
                f"/api/matches/{u_list[0]['bundle_id']}/move-files",
                json={
                    "relative_paths": [u_list[0]["files"][0]["relative_path"]],
                    "match_label": "P5",
                    "event_code": "Manor",
                },
            )
            assert move_res.status_code == 200
        await pit_ctrl.cloud_uploader.drain_queue()
        assert (drive_root / "2026_Manor" / "P5").is_dir()


@pytest.mark.asyncio
async def test_non_fms_enabled_auto_test_run_mismatch_rescue_and_multi_run_triage(
    tmp_path: Path,
) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    # Non-FMS enabled auto test
    test_log = rio_logs / "FRC_20260329_141000.wpilog"
    build_synthetic_wpilog(test_log, enabled_segments=[(1.0, 16.0, True)], total_duration_s=20.0, fms_attached=False)
    test_log.write_bytes(test_log.read_bytes() + b"\x00" * 55_000)

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    early_clip = create_mock_video(media_dir, filename="VID_early.mp4", size_bytes=64_000)
    os.utime(early_clip, (time.time(), time.time()))

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            media_watch_dirs=[str(media_dir)],
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")

        # 1) Cold start (Active Match UNSET) -> early_clip goes to _STAGING_INBOX
        assert await ctrl.media_worker.sync_once() == 1
        assert len(ctrl.state.list_staged_runs()) == 1

        # Operator sets Active Match Q40 and assigns staged clip to Q40
        staged_rel = ctrl.state.list_staged_runs()[0].files[0].relative_path
        await ctrl.state.assign_staged_files(
            [staged_rel],
            target_mode="match",
            match_label="Q40",
            switch_active_match=True,
        )
        assert ctrl.state.active_match_label == "Q40"
        assert ctrl.store.get_bundle("2026_Manor_Q40") is not None

        # 2) Non-FMS enabled test log arrives while Active Match is Q40 -> auto-saves to Test Run without changing Q40!
        assert await ctrl.robot_worker.sync_once() == 1
        assert ctrl.state.active_match_label == "Q40"
        test_bundles = [b for b in ctrl.store.list_bundles() if b.bundle_kind == "test"]
        assert len(test_bundles) == 1
        assert test_bundles[0].event_code == "Manor"

        # 3) Robot arrives with Q48 (mismatch with Active=Q40!) + missed Q20 -> priority pulls Q48 & Q20 into _STAGING_INBOX
        q48_log = rio_logs / "FRC_20260329_150000_TXMAN_Q48.wpilog"
        q20_log = rio_logs / "FRC_20260329_130000_TXMAN_Q20.wpilog"
        build_synthetic_wpilog(q48_log, enabled_segments=[(1.0, 145.0, False)], total_duration_s=155.0)
        build_synthetic_wpilog(q20_log, enabled_segments=[(1.0, 145.0, False)], total_duration_s=155.0)
        for p in (q48_log, q20_log):
            p.write_bytes(p.read_bytes() + b"\x00" * 55_000)

        ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        assert await ctrl.robot_worker.sync_once() == 2

        staged_runs = ctrl.state.list_staged_runs()
        assert len(staged_runs) == 2
        q48_card = next(g for g in staged_runs if g.suggested_match_label == "Q48")
        assert q48_card.is_mismatch is True
        # Early field video in Q40 is offered for rescue!
        assert len(q48_card.recent_active_files) == 1

        # Switch to Q48 & rescue the early video from Q40 -> Q48
        await ctrl.state.assign_staged_files(
            [f.relative_path for f in q48_card.files],
            target_mode="match",
            match_label="Q48",
            switch_active_match=True,
            also_move_recent_from_bundle_id=q48_card.recent_active_files[0].bundle_id,
            also_move_recent_paths=[q48_card.recent_active_files[0].relative_path],
        )
        assert ctrl.state.active_match_label == "Q48"
        q48_b = ctrl.store.get_bundle("2026_Manor_Q48")
        assert q48_b is not None
        assert {f.category for f in q48_b[1].files} == {"robot_log", "field_video"}
        assert ctrl.store.get_bundle("2026_Manor_Q40") is None

        # Park remaining Q20 into Unsorted
        assert await ctrl.state.park_all_staged_to_unsorted() == 1
        assert len(ctrl.state.list_staged_runs()) == 0


@pytest.mark.asyncio
async def test_debrief_tablet_prunes_stale_moved_files_and_reassigned_bundles(tmp_path: Path) -> None:
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        shuttle_mount_paths=[],
        scan_system_drives=False,
        enable_mdns=False,
    )
    ctrl = CartHubController(cart_cfg)
    await ctrl.initialize()

    bdir, _ = ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=40, display_name="Q40"
    )
    f1 = bdir / "robot" / "a.wpilog"
    f1.parent.mkdir(parents=True, exist_ok=True)
    f1.write_bytes(b"WPILOG_A")
    f2 = bdir / "video" / "clip.mp4"
    f2.parent.mkdir(parents=True, exist_ok=True)
    f2.write_bytes(b"MP4_B")

    from frc_match_core import BundleFileEntry, compute_file_sha256

    for rel, cat, path in [
        ("robot/a.wpilog", "robot_log", f1),
        ("video/clip.mp4", "field_video", f2),
    ]:
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=rel,
                category=cat,  # type: ignore[arg-type]
                source_device="test",
                original_filename=path.name,
                size_bytes=path.stat().st_size,
                sha256=compute_file_sha256(path),
            ),
        )

    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=ctrl)
    debrief = DebriefSyncClient(
        device_id="debrief-1",
        label="Debrief 1",
        cart_url="http://cart-hub",
        archive_root=tmp_path / "debrief_data",
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app), base_url="http://cart-hub"
    ) as api:
        await debrief.sync_once(http_client=api)
        assert (tmp_path / "debrief_data" / "2026_Manor" / "Q40" / "video" / "clip.mp4").is_file()

        # Move clip.mp4 from Q40 -> Q42 on Cart
        ctrl.store.move_file(
            "2026_Manor_Q40",
            "video/clip.mp4",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=42,
            target_display_name="Q42",
        )
        await debrief.sync_once(http_client=api)
        assert not (tmp_path / "debrief_data" / "2026_Manor" / "Q40" / "video" / "clip.mp4").exists()
        assert (tmp_path / "debrief_data" / "2026_Manor" / "Q42" / "video" / "clip.mp4").is_file()

        # Reassign Q40 completely -> Q41; Q40 folder on debrief tablet must be removed!
        ctrl.store.merge_bundle(
            "2026_Manor_Q40",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=41,
            target_display_name="Q41",
        )
        await debrief.sync_once(http_client=api)
        assert debrief.store.get_bundle("2026_Manor_Q40") is None
        assert debrief.store.get_bundle("2026_Manor_Q41") is not None


@pytest.mark.asyncio
async def test_limelight_single_clip_with_skewed_clock_routes_to_active_match(tmp_path: Path) -> None:
    ll_dir = tmp_path / "ll_front"
    seed_sample_recordings(ll_dir, clip_name="rewind_20220101_000010")

    async with MockLimelightServer(recordings_dir=ll_dir, simulate_flush_seconds=0.1) as ll_srv:
        from frc_match_core.config import LimelightConfig

        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            limelights=[LimelightConfig(name="limelight-front", host=ll_srv.host, port=ll_srv.port)],
            limelight_flush_poll_interval=0.05,
            limelight_flush_max_wait=1.0,
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=12)

        assert await ctrl.limelight_worker.sync_once() == 1
        q12 = ctrl.store.get_bundle("2026_Manor_Q12")
        assert q12 is not None
        assert any(f.category == "limelight_video" for f in q12[1].files)
