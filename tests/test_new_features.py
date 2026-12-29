"""Tests for CTRE .hoot logs, DS logs, custom match-labeled video, and debrief tablet sync."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import (
    BundleFileEntry,
    compute_file_sha256,
    is_ds_log,
    is_hoot_log,
    parse_video_match_label,
)
from pit_agent.cloud_uploader import priority_for_file

from tools.debrief_sync_client import DebriefSyncClient
from tools.ds_log_pusher import DsLogPusher
from tools.mock_media_drop import create_mock_video
from tools.mock_roborio_sftp import MockRoboRioServer


def test_hoot_ds_log_detectors_and_cloud_priority() -> None:
    assert is_hoot_log("rio_2026-06-29_04-05-06.hoot") is True
    assert is_hoot_log("FRC_20260329_143001_TXMAN_Q42.wpilog") is False
    assert is_ds_log("2026_03_29 14_30_01 Sun.dslog") is True
    assert is_ds_log("2026_03_29 14_30_01 Sun.dsevents") is True
    assert is_ds_log("notes.txt") is False

    for category in ("robot_log", "hoot_log", "ds_log"):
        assert priority_for_file(category, f"robot/sample.{category}") == 10


def test_parse_video_match_label_sidecar_and_inline_filename(tmp_path: Path) -> None:
    # 1. Explicit sidecar fields
    clip1 = tmp_path / "VID_20260329_143001.mp4"
    sidecar1 = tmp_path / "VID_20260329_143001.match.json"
    sidecar1.write_text(
        json.dumps(
            {
                "event_code": "txman",
                "match_type": "Q",
                "match_number": 42,
                "season_year": 2026,
            }
        ),
        encoding="utf-8",
    )
    hint1 = parse_video_match_label(clip1.name, sidecar_path=sidecar1)
    assert hint1 is not None
    assert hint1.event_code == "TXMAN"
    assert hint1.match_type == "Q"
    assert hint1.match_number == 42
    assert hint1.season_year == 2026
    assert hint1.source == "sidecar"

    # 2. Sidecar with combined match_label
    sidecar2 = tmp_path / "clip2.match.json"
    sidecar2.write_text(json.dumps({"event_code": "TXHOU", "match_label": "E11"}), encoding="utf-8")
    hint2 = parse_video_match_label("clip2.mp4", sidecar_path=sidecar2)
    assert hint2 is not None
    assert (hint2.event_code, hint2.match_type, hint2.match_number) == ("TXHOU", "E", 11)

    # 3. Inline filename with event + match
    hint3 = parse_video_match_label("TXMAN_Q53_VID_20260329_164813.mp4")
    assert hint3 is not None
    assert (hint3.event_code, hint3.match_type, hint3.match_number) == ("TXMAN", "Q", 53)
    assert hint3.source == "filename"

    # 4. Inline filename with match only
    hint4 = parse_video_match_label("P7_fieldcam.mov", default_event="TXHOU")
    assert hint4 is not None
    assert (hint4.event_code, hint4.match_type, hint4.match_number) == ("TXHOU", "P", 7)

    # 5. Unlabeled camera filename falls back to None
    assert parse_video_match_label("VID_20260329_143001.mp4") is None
    assert parse_video_match_label("GH010042.MP4") is None


@pytest.mark.asyncio
async def test_ctre_hoot_ingested_from_nested_subdir_alongside_wpilog(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    now = time.time()

    wpilog = rio_logs / "FRC_20260329_143001_TXMAN_Q42.wpilog"
    wpilog.write_bytes(b"WPILOG\x00\x01" + os.urandom(70_000))
    os.utime(wpilog, (now - 10, now - 10))

    # Real CTRE Phoenix 6 SignalLogger often stores .hoot files inside timestamped subdirectories
    hoot_subdir = rio_logs / "2026-03-29_14-30-01"
    hoot_subdir.mkdir()
    hoot = hoot_subdir / "rio_2026-03-29_14-30-01.hoot"
    hoot.write_bytes(b"HOOTv2\x00\x00" + os.urandom(65_000))
    os.utime(hoot, (now - 5, now - 5))

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            auto_pull_fms_logs=True,
            auto_pull_hoot_logs=True,
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()
        await ctrl.state.set_active_event("TXMAN", season_year=2026, source="pit")
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)

        # Verify /api/robot/logs exposes log_kind for both .wpilog and .hoot
        app = create_cart_app(cfg, start_workers=False, controller=ctrl)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://cart-hub"
        ) as api:
            resp = await api.get("/api/robot/logs")
            assert resp.status_code == 200
            listing = {item["filename"]: item for item in resp.json()}
            assert listing[wpilog.name]["log_kind"] == "wpilog"
            assert listing[hoot.name]["log_kind"] == "hoot"

        pulled = await ctrl.robot_worker.sync_once()
        assert pulled == 2
        assert ctrl.state.session.bundle_id == "2026_TXMAN_Q42"

        found = ctrl.store.get_bundle("2026_TXMAN_Q42")
        assert found is not None
        bdir, manifest = found
        by_cat = {f.category: f for f in manifest.files}
        assert "robot_log" in by_cat
        assert "hoot_log" in by_cat
        assert (bdir / by_cat["hoot_log"].relative_path).is_file()
        assert compute_file_sha256(bdir / by_cat["hoot_log"].relative_path) == compute_file_sha256(
            hoot
        )

        # Second scan is idempotent
        ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        assert await ctrl.robot_worker.sync_once() == 0


@pytest.mark.asyncio
async def test_match_labeled_video_sidecar_and_inline_auto_files_into_exact_match(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "android_sd"
    media_dir.mkdir()
    now = time.time()

    # Clip 1: unlabeled filename + custom Android app sidecar (.match.json) -> 2026_TXMAN/Q42
    clip1 = create_mock_video(media_dir, filename="VID_20260329_143001.mp4", size_bytes=40_000)
    sidecar1 = media_dir / "VID_20260329_143001.match.json"
    sidecar1.write_text(
        json.dumps({"event_code": "TXMAN", "match_type": "Q", "match_number": 42}),
        encoding="utf-8",
    )
    os.utime(clip1, (now - 10, now - 10))

    # Clip 2: inline match-tagged filename -> 2026_TXMAN/Q53
    clip2 = create_mock_video(media_dir, filename="TXMAN_Q53_VID_001.mp4", size_bytes=35_000)
    os.utime(clip2, (now - 5, now - 5))

    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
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
    await ctrl.state.set_active_event("TXMAN", season_year=2026, source="pit")

    pulled = await ctrl.media_worker.sync_once()
    assert pulled == 2

    q42 = ctrl.store.get_bundle("2026_TXMAN_Q42")
    q53 = ctrl.store.get_bundle("2026_TXMAN_Q53")
    assert q42 is not None and any(f.category == "field_video" for f in q42[1].files)
    assert q53 is not None and any(f.category == "field_video" for f in q53[1].files)

    # Also test browser upload with inline match tag -> uses Active Event (2026_TXMAN/E4)
    app = create_cart_app(cfg, start_workers=False, controller=ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://cart-hub"
    ) as api:
        resp = await api.post(
            "/api/media/upload",
            files={"file": ("TXHOU_E4_field.mp4", b"\x00\x00\x00\x18ftypmp42" + os.urandom(8192))},
        )
        assert resp.status_code == 200
    e4 = ctrl.store.get_bundle("2026_TXMAN_E4")
    assert e4 is not None and any(f.category == "field_video" for f in e4[1].files)


@pytest.mark.asyncio
async def test_ds_log_pusher_and_debrief_tablet_sync_end_to_end(tmp_path: Path) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    # Set active event TXMAN and active match Q42
    await ctrl.state.set_active_event("TXMAN", season_year=2026, source="pit")
    bdir, manifest = await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=42
    )
    bdir, manifest = ctrl.store.ensure_bundle(
        event_code="TXMAN",
        season_year=manifest.season_year,
        match_type="Q",
        match_number=42,
        display_name="Q42",
    )
    wpilog_path = bdir / "robot" / "FRC_20260329_143001_TXMAN_Q42.wpilog"
    wpilog_path.parent.mkdir(parents=True, exist_ok=True)
    wpilog_bytes = b"WPILOG\x00\x01" + os.urandom(32_000)
    wpilog_path.write_bytes(wpilog_bytes)
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path=f"robot/{wpilog_path.name}",
            category="robot_log",
            source_device="roborio",
            original_filename=wpilog_path.name,
            size_bytes=len(wpilog_bytes),
            sha256=compute_file_sha256(wpilog_path),
        ),
    )

    # Create mock Driver Station logs on a simulated DS laptop folder
    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir()
    dslog = ds_dir / "2026_03_29 14_30_01 Sun.dslog"
    dsevents = ds_dir / "2026_03_29 14_30_01 Sun.dsevents"
    dslog.write_bytes(b"DSLOG" + os.urandom(16_000))
    dsevents.write_bytes(b"DSEVENTS" + os.urandom(4_000))

    app = create_cart_app(cfg, start_workers=False, controller=ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://cart-hub"
    ) as api:
        # 1. Push DS logs via DsLogPusher (requires stability across 2 consecutive polls)
        pusher = DsLogPusher(
            cart_url="http://cart-hub",
            log_dir=ds_dir,
            max_age_hours=24.0,
            state_path=tmp_path / "ds_pusher_state.json",
        )
        assert await pusher.sync_once(http_client=api) == 0
        pushed = await pusher.sync_once(http_client=api)
        assert pushed == 2
        # Third poll is deduplicated
        assert await pusher.sync_once(http_client=api) == 0

        status_resp = await api.get("/api/status")
        assert status_resp.status_code == 200
        status_json = status_resp.json()
        assert status_json["ds_logs_ingested"] == 2
        assert status_json["debrief_any_ready"] is False

        # 2. Sync latest match bundle to a docked debrief tablet via DebriefSyncClient
        tablet_dest = tmp_path / "debrief_tablet_data"
        debrief_client = DebriefSyncClient(
            device_id="debrief-tablet-1",
            label="Debrief 1",
            cart_url="http://cart-hub",
            archive_root=tablet_dest,
            max_recent_bundles=1,
        )
        synced = await debrief_client.sync_once(http_client=api)
        assert synced == 3  # 1 wpilog + 2 ds logs

        # Verify files & manifest landed cleanly on the tablet with intact hashes
        tablet_bundle = tablet_dest / "2026_TXMAN" / "Q42"
        assert (tablet_bundle / "manifest.json").is_file()
        assert compute_file_sha256(tablet_bundle / "robot" / wpilog_path.name) == compute_file_sha256(
            wpilog_path
        )
        assert compute_file_sha256(
            tablet_bundle / "driverstation" / dslog.name
        ) == compute_file_sha256(dslog)
        assert compute_file_sha256(
            tablet_bundle / "driverstation" / dsevents.name
        ) == compute_file_sha256(dsevents)

        # Verify Cart Hub live status shows green "ready to unplug" for Debrief 1
        status_after = (await api.get("/api/status")).json()
        assert status_after["debrief_any_ready"] is True
        assert status_after["debrief_ready_labels"] == ["Debrief 1"]
        updated_manifest = ctrl.store.get_bundle(manifest.bundle_id)
        assert updated_manifest is not None
        assert updated_manifest[1].sync_state.debrief_devices == "complete"

        # Idempotent re-sync pulls 0 files
        assert await debrief_client.sync_once(http_client=api) == 0

        # Simulate tablet being unplugged (heartbeat silent > 12s)
        ctrl.state.debrief_last_seen_mono["debrief-tablet-1"] = time.monotonic() - 20.0
        status_unplugged = (await api.get("/api/status")).json()
        assert status_unplugged["debrief_any_ready"] is False
        assert status_unplugged["debrief_devices"][0]["connected"] is False
        assert status_unplugged["debrief_devices"][0]["status"] == "unplugged"
