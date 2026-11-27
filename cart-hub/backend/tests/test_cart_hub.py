"""Integration tests for Cart Hub backend workers and FastAPI API."""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from frc_match_core.config import LimelightConfig

from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_media_drop import create_mock_video, init_mock_shuttle
from tools.mock_roborio_sftp import MockRoboRioServer, seed_sample_logs


@pytest.mark.asyncio
async def test_cart_hub_robot_limelight_media_shuttle_and_range(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    seed_sample_logs(rio_logs)

    ll_front_dir = tmp_path / "ll_front"
    seed_sample_recordings(ll_front_dir, clip_name="recording_0042")

    media_dir = tmp_path / "media_sd"
    media_dir.mkdir()

    shuttle_dir = tmp_path / "shuttle_ssd"
    init_mock_shuttle(shuttle_dir, team_number=118)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        async with MockLimelightServer(
            recordings_dir=ll_front_dir, simulate_flush_seconds=0.25
        ) as ll_srv:
            cfg = CartConfig(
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
            )

            ctrl = CartHubController(cfg)
            await ctrl.initialize()

            # 1) Pull all unsynced FMS logs (TXMAN_Q42, TXHOU_E11, and BOTH TXHOU1_Q23 reboot logs), ignore 12KB boot stub
            pulled_logs = await ctrl.robot_worker.sync_once()
            assert pulled_logs == 4
            assert ctrl.state.session.display_name in ("Q42", "E11", "Q23")

            bundles = ctrl.store.list_bundles()
            q23 = next(b for b in bundles if b.bundle_id == "2026_TXHOU1_Q23")
            assert len(q23.files) == 2

            # Verify re-running robot sync pulls 0 duplicates
            assert await ctrl.robot_worker.sync_once() == 0

            # 2) Pull Limelight after flush stabilizes
            pulled_ll = await ctrl.limelight_worker.sync_once()
            assert pulled_ll == 1
            assert ctrl.state.limelight_states["limelight-front"].status == "complete"

            # 3) Pull Field Video from SD/USB media directory
            clip = create_mock_video(media_dir, filename="VID_20260329_093012.mp4", size_bytes=64_000)
            os.utime(clip, (time.time(), time.time()))
            pulled_media = await ctrl.media_worker.sync_once()
            assert pulled_media == 1

            status = await ctrl.state.build_live_status()
            assert status.robot_safe_to_power_off is True
            assert status.media_safe_to_unplug is True

            # 4) Mirror everything to FRC_SHUTTLE SSD
            mirrored = await ctrl.shuttle_worker.mirror_once()
            assert mirrored >= 6  # 4 logs + avi + manifest + field video
            assert ctrl.state.shuttle_state_obj == "synced"

            # Safe eject pauses mirroring and marks safe_to_pull
            eject_res = await ctrl.shuttle_worker.safe_eject()
            assert eject_res["status"] == "safe_to_pull"
            assert ctrl.state.shuttle_state_obj == "safe_to_pull"

            # 5) Test FastAPI endpoints + HTTP Range download
            app = create_app(cfg, start_workers=False, controller=ctrl)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
                res_bundles = await api.get("/api/bundles?role=ds")
                assert res_bundles.status_code == 200
                assert len(res_bundles.json()) == 3

                res_range = await api.get(
                    "/api/bundles/2026_TXMAN_Q42/files/robot/FRC_20260329_143001_TXMAN_Q42.wpilog",
                    headers={"Range": "bytes=0-1023"},
                )
                assert res_range.status_code == 206
                assert len(res_range.content) == 1024
                assert res_range.headers["content-range"].startswith("bytes 0-1023/")

                # Manual non-FMS log download via API
                remote_list = (await api.get("/api/robot/logs")).json()
                nofms = next(r for r in remote_list if r["filename"] == "FRC_20260320_140215.wpilog")
                assert nofms["on_cart"] is False
                dl_res = await api.post("/api/robot/download", json={"remote_paths": [nofms["remote_path"]]})
                assert dl_res.status_code == 200
                assert dl_res.json()["downloaded"] == 1


@pytest.mark.asyncio
async def test_provisional_video_first_merges_into_fms_match(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    # Start with NO logs, only field video first
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    clip = create_mock_video(media_dir, filename="VID_FIRST.mp4", size_bytes=32_000)
    os.utime(clip, (time.time(), time.time()))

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

        assert await ctrl.media_worker.sync_once() == 1
        assert ctrl.state.session.mode == "provisional"
        prov_id = ctrl.state.session.bundle_id
        assert prov_id and prov_id.startswith("UNMATCHED_")

        # Now robot lands on cart with TXMAN_Q42
        (rio_logs / "FRC_20260329_143001_TXMAN_Q42.wpilog").write_bytes(b"WPILOG" + os.urandom(90_000))
        assert await ctrl.robot_worker.sync_once() == 1
        assert ctrl.state.session.mode == "active"
        assert ctrl.state.session.bundle_id == "2026_TXMAN_Q42"

        # Provisional bundle should have automatically merged into 2026_TXMAN_Q42!
        assert ctrl.store.get_bundle(prov_id) is None
        found = ctrl.store.get_bundle("2026_TXMAN_Q42")
        assert found is not None
        categories = {f.category for f in found[1].files}
        assert categories == {"robot_log", "field_video"}
