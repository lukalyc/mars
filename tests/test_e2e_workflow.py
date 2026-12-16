"""End-to-end workflow test: Mock roboRIO + Limelight + Media -> Cart Hub -> Shuttle SSD -> Pit Agent -> Cloud Priority Queue."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import LimelightConfig, compute_file_sha256
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig

from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_media_drop import create_mock_video, init_mock_shuttle
from tools.mock_roborio_sftp import MockRoboRioServer


@pytest.mark.asyncio
async def test_full_competition_match_pipeline_end_to_end(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    header = b"WPILOG\x00\x01\x00\x00\x00\x00"
    rio_files = {
        "FRC_20260329_143001_TXMAN_Q42.wpilog": 90_000,
        "FRC_20260321_195500_TXHOU_E11.wpilog": 95_000,
        "FRC_20260626_213946_TXHOU1_Q23.wpilog": 70_000,
        "FRC_20260626_214023_TXHOU1_Q23.wpilog": 75_000,
        "FRC_20260320_140215.wpilog": 65_000,  # non-FMS
        "FRC_20260329_140000.wpilog": 10_000,  # boot stub (< 50 KB)
    }
    for name, sz in rio_files.items():
        (rio_logs / name).write_bytes(header + os.urandom(sz - len(header)))

    ll_dir = tmp_path / "ll_front"
    seed_sample_recordings(ll_dir, clip_name="recording_0042")

    media_dir = tmp_path / "media_tablet"
    media_dir.mkdir()
    field_clip = create_mock_video(media_dir, filename="VID_20260329_143200.mp4", size_bytes=85_000)
    os.utime(field_clip, (time.time(), time.time()))

    shuttle_dir = tmp_path / "shuttle_ssd"
    init_mock_shuttle(shuttle_dir, team_number=118)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        async with MockLimelightServer(
            recordings_dir=ll_dir, simulate_flush_seconds=0.25
        ) as ll_srv:
            cart_cfg = CartConfig(
                team_number=118,
                data_dir=str(tmp_path / "cart_data"),
                roborio_host=rio_srv.host,
                roborio_port=rio_srv.port,
                limelights=[
                    LimelightConfig(name="limelight-front", host=ll_srv.host, port=ll_srv.port)
                ],
                limelight_flush_poll_interval=0.1,
                limelight_flush_max_wait=2.0,
                media_watch_dirs=[str(media_dir)],
                shuttle_mount_paths=[str(shuttle_dir)],
                scan_system_drives=False,
                enable_mdns=False,
                enable_adb_adapter=False,
                enable_ifuse_adapter=False,
                auto_pull_non_fms_logs=False,
            )
            cart_ctrl = CartHubController(cart_cfg)
            await cart_ctrl.initialize()
            await cart_ctrl.state.set_active_event("TXMAN", source="pit")

            # Stage 1: Cart ingests Robot logs (staged because multiple FMS matches arrived with Active Match unset)
            pulled_rio = await cart_ctrl.robot_worker.sync_once()
            assert pulled_rio == 4  # 4 FMS logs pulled; boot stub & non-FMS skipped
            for card in cart_ctrl.state.list_staged_runs():
                label = card.suggested_match_label or "Q42"
                await cart_ctrl.state.assign_staged_files(
                    [f.relative_path for f in card.files],
                    target_mode="match",
                    match_label=label,
                    event_code="TXMAN",
                    switch_active_match=(label == "Q42"),
                )

            pulled_ll = await cart_ctrl.limelight_worker.sync_once()
            assert pulled_ll == 1

            pulled_media = await cart_ctrl.media_worker.sync_once()
            assert pulled_media == 1

            cart_status = await cart_ctrl.state.build_live_status()
            assert cart_status.robot_safe_to_power_off is True
            assert cart_status.media_safe_to_unplug is True

            # Stage 2: Continuous mirror onto FRC_SHUTTLE + Safe Eject
            mirrored = await cart_ctrl.shuttle_worker.mirror_once()
            assert mirrored >= 7
            eject = await cart_ctrl.shuttle_worker.safe_eject()
            assert eject["status"] == "safe_to_pull"

            # Stage 3: Pit Agent ingests via Cart HTTP AND verifies Shuttle SSD causes 0 duplicate copies
            cloud_uploads: list[tuple[Path, str]] = []

            async def record_upload(local_path: Path, remote_dest: str) -> None:
                cloud_uploads.append((local_path, remote_dest))

            pit_cfg = PitConfig(
                team_number=118,
                archive_root=str(tmp_path / "pit_archive"),
                data_dir=str(tmp_path / "pit_data"),
                enable_mdns=False,
                ffmpeg_enabled=False,
                rclone_enabled=True,
                scan_system_drives=False,
                extra_shuttle_watch_dirs=[str(shuttle_dir)],
            )
            pit_ctrl = PitAgentController(pit_cfg, upload_executor=record_upload)
            await pit_ctrl.initialize()

            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            transport = httpx.ASGITransport(app=cart_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
                pit_http_pulled = await pit_ctrl.sync_engine.sync_from_cart_http(
                    "http://cart-hub", http_client=api
                )
            assert pit_http_pulled == 7  # 4 logs + avi + manifest + field_video

            # Shuttle SSD plug-in after Cart HTTP sync must deduplicate cleanly
            shuttle_pulled = await pit_ctrl.shuttle_watcher.scan_once()
            assert shuttle_pulled == 0
            assert pit_ctrl.status.shuttle_safe_to_remove is True

            # Verify Cart Hub recorded Pit sync completion
            updated_cart_status = await cart_ctrl.state.build_live_status()
            assert updated_cart_status.unsynced_pit_bundles == 0

            # Verify SHA-256 parity across Cart NVMe, Shuttle SSD, and Pit Archive for Q23 reboot pair & Q42
            for b in pit_ctrl.store.list_bundles():
                cart_bdir = cart_ctrl.store.bundle_path(b.event_dir, b.match_dir)
                shuttle_bdir = shuttle_dir / b.event_dir / b.match_dir
                pit_bdir = pit_ctrl.store.bundle_path(b.event_dir, b.match_dir)
                for entry in b.files:
                    h_cart = compute_file_sha256(cart_bdir / entry.relative_path)
                    h_shuttle = compute_file_sha256(shuttle_bdir / entry.relative_path)
                    h_pit = compute_file_sha256(pit_bdir / entry.relative_path)
                    assert h_cart == h_shuttle == h_pit == entry.sha256

            # Stage 4: Drain priority cloud queue and assert strict 3-tier order across all matches
            await pit_ctrl.cloud_uploader.drain_queue()
            await asyncio.sleep(0.01)
            dests = [dest for _, dest in cloud_uploads]
            wpilog_idx = [i for i, d in enumerate(dests) if d.endswith(".wpilog")]
            field_idx = [i for i, d in enumerate(dests) if "/video/" in d]
            ll_idx = [i for i, d in enumerate(dests) if "/limelight/" in d]
            assert len(wpilog_idx) == 4
            assert len(field_idx) == 1
            assert len(ll_idx) == 2
            assert max(wpilog_idx) < min(field_idx)
            assert max(field_idx) < min(ll_idx)
