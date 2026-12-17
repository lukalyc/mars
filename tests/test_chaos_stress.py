"""Chaos, fault-injection, offline edit convergence, and 200-bundle stress tests."""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import (
    BundleFileEntry,
    LimelightConfig,
    MatchManifest,
    StagedFileItem,
    build_synthetic_wpilog,
    cleanup_part_files,
    compute_file_sha256,
    group_staged_runs,
    inspect_wpilog,
)
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig

from tools.debrief_sync_client import DebriefSyncClient
from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_media_drop import create_mock_video, init_mock_shuttle
from tools.mock_roborio_sftp import MockRoboRioServer


def test_corrupt_and_truncated_wpilog_resilience(tmp_path: Path) -> None:
    """inspect_wpilog() must never crash on empty, truncated, or malformed logs."""
    payloads = {
        "empty.wpilog": b"",
        "short_magic.wpilog": b"WPI",
        "bad_magic.wpilog": b"NOTLOG\x00\x01\x00\x00\x00\x00garbage",
        "bad_version.wpilog": b"WPILOG\x99\x99\x00\x00\x00\x00",
        "truncated_header_extra.wpilog": b"WPILOG\x00\x01\xff\x00\x00\x00abc",
        "corrupt_record_len.wpilog": b"WPILOG\x00\x01\x00\x00\x00\x00\x33\x01\xff\xff\xff\xff",
        "random_bytes.wpilog": os.urandom(4096),
    }
    for name, data in payloads.items():
        fpath = tmp_path / name
        fpath.write_bytes(data)
        res = inspect_wpilog(fpath)
        assert res.was_enabled is None

    # Truncated valid wpilog mid-record still inspects cleanly without raising
    full_path = tmp_path / "full_valid.wpilog"
    build_synthetic_wpilog(full_path, enabled_segments=[(1.0, 9.0, True)], total_duration_s=15.0)
    valid_bytes = full_path.read_bytes()
    trunc_path = tmp_path / "trunc_valid.wpilog"
    trunc_path.write_bytes(valid_bytes[: max(16, len(valid_bytes) // 2)])
    res_trunc = inspect_wpilog(trunc_path)
    assert res_trunc.valid_wpilog is True


@pytest.mark.asyncio
async def test_robot_worker_handles_corrupt_logs_and_malformed_clustering(tmp_path: Path) -> None:
    """Mixed valid + corrupt .wpilog and truncated .hoot must not stall or crash robot_worker."""
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    now = time.time()

    valid = rio_logs / "FRC_20260401_140000_Manor_Q42.wpilog"
    build_synthetic_wpilog(valid, enabled_segments=[(1.0, 13.0, True)], total_duration_s=20.0)
    os.utime(valid, (now - 10, now - 10))

    corrupt = rio_logs / "FRC_20260401_140005_Manor_Q42_corrupt.wpilog"
    corrupt.write_bytes(b"WPILOG\x00\x01\x00\x00\x00\x00" + os.urandom(60_000))
    os.utime(corrupt, (now - 5, now - 5))

    trunc_hoot = rio_logs / "ctre_trunc.hoot"
    trunc_hoot.write_bytes(b"HOOT" + os.urandom(55_000))
    os.utime(trunc_hoot, (now - 4, now - 4))

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data" / "cart_hub"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            min_log_size_bytes=100,
            limelights=[],
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()
        await ctrl.state.set_active_event("Manor", source="pit")
        await ctrl.state.set_manual_match(event_code="Manor", match_type="Q", match_number=42)

        pulled = await ctrl.robot_worker.sync_once()
        assert pulled == 3
        status = await ctrl.state.build_live_status()
        assert status.robot_safe_to_power_off is True

    # Malformed / missing timestamps in group_staged_runs must cluster deterministically
    skewed_items = [
        StagedFileItem(
            relative_path="robot/a.wpilog",
            category="robot_log",
            original_filename="a.wpilog",
            size_bytes=60_000,
            source_device="roborio",
            captured_at=None,
            wpilog_was_enabled=True,
        ),
        StagedFileItem(
            relative_path="limelight/skewed.mp4",
            category="limelight_video",
            original_filename="skewed.mp4",
            size_bytes=120_000,
            source_device="limelight-front",
            captured_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        ),
    ]
    groups = group_staged_runs(skewed_items, active_match_label="Q42")
    assert len(groups) >= 1


@pytest.mark.asyncio
async def test_concurrent_multi_source_faults_and_clean_recovery(tmp_path: Path) -> None:
    """Mid-transfer faults across RIO, Limelight, Shuttle, and Pit leave zero .part files and recover."""
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    rio_file = rio_logs / "FRC_20260401_150000_Manor_Q55.wpilog"
    build_synthetic_wpilog(rio_file, enabled_segments=[(1.0, 16.0, True)], total_duration_s=20.0)

    ll_dir = tmp_path / "ll_front"
    seed_sample_recordings(ll_dir, clip_name="recording_0055")

    media_dir = tmp_path / "media_sd"
    media_dir.mkdir()
    clip = create_mock_video(media_dir, filename="VID_Q55.mp4", size_bytes=64_000)
    os.utime(clip, (time.time(), time.time()))

    shuttle_dir = tmp_path / "shuttle"
    init_mock_shuttle(shuttle_dir, team_number=118)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        async with MockLimelightServer(recordings_dir=ll_dir, simulate_flush_seconds=0.05) as ll_srv:
            cart_cfg = CartConfig(
                data_dir=str(tmp_path / "cart_data" / "cart_hub"),
                roborio_host=rio_srv.host,
                roborio_port=rio_srv.port,
                min_log_size_bytes=100,
                limelights=[LimelightConfig(name="limelight-front", host=ll_srv.host, port=ll_srv.port)],
                limelight_flush_poll_interval=0.05,
                media_watch_dirs=[str(media_dir)],
                shuttle_mount_paths=[str(shuttle_dir)],
                scan_system_drives=False,
                enable_mdns=False,
                enable_adb_adapter=False,
                enable_ifuse_adapter=False,
            )
            cart_ctrl = CartHubController(cart_cfg)
            await cart_ctrl.initialize()
            await cart_ctrl.state.set_active_event("Manor", source="pit")
            await cart_ctrl.state.set_manual_match(event_code="Manor", match_type="Q", match_number=55)

            # Simulate leftover .part file cleaned up at startup/explicit cleanup
            bdir, _ = cart_ctrl.store.ensure_bundle(
                event_code="Manor", season_year=2026, match_type="Q", match_number=55, display_name="Q55"
            )
            stale_part = bdir / "robot" / ".stale.wpilog.part"
            stale_part.parent.mkdir(parents=True, exist_ok=True)
            stale_part.write_bytes(b"partial")
            assert cleanup_part_files(cart_cfg.archive_dir) >= 1
            assert not stale_part.exists()

            # Simulate Limelight HTTP fault on first attempt (unreachable port), then recover
            orig_ll_port = cart_ctrl.config.limelights[0].port
            cart_ctrl.config.limelights[0].port = 1
            assert await cart_ctrl.limelight_worker.sync_once() == 0
            cart_ctrl.config.limelights[0].port = orig_ll_port

            # Normal ingest succeeds across all 3 sources
            assert await cart_ctrl.robot_worker.sync_once() == 1
            assert await cart_ctrl.limelight_worker.sync_once() == 1
            assert await cart_ctrl.media_worker.sync_once() == 1

            # Simulate Shuttle SSD write failure once (isolated without raising), then recover cleanly
            with patch(
                "cart_hub.workers.shuttle_worker.StreamingAtomicWriter",
                side_effect=OSError("Simulated USB shuttle unplug"),
            ):
                assert await cart_ctrl.shuttle_worker.mirror_once() == 0
                assert cart_ctrl.state.shuttle_state_obj == "error"
                assert cart_ctrl.state.shuttle_device.status == "error"
                assert "Simulated USB shuttle unplug" in (cart_ctrl.state.shuttle_device.error or "")

            mirrored = await cart_ctrl.shuttle_worker.mirror_once()
            assert mirrored >= 3
            assert cart_ctrl.state.shuttle_state_obj == "synced"
            assert cart_ctrl.state.shuttle_device.status == "complete"
            assert cart_ctrl.state.shuttle_device.error is None
            assert list(cart_cfg.archive_dir.rglob("*.part")) == []
            assert list(shuttle_dir.rglob("*.part")) == []


@pytest.mark.asyncio
async def test_offline_unsorted_move_on_pit_converges_on_cart_without_shuttle_resurrection(
    tmp_path: Path,
) -> None:
    """Moving _UNSORTED files on Pit while Cart is away converges to Cart and never resurrects from Shuttle."""
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    disabled_log = rio_logs / "FRC_20260401_160000.wpilog"
    build_synthetic_wpilog(
        disabled_log, enabled_segments=[], total_duration_s=10.0, fms_attached=False
    )

    shuttle_dir = tmp_path / "shuttle"
    init_mock_shuttle(shuttle_dir, team_number=118)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cart_cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data" / "cart_hub"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            min_log_size_bytes=100,
            limelights=[],
            shuttle_mount_paths=[str(shuttle_dir)],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        )
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        await cart_ctrl.state.set_active_event("Manor", source="pit")

        # Disabled-only log auto-parks in _UNSORTED and mirrors to Shuttle + Pit
        assert await cart_ctrl.robot_worker.sync_once() == 1
        unsorted_cart = [b for b in cart_ctrl.store.list_bundles() if b.bundle_kind == "unsorted"]
        assert len(unsorted_cart) == 1
        unsorted_id = unsorted_cart[0].bundle_id
        rel_path = unsorted_cart[0].files[0].relative_path
        await cart_ctrl.shuttle_worker.mirror_once()

        pit_cfg = PitConfig(
            archive_root=str(tmp_path / "pit_archive"),
            data_dir=str(tmp_path / "pit_data" / "pit_agent"),
            enable_mdns=False,
            ffmpeg_enabled=False,
            rclone_enabled=False,
            scan_system_drives=False,
            extra_shuttle_watch_dirs=[str(shuttle_dir)],
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()
        await pit_ctrl.set_active_event("Manor")

        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)

        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=cart_app), base_url="http://cart") as cart_api,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=pit_app), base_url="http://pit") as pit_api,
        ):
            await pit_ctrl.sync_engine.sync_from_cart_http("http://cart", http_client=cart_api)
            assert len(pit_ctrl.store.list_bundles()) == 1

            # Cart goes to field; Pit operator moves the unsorted file into 2026_Manor_Q60
            move_res = await pit_api.post(
                f"/api/matches/{unsorted_id}/move-file",
                json={"relative_path": rel_path, "match_label": "Q60", "event_code": "Manor"},
            )
            assert move_res.status_code == 200
            assert pit_ctrl.store.get_bundle(unsorted_id) is None
            assert pit_ctrl.store.get_bundle("2026_Manor_Q60") is not None

            # Re-scanning Shuttle SSD must NOT resurrect the moved file back into _UNSORTED
            assert await pit_ctrl.shuttle_watcher.scan_once() == 0
            assert pit_ctrl.store.get_bundle(unsorted_id) is None

            # Cart returns and Pit syncs edits -> Cart converges to 2026_Manor_Q60
            await pit_ctrl.sync_engine.sync_from_cart_http("http://cart", http_client=cart_api)
            assert cart_ctrl.store.get_bundle(unsorted_id) is None
            q60_cart = cart_ctrl.store.get_bundle("2026_Manor_Q60")
            assert q60_cart is not None and len(q60_cart[1].files) == 1


@pytest.mark.asyncio
async def test_debrief_client_excludes_staging_unsorted_and_prunes_moved_files(
    tmp_path: Path,
) -> None:
    """DebriefSyncClient never pulls _STAGING/_UNSORTED and prunes stale files/bundles."""
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data" / "cart_hub"),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()
    await cart_ctrl.state.set_active_event("Manor", source="pit")

    # Seed 1 match bundle with 2 files, 1 _UNSORTED, and 1 _STAGING_INBOX
    bdir, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=70, display_name="Q70"
    )
    for rel, cat, content in (
        ("robot/Q70.wpilog", "robot_log", b"WPILOG\x00\x01" + b"\x01" * 4096),
        ("video/Q70.mp4", "field_video", b"\x00\x00\x00\x18ftypmp42" + b"\x02" * 4096),
    ):
        fpath = bdir / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_bytes(content)
        cart_ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=rel,
                category=cat,
                original_filename=Path(rel).name,
                size_bytes=len(content),
                source_device="test",
                sha256=compute_file_sha256(fpath),
            ),
        )

    udir, _ = cart_ctrl.state.ensure_unsorted_bundle("20260401_170000")
    upath = udir / "robot" / "disabled.wpilog"
    upath.parent.mkdir(parents=True, exist_ok=True)
    upath.write_bytes(b"WPILOG" + b"\x03" * 2048)
    cart_ctrl.store.record_file(
        udir,
        BundleFileEntry(
            relative_path="robot/disabled.wpilog",
            category="robot_log",
            original_filename="disabled.wpilog",
            size_bytes=2054,
            source_device="roborio",
            sha256=compute_file_sha256(upath),
        ),
    )

    sdir, _ = cart_ctrl.state.ensure_staging_bundle()
    spath = sdir / "robot" / "staged.wpilog"
    spath.parent.mkdir(parents=True, exist_ok=True)
    spath.write_bytes(b"WPILOG" + b"\x04" * 2048)
    cart_ctrl.store.record_file(
        sdir,
        BundleFileEntry(
            relative_path="robot/staged.wpilog",
            category="robot_log",
            original_filename="staged.wpilog",
            size_bytes=2054,
            source_device="roborio",
            sha256=compute_file_sha256(spath),
        ),
    )

    debrief_root = tmp_path / "debrief_cache"
    debrief = DebriefSyncClient(
        device_id="debrief-1",
        label="Debrief 1",
        cart_url="http://cart",
        archive_root=debrief_root,
    )
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app), base_url="http://cart"
    ) as api:
        pulled = await debrief.sync_once(http_client=api)
        assert pulled == 2
        assert debrief.store.get_bundle("2026_Manor_Q70") is not None
        assert len(debrief.store.list_bundles()) == 1

        # Move video file out of Q70 into Q71 -> debrief must prune stale video from Q70 and pull Q71
        move_res = await api.post(
            "/api/bundles/2026_Manor_Q70/move-file",
            json={"relative_path": "video/Q70.mp4", "match_label": "Q71", "event_code": "Manor"},
        )
        assert move_res.status_code == 200
        await debrief.sync_once(http_client=api)
        q70_local = debrief.store.get_bundle("2026_Manor_Q70")
        q71_local = debrief.store.get_bundle("2026_Manor_Q71")
        assert q70_local is not None and len(q70_local[1].files) == 1
        assert not (q70_local[0] / "video" / "Q70.mp4").exists()
        assert q71_local is not None and len(q71_local[1].files) == 1


@pytest.mark.asyncio
async def test_200_bundle_scale_latency_and_persistent_sqlite(tmp_path: Path) -> None:
    """200 bundles (800 files) stay fast on Cart/Pit endpoints with persistent SQLite connection."""
    connect_calls = 0
    real_connect = sqlite3.connect

    def counting_connect(*args, **kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return real_connect(*args, **kwargs)

    with patch("frc_match_core.ledger.sqlite3.connect", side_effect=counting_connect):
        cart_cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data" / "cart_hub"),
            limelights=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        )
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        await cart_ctrl.state.set_active_event("Manor", source="pit")

        pit_cfg = PitConfig(
            archive_root=str(tmp_path / "pit_archive"),
            data_dir=str(tmp_path / "pit_data" / "pit_agent"),
            enable_mdns=False,
            ffmpeg_enabled=False,
            rclone_enabled=False,
            scan_system_drives=False,
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()

        base_ts = datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc)
        for idx in range(1, 201):
            ev = "Manor" if idx <= 120 else "TXCLE"
            num = idx if idx <= 120 else idx - 120
            for store in (cart_ctrl.store, pit_ctrl.store):
                bdir, _ = store.ensure_bundle(
                    event_code=ev,
                    season_year=2026,
                    match_type="Q",
                    match_number=num,
                    display_name=f"Q{num}",
                )
                for rel, cat in (
                    (f"robot/Q{num}.wpilog", "robot_log"),
                    (f"robot/Q{num}.hoot", "hoot_log"),
                    (f"limelight/Q{num}_front.mp4", "limelight_video"),
                    (f"video/Q{num}.mp4", "field_video"),
                ):
                    fpath = bdir / rel
                    fpath.parent.mkdir(parents=True, exist_ok=True)
                    fpath.write_bytes(b"DATA" + idx.to_bytes(4, "little"))
                    store.record_file(
                        bdir,
                        BundleFileEntry(
                            relative_path=rel,
                            category=cat,
                            original_filename=Path(rel).name,
                            size_bytes=8,
                            source_device="stress",
                            captured_at=base_ts + timedelta(minutes=idx),
                            sha256=f"{idx:064x}",
                        ),
                    )

        # Cold list_bundles populates cache; warm calls should be very fast
        assert len(cart_ctrl.store.list_bundles()) == 200
        assert len(pit_ctrl.store.list_bundles()) == 200

        with patch.object(MatchManifest, "model_validate", side_effect=AssertionError("unexpected re-parse")):
            t0 = time.perf_counter()
            assert len(cart_ctrl.store.list_bundles()) == 200
            status = await cart_ctrl.state.build_live_status()
            assert status.match_count == 200
            assert cart_ctrl.state.list_staged_runs() == []
            elapsed_cart = time.perf_counter() - t0
            assert elapsed_cart < 1.5

        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=cart_app), base_url="http://cart") as cart_api,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=pit_app), base_url="http://pit") as pit_api,
        ):
            t1 = time.perf_counter()
            b_resp = await cart_api.get("/api/bundles?role=ds")
            m_resp = await pit_api.get("/api/matches")
            s_resp = await pit_api.get("/api/status")
            elapsed_api = time.perf_counter() - t1

            assert b_resp.status_code == 200 and len(b_resp.json()) == 200
            assert m_resp.status_code == 200 and len(m_resp.json()) == 200
            assert s_resp.status_code == 200 and s_resp.json()["matches_total"] == 200
            assert elapsed_api < 2.0

        await cart_ctrl.ledger.close()
        await pit_ctrl.ledger.close()

    # Exactly 1 connection per TransferLedger (Cart + Pit = 2)
    assert connect_calls == 2
