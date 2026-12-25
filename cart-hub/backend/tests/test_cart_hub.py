"""Integration tests for Cart Hub backend workers and FastAPI API."""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from frc_match_core import BundleFileEntry, compute_file_sha256
from frc_match_core.config import LimelightConfig
from frc_match_core.models import utc_now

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
                auto_pull_non_fms_logs=False,
                scan_system_drives=False,
                enable_mdns=False,
                enable_adb_adapter=False,
                enable_ifuse_adapter=False,
            )

            ctrl = CartHubController(cfg)
            await ctrl.initialize()
            await ctrl.state.set_active_event("TXMAN", source="pit")

            # 1) Pull all unsynced FMS logs (TXMAN_Q42, TXHOU_E11, and BOTH TXHOU1_Q23 reboot logs), ignore 12KB boot stub
            pulled_logs = await ctrl.robot_worker.sync_once()
            assert pulled_logs == 4
            staged = ctrl.state.list_staged_runs()
            assert len(staged) == 3
            for card in staged:
                label = card.suggested_match_label or "Q42"
                await ctrl.state.assign_staged_files(
                    [f.relative_path for f in card.files],
                    target_mode="match",
                    match_label=label,
                    event_code="TXMAN",
                    switch_active_match=(label == "Q42"),
                )
            assert ctrl.state.session.display_name == "Q42"

            bundles = ctrl.store.list_bundles()
            q23 = next(b for b in bundles if b.display_name == "Q23")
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
        await ctrl.state.set_active_event("TXMAN", source="pit")

        assert await ctrl.media_worker.sync_once() == 1
        assert len(ctrl.state.list_staged_runs()) == 1

        # Now robot lands on cart with TXMAN_Q42
        (rio_logs / "FRC_20260329_143001_TXMAN_Q42.wpilog").write_bytes(b"WPILOG" + os.urandom(90_000))
        assert await ctrl.robot_worker.sync_once() == 1
        staged = ctrl.state.list_staged_runs()
        assert len(staged) >= 1
        all_paths = [f.relative_path for card in staged for f in card.files]
        await ctrl.state.assign_staged_files(
            all_paths,
            target_mode="match",
            match_label="Q42",
            event_code="TXMAN",
            switch_active_match=True,
        )
        assert ctrl.state.session.mode == "active"
        assert ctrl.state.session.bundle_id == "2026_TXMAN_Q42"
        assert ctrl.state.list_staged_runs() == []

        found = ctrl.store.get_bundle("2026_TXMAN_Q42")
        assert found is not None
        categories = {f.category for f in found[1].files}
        assert categories == {"robot_log", "field_video"}


ROBOT_GONE_DETAIL = "No roboRIO found. Connect the robot over Ethernet and retry."


async def _fake_mp4_transcoder(src_avi: Path, part_mp4: Path) -> bool:
    part_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + src_avi.read_bytes()[:64])
    return True


@pytest.mark.asyncio
async def test_cart_robot_logs_endpoint_reports_clean_missing_roborio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        roborio_host="127.0.0.1",
        roborio_port=1,
        limelights=[],
        shuttle_mount_paths=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    async def _boom() -> list[object]:
        raise RuntimeError("sftp handshake timed out")

    monkeypatch.setattr(ctrl.robot_worker, "list_remote_logs", _boom)

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        res = await api.get("/api/robot/logs")
        assert res.status_code == 503
        assert res.json()["detail"] == ROBOT_GONE_DETAIL
        assert "RuntimeError" not in res.text
        assert "sftp handshake" not in res.text


@pytest.mark.asyncio
async def test_cart_non_fms_log_bundle_uses_short_display_name(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    seed_sample_logs(rio_logs)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()

        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
            remote_list = (await api.get("/api/robot/logs")).json()
            nofms = next(r for r in remote_list if r["filename"] == "FRC_20260320_140215.wpilog")
            dl_res = await api.post(
                "/api/robot/download", json={"remote_paths": [nofms["remote_path"]]}
            )
            assert dl_res.status_code == 200
            assert dl_res.json()["downloaded"] == 1

        test_bundle = next(b for b in ctrl.store.list_bundles() if b.bundle_kind == "test")
        # Non-FMS logs read with date + time ("MM-DD HH:MM") so they are not confused with
        # match labels ("Q42") and stay unique across a multi-day event.
        assert "03-20 14:02" in test_bundle.display_name


async def _make_transcode_bundle(
    tmp_path: Path,
    *,
    ffmpeg_enabled: bool = True,
) -> tuple[CartConfig, CartHubController, str, str, str]:
    """Build a Q12 bundle holding one Limelight `.avi` plus one robot log."""
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        shuttle_mount_paths=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        ffmpeg_enabled=ffmpeg_enabled,
    )
    ctrl = CartHubController(cfg, transcode_executor=_fake_mp4_transcoder)
    await ctrl.initialize()

    bdir, manifest = await ctrl.state.set_manual_match(
        event_code="TXHOU", match_type="Q", match_number=12
    )
    bdir, manifest = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=manifest.season_year,
        match_type="Q",
        match_number=12,
        display_name="Q12",
    )
    avi_rel = "limelight/limelight-front/q12.avi"
    avi_path = bdir / avi_rel
    avi_path.parent.mkdir(parents=True, exist_ok=True)
    avi_path.write_bytes(b"RIFF....AVI_PAYLOAD")
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path=avi_rel,
            category="limelight_video",
            source_device="limelight:limelight-front",
            original_filename="q12.avi",
            size_bytes=avi_path.stat().st_size,
            sha256=compute_file_sha256(avi_path),
            ingested_at=utc_now(),
        ),
    )
    log_rel = "robot/FRC_20260329_143001_TXHOU_Q12.wpilog"
    log_path = bdir / log_rel
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(b"WPILOG\x00\x01")
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path=log_rel,
            category="robot_log",
            source_device="roborio",
            original_filename="FRC_20260329_143001_TXHOU_Q12.wpilog",
            size_bytes=log_path.stat().st_size,
            sha256=compute_file_sha256(log_path),
            ingested_at=utc_now(),
        ),
    )
    return cfg, ctrl, manifest.bundle_id, avi_rel, log_rel


@pytest.mark.asyncio
async def test_cart_transcode_endpoint_converts_bundle_avi(tmp_path: Path) -> None:
    cfg, ctrl, bundle_id, avi_rel, log_rel = await _make_transcode_bundle(tmp_path)


    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    url = f"/api/bundles/{bundle_id}/transcode"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        queued_res = await api.post(url, json={"relative_path": avi_rel})
        assert queued_res.status_code == 202
        assert queued_res.json()["queued"] is True
        assert queued_res.json()["bundle_id"] == bundle_id
        assert "already_queued" not in queued_res.json()

        assert await ctrl.transcode_worker.drain_once() == 1

        again_res = await api.post(url, json={"relative_path": avi_rel})
        assert again_res.status_code == 202
        assert again_res.json()["already_converted"] is True
        assert again_res.json()["queued"] is False

        bad_res = await api.post(url, json={"relative_path": log_rel})
        assert bad_res.status_code == 400
        assert bad_res.json()["detail"] == "Only Limelight .avi or field video clips can be converted"

        missing_res = await api.post(url, json={"relative_path": "limelight/nope.avi"})
        assert missing_res.status_code == 404
        assert missing_res.json()["detail"] == "File not found"

        no_bundle_res = await api.post(
            "/api/bundles/no_such_bundle/transcode", json={"relative_path": avi_rel}
        )
        assert no_bundle_res.status_code == 404
        assert no_bundle_res.json()["detail"] == "Bundle not found"


@pytest.mark.asyncio
async def test_cart_transcode_endpoint_reports_already_queued_without_duplicate_job(
    tmp_path: Path,
) -> None:
    cfg, ctrl, bundle_id, avi_rel, _log_rel = await _make_transcode_bundle(tmp_path)

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    url = f"/api/bundles/{bundle_id}/transcode"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        first = await api.post(url, json={"relative_path": avi_rel})
        assert first.status_code == 202
        assert first.json()["queued"] is True
        assert "already_queued" not in first.json()

        # A second tap before the worker drains must explain itself instead of silently
        # answering `queued: false`, and must not queue a duplicate job.
        second = await api.post(url, json={"relative_path": avi_rel})
        assert second.status_code == 202
        assert second.json()["queued"] is False
        assert second.json()["already_queued"] is True
        assert second.json()["bundle_id"] == bundle_id
        assert second.json()["relative_path"] == avi_rel
        assert ctrl.transcode_worker.pending_bundle_ids() == [bundle_id]
        assert ctrl.state.ffmpeg_pending_count == 1

        assert await ctrl.transcode_worker.drain_once() == 1


@pytest.mark.asyncio
async def test_cart_transcode_endpoint_reports_missing_ffmpeg(tmp_path: Path) -> None:
    cfg, ctrl, bundle_id, avi_rel, _log_rel = await _make_transcode_bundle(
        tmp_path, ffmpeg_enabled=False
    )

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    url = f"/api/bundles/{bundle_id}/transcode"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        res = await api.post(url, json={"relative_path": avi_rel})
        assert res.status_code == 503
        assert res.json()["detail"] == "FFmpeg is not installed on the Cart."
        assert ctrl.transcode_worker.pending_bundle_ids() == []


@pytest.mark.asyncio
async def test_cart_transcode_endpoint_prefers_not_convertible_over_missing_ffmpeg(
    tmp_path: Path,
) -> None:
    """A non-convertible entry is a client error even when FFmpeg is disabled."""
    cfg, ctrl, bundle_id, _avi_rel, log_rel = await _make_transcode_bundle(
        tmp_path, ffmpeg_enabled=False
    )

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    url = f"/api/bundles/{bundle_id}/transcode"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        res = await api.post(url, json={"relative_path": log_rel})
        assert res.status_code == 400
        assert res.json()["detail"] == "Only Limelight .avi or field video clips can be converted"
        assert ctrl.transcode_worker.pending_bundle_ids() == []


@pytest.mark.asyncio
async def test_cart_transcode_endpoint_reports_bundle_missing_as_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bundle that vanishes between render and tap must read as a retryable conflict."""
    cfg, ctrl, bundle_id, avi_rel, _log_rel = await _make_transcode_bundle(tmp_path)

    # The provisional bundle merged away after the archive rendered: the route still resolves
    # the entry from its snapshot, but the worker can no longer find a bundle to write into.
    monkeypatch.setattr(ctrl.transcode_worker, "_resolve_bundle", lambda _bid, _entry: None)

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    url = f"/api/bundles/{bundle_id}/transcode"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        res = await api.post(url, json={"relative_path": avi_rel})
        assert res.status_code == 409
        assert res.json()["detail"] == "Could not queue the conversion. Retry from the archive."
        assert ctrl.transcode_worker.pending_bundle_ids() == []
        assert ctrl.state.ffmpeg_pending_count == 0


def test_media_target_filename_sanitizes_display_name(tmp_path: Path) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        shuttle_mount_paths=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    ctrl = CartHubController(cfg)

    name = ctrl.media_worker._build_target_filename("TXHOU", "03-29 14:02", "VID_140215.mp4")
    assert name.startswith("field_TXHOU_03-29-14-02_")
    assert name.endswith(".mp4")
    assert not set(name) & set(" :/\\")
    assert len(name) <= 120

    # A hostile label must not be able to escape the bundle's video/ directory.
    hostile = ctrl.media_worker._build_target_filename("../..", "Q1/../../x:y", "clip.MOV")
    assert not set(hostile) & set(" :/\\")
    assert hostile.endswith(".mov")
    assert len(hostile) <= 120
