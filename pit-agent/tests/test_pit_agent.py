"""Tests for Pit Agent: Cart HTTP sync, Shuttle SSD ingest, deduplication, and 3-tier priority uploads."""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core.config import LimelightConfig
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig

from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_media_drop import create_mock_video, init_mock_shuttle
from tools.mock_roborio_sftp import MockRoboRioServer, seed_sample_logs


@pytest.mark.asyncio
async def test_pit_agent_syncs_cart_and_shuttle_without_duplicates_and_prioritizes_uploads(
    tmp_path: Path,
) -> None:
    rio_logs = tmp_path / "rio_logs"
    seed_sample_logs(rio_logs)
    ll_dir = tmp_path / "ll_front"
    seed_sample_recordings(ll_dir, clip_name="recording_0042")
    media_dir = tmp_path / "media_sd"
    media_dir.mkdir()
    shuttle_dir = tmp_path / "shuttle_ssd"
    init_mock_shuttle(shuttle_dir, team_number=118)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        async with MockLimelightServer(recordings_dir=ll_dir) as ll_srv:
            cart_cfg = CartConfig(
                data_dir=str(tmp_path / "cart_data"),
                roborio_host=rio_srv.host,
                roborio_port=rio_srv.port,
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
            await cart_ctrl.state.set_active_event("TXMAN", source="pit")

            # Ingest robot logs, assign staged runs, then ingest limelight clip and field video onto Cart Hub, then mirror to Shuttle
            await cart_ctrl.robot_worker.sync_once()
            for card in cart_ctrl.state.list_staged_runs():
                label = card.suggested_match_label or "Q42"
                await cart_ctrl.state.assign_staged_files(
                    [f.relative_path for f in card.files],
                    target_mode="match",
                    match_label=label,
                    event_code="TXMAN",
                    switch_active_match=(label == "Q42"),
                )
            await cart_ctrl.limelight_worker.sync_once()
            clip = create_mock_video(media_dir, filename="VID_Q42.mp4", size_bytes=64_000)
            os.utime(clip, (time.time(), time.time()))
            await cart_ctrl.media_worker.sync_once()
            await cart_ctrl.shuttle_worker.mirror_once()

            # Record simulated rclone upload sequence & test retry backoff
            uploaded_order: list[str] = []
            fail_first: dict[str, str | None] = {"dest": None}

            async def mock_rclone_executor(local_path: Path, remote_dest: str) -> None:
                if fail_first["dest"] is None:
                    fail_first["dest"] = remote_dest
                    raise RuntimeError("Simulated flaky pit Wi-Fi / uplink")
                uploaded_order.append(remote_dest)

            pit_cfg = PitConfig(
                archive_root=str(tmp_path / "pit_archive"),
                data_dir=str(tmp_path / "pit_agent_data"),
                enable_mdns=False,
                ffmpeg_enabled=False,
                rclone_enabled=True,
                rclone_base_backoff_seconds=0.05,
                scan_system_drives=False,
                extra_shuttle_watch_dirs=[str(shuttle_dir)],
            )
            pit_ctrl = PitAgentController(pit_cfg, upload_executor=mock_rclone_executor)
            await pit_ctrl.initialize()

            # 1) Sync via Shuttle SSD first
            shuttle_pulled = await pit_ctrl.shuttle_watcher.scan_once()
            assert shuttle_pulled >= 7
            assert pit_ctrl.status.shuttle_safe_to_remove is True

            # 2) Sync via Cart HTTP over ASGI client -> MUST pull 0 duplicates!
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            transport = httpx.ASGITransport(app=cart_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://cart-test") as client:
                cart_pulled = await pit_ctrl.sync_engine.sync_from_cart_http(
                    "http://cart-test", http_client=client
                )
            assert cart_pulled == 0

            # 3) Verify strict 3-tier priority ordering + retry recovery
            # Wait briefly for first failed item retry to requeue after 0.05s
            await pit_ctrl.cloud_uploader.drain_queue()
            import asyncio
            await asyncio.sleep(0.1)
            await pit_ctrl.cloud_uploader.drain_queue()

            assert len(uploaded_order) >= 7

            # Every initial-pass robot_log (.wpilog) must precede field_video, and field_video must precede limelight_video;
            # the failed first .wpilog must also recover via retry backoff.
            retried_dest = fail_first["dest"]
            assert retried_dest is not None and retried_dest in uploaded_order
            wpilog_indices = [
                i for i, p in enumerate(uploaded_order) if p.endswith(".wpilog") and p != retried_dest
            ]
            field_indices = [i for i, p in enumerate(uploaded_order) if "/video/" in p]
            ll_indices = [i for i, p in enumerate(uploaded_order) if "/limelight/" in p]
            assert wpilog_indices and field_indices and ll_indices
            assert max(wpilog_indices) < min(field_indices)
            assert max(field_indices) < min(ll_indices)
