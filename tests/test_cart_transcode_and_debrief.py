"""Tests for Cart-side Limelight .avi -> .mp4 transcoding and Driver Debrief Tablet delivery."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from cart_hub.state import DEBRIEF_ONLINE_TTL_SECONDS
from frc_match_core import BundleFileEntry, LimelightConfig, compute_file_sha256
from frc_match_core.models import utc_now
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig

from tools.debrief_sync_client import DebriefSyncClient
from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings


async def _fake_mp4_transcoder(src_avi: Path, part_mp4: Path) -> bool:
    """Fast deterministic fake FFmpeg producing an identifiable MP4 payload."""
    raw = src_avi.read_bytes()
    part_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + raw[:256] + b"H264_YUV420P")
    return True


@pytest.mark.asyncio
async def test_cart_converts_limelight_avi_and_debrief_tablet_receives_mp4(tmp_path: Path) -> None:
    """Cart converts pulled Limelight .avi -> .mp4; debrief tablet waits for MP4, skips .avi, then acks."""
    rec_dir = tmp_path / "ll_recordings"
    seed_sample_recordings(rec_dir, clip_name="rewind_q42")
    clip_name = "rewind_q42.avi"
    ll_server = MockLimelightServer(rec_dir, port=0)
    await ll_server.start()
    try:

        cart_cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            enable_mdns=False,
            limelights=[LimelightConfig(name="limelight-front", host="127.0.0.1", port=ll_server.port)],
            limelight_flush_poll_interval=0.02,
            limelight_flush_max_wait=2.0,
            ffmpeg_enabled=True,
        )
        ctrl = CartHubController(cart_cfg, transcode_executor=_fake_mp4_transcoder)
        app = create_app(cart_cfg, start_workers=False, controller=ctrl)
        await ctrl.initialize()

        # Assign active match Q42
        _, manifest = await ctrl.state.set_manual_match(
            event_code="TXHOU", match_type="Q", match_number=42
        )

        # Pull Limelight clip from mock camera -> immediately queues for transcode
        pulled = await ctrl.limelight_worker.sync_once()
        assert pulled == 1
        assert ctrl.state.limelight_states["limelight-front"].status == "complete"
        assert manifest.bundle_id in ctrl.transcode_worker.pending_bundle_ids()

        # Debrief tablet polls BEFORE transcode finishes: must NOT prematurely ack or pull raw .avi
        debrief_root = tmp_path / "debrief_tablet"
        debrief_client = DebriefSyncClient(
            device_id="debrief-1",
            label="Debrief 1",
            cart_url="http://cart.local",
            archive_root=debrief_root,
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
            resp = await client.get("/api/bundles", params={"role": "debrief"})
            assert resp.status_code == 200
            assert manifest.bundle_id in resp.headers.get("x-cart-transcode-pending-bundles", "")

            await debrief_client.sync_once(http_client=client)
            status_before = (await client.get("/api/status")).json()
            assert status_before["debrief_any_ready"] is False
            assert status_before["debrief_devices"][0]["status"] == "syncing"
            # Raw .avi should NOT have been downloaded while Cart is converting it
            avi_on_tablet = list(debrief_root.rglob("*.avi"))
            assert avi_on_tablet == []

            # Now run Cart transcode worker to produce the playable .mp4
            converted = await ctrl.transcode_worker.drain_once()
            assert converted == 1
            assert ctrl.transcode_worker.pending_bundle_ids() == []

            # Verify Cart bundle now contains both original .avi and converted .mp4
            updated_bundle = ctrl.store.get_bundle(manifest.bundle_id)
            assert updated_bundle is not None
            rel_paths = {f.relative_path for f in updated_bundle[1].files}
            assert f"limelight/limelight-front/{clip_name}" in rel_paths
            assert "limelight/limelight-front/rewind_q42.mp4" in rel_paths

            # Debrief tablet polls again -> pulls .mp4, skips duplicate .avi, and flashes READY!
            pulled_tablet = await debrief_client.sync_once(http_client=client)
            assert pulled_tablet >= 1

            status_after = (await client.get("/api/status")).json()
            assert status_after["debrief_any_ready"] is True
            assert status_after["debrief_ready_labels"] == ["Debrief 1"]

            mp4_on_tablet = list(debrief_root.rglob("rewind_q42.mp4"))
            assert len(mp4_on_tablet) == 1
            assert mp4_on_tablet[0].read_bytes().startswith(b"\x00\x00\x00\x18ftypmp42")
            assert list(debrief_root.rglob("rewind_q42.avi")) == []

            # Pit PC syncs from Cart with default PitConfig (ffmpeg_enabled=False) and gets the MP4
            pit_cfg = PitConfig(
                archive_root=str(tmp_path / "pit_archive"),
                data_dir=str(tmp_path / "pit_data"),
                rclone_enabled=False,
                update_check_enabled=False,
            )
            assert pit_cfg.ffmpeg_enabled is False
            pit_ctrl = PitAgentController(pit_cfg)
            await pit_ctrl.initialize()
            pit_pulled = await pit_ctrl.sync_engine.sync_from_cart_http(
                "http://cart.local", http_client=client
            )
            assert pit_pulled >= 2
            pit_mp4s = list((tmp_path / "pit_archive").rglob("rewind_q42.mp4"))
            assert len(pit_mp4s) == 1
    finally:
        await ll_server.stop()


@pytest.mark.asyncio
async def test_cart_transcode_survives_provisional_bundle_merge(tmp_path: Path) -> None:
    """If a provisional bundle is promoted to a real match while queued, MP4 lands in the renamed match."""
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        ffmpeg_enabled=True,
    )
    ctrl = CartHubController(cart_cfg, transcode_executor=_fake_mp4_transcoder)
    await ctrl.initialize()

    # Ingest a Limelight clip into a provisional bundle before the match label is known
    bdir, prov_manifest = await ctrl.state.get_or_create_active_bundle()
    rel = "limelight/limelight-front/clip_01.avi"
    avi_path = bdir / rel
    avi_path.parent.mkdir(parents=True, exist_ok=True)
    avi_path.write_bytes(b"RIFF....AVI_PAYLOAD_FOR_MERGE_TEST")
    entry = BundleFileEntry(
        relative_path=rel,
        category="limelight_video",
        source_device="limelight:limelight-front",
        original_filename="clip_01.avi",
        size_bytes=avi_path.stat().st_size,
        sha256=compute_file_sha256(avi_path),
        ingested_at=utc_now(),
    )
    ctrl.store.record_file(bdir, entry)
    queued = await ctrl.transcode_worker.enqueue_bundle_entry(prov_manifest.bundle_id, entry)
    assert queued is True

    # Promote provisional bundle to Q19 BEFORE transcode runs
    final_dir, final_manifest = await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=19
    )
    assert final_manifest.display_name == "Q19"

    converted = await ctrl.transcode_worker.drain_once()
    assert converted == 1
    assert (final_dir / "limelight/limelight-front/clip_01.mp4").is_file()
    reloaded = ctrl.store.get_bundle(final_manifest.bundle_id)
    assert reloaded is not None
    assert any(f.relative_path == "limelight/limelight-front/clip_01.mp4" for f in reloaded[1].files)


@pytest.mark.asyncio
async def test_debrief_fallback_pulls_avi_when_cart_ffmpeg_disabled(tmp_path: Path) -> None:
    """When Cart FFmpeg is disabled, debrief tablets do not stall and fall back to pulling .avi."""
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
    )
    ctrl = CartHubController(cart_cfg)
    app = create_app(cart_cfg, start_workers=False, controller=ctrl)
    await ctrl.initialize()

    bdir, manifest = await ctrl.state.set_manual_match(
        event_code="TXHOU", match_type="Q", match_number=7
    )
    bdir, manifest = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=manifest.season_year,
        match_type="Q",
        match_number=7,
        display_name="Q7",
    )
    rel = "limelight/limelight-front/raw_clip.avi"
    avi_path = bdir / rel
    avi_path.parent.mkdir(parents=True, exist_ok=True)
    avi_path.write_bytes(b"RIFF_FALLBACK_AVI")
    entry = BundleFileEntry(
        relative_path=rel,
        category="limelight_video",
        source_device="limelight:limelight-front",
        original_filename="raw_clip.avi",
        size_bytes=avi_path.stat().st_size,
        sha256=compute_file_sha256(avi_path),
        ingested_at=utc_now(),
    )
    ctrl.store.record_file(bdir, entry)

    debrief_root = tmp_path / "debrief_fallback"
    debrief_client = DebriefSyncClient(
        device_id="debrief-2",
        label="Debrief 2",
        cart_url="http://cart.local",
        archive_root=debrief_root,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        pulled = await debrief_client.sync_once(http_client=client)
        assert pulled == 1
        assert len(list(debrief_root.rglob("raw_clip.avi"))) == 1
        status = (await client.get("/api/status")).json()
        assert status["debrief_any_ready"] is True

    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_cart_debrief_ttl_expiry_and_force_notify_on_reconnect(tmp_path: Path) -> None:
    """Cart marks debrief tablets unplugged after DEBRIEF_ONLINE_TTL_SECONDS and force-notifies on reconnect."""
    cart_cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cart_cfg)
    app = create_app(cart_cfg, start_workers=False, controller=ctrl)
    await ctrl.initialize()

    broadcasts: list[dict] = []

    async def _capture(payload: dict) -> None:
        broadcasts.append(payload)

    ctrl.state.set_broadcast_callback(_capture)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        # First heartbeat connects tablet and immediately broadcasts.
        resp = await client.post(
            "/api/debrief/heartbeat",
            json={
                "device_id": "debrief-1",
                "label": "Debrief 1",
                "status": "ready",
                "detail": "Q1 ready",
            },
        )
        assert resp.status_code == 200
        assert len(broadcasts) >= 1
        assert broadcasts[-1]["debrief_devices"][0]["connected"] is True

        # Advance last_seen past DEBRIEF_ONLINE_TTL_SECONDS -> expiry loop broadcasts unplugged.
        ctrl.state.debrief_last_seen_mono["debrief-1"] = time.monotonic() - (
            DEBRIEF_ONLINE_TTL_SECONDS + 1.0
        )
        await ctrl.state.notify(force=True)
        assert broadcasts[-1]["debrief_devices"][0]["connected"] is False
        assert broadcasts[-1]["debrief_devices"][0]["status"] == "unplugged"
        status = (await client.get("/api/status")).json()
        assert status["debrief_devices"][0]["connected"] is False
        assert status["debrief_devices"][0]["status"] == "unplugged"
        assert status["debrief_any_ready"] is False

        # Reconnect via /api/bundles?role=debrief&device_id=debrief-1 force-notifies online immediately.
        prev_count = len(broadcasts)
        b_resp = await client.get(
            "/api/bundles", params={"role": "debrief", "device_id": "debrief-1"}
        )
        assert b_resp.status_code == 200
        assert len(broadcasts) > prev_count
        assert broadcasts[-1]["debrief_devices"][0]["connected"] is True
