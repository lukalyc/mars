"""End-to-end integration tests wiring field-recorder -> shared -> cart-hub -> debrief-agent."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import uvicorn
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from cart_hub.workers.media_worker import MassStorageAdapter, MediaIngestWorker
from debrief_agent.app import (
    DebriefAgentController,
    classify_video_sources,
)
from debrief_agent.app import create_app as create_debrief_app
from debrief_agent.config import DebriefConfig
from frc_match_core import (
    BundleFileEntry,
    MatchManifest,
    extract_capture_timestamp,
    parse_video_match_label,
)


def _cart_app(tmp_path: Path, *, media_watch_dirs: list[str] | None = None):
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=bool(media_watch_dirs),
        media_watch_dirs=media_watch_dirs or [],
    )
    return create_cart_app(cfg, start_workers=False)


def _client(app, peer: str = "127.0.0.1", base_url: str = "http://10.1.18.250:8080") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(peer, 50000)), base_url=base_url)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_sidecar_clip(
    directory: Path,
    name: str,
    payload: bytes,
    *,
    event_code: str = "TXHOU",
    event_display_name: str = "Houston District",
    season_year: int = 2026,
    match_label: str = "Q17",
    match_type: str = "Q",
    match_number: int = 17,
    camera_view: str = "Field-side",
    title_card_seconds: float = 1.0,
    duration_seconds: float = 142.5,
    with_bom: bool = False,
) -> tuple[Path, str]:
    directory.mkdir(parents=True, exist_ok=True)
    clip_path = directory / name
    clip_path.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    sidecar = {
        "schema_version": 1,
        "event_code": event_code,
        "event_display_name": event_display_name,
        "season_year": season_year,
        "match_label": match_label,
        "match_type": match_type,
        "match_number": match_number,
        "camera_view": camera_view,
        "view_slug": camera_view.lower().replace(" ", "-"),
        "recorded_at_utc": "2026-04-04T15:00:00.000Z",
        "duration_seconds": duration_seconds,
        "title_card_seconds": title_card_seconds,
        "has_audio": True,
        "sha256": sha,
        "size_bytes": len(payload),
        "source_app": "mars-field-recorder",
        "source_version": "1.3.2",
        "location": "Match Footage",
    }
    raw = json.dumps(sidecar, indent=2)
    enc = "utf-8-sig" if with_bom else "utf-8"
    clip_path.with_suffix(".match.json").write_text(raw, encoding=enc)
    return clip_path, sha


def test_parse_video_match_label_canonical_sidecar_and_legacy_timestamp(tmp_path: Path) -> None:
    clip, _ = _write_sidecar_clip(
        tmp_path,
        "20260404_150000_TXHOU_Q17_field-side_a1b2c3d4.mp4",
        b"video-bytes",
        with_bom=True,
    )
    hint = parse_video_match_label(clip.name, sidecar_path=clip.with_suffix(".match.json"))
    assert hint is not None
    assert hint.event_code == "TXHOU"
    assert hint.season_year == 2026
    assert hint.match_type == "Q"
    assert hint.match_number == 17
    assert hint.camera_view == "Field-side"
    assert hint.title_card_seconds == 1.0
    assert hint.duration_seconds == 142.5
    assert hint.recorded_at_utc == datetime(2026, 4, 4, 15, 0, 0, tzinfo=timezone.utc)

    # Without sidecar, canonical filename still parses event, match, and view
    hint_fn = parse_video_match_label("20260404_150000_TXHOU_Q17_full-field_a1b2c3d4.mp4")
    assert hint_fn is not None
    assert hint_fn.event_code == "TXHOU"
    assert hint_fn.match_type == "Q"
    assert hint_fn.match_number == 17
    assert hint_fn.camera_view == "Full field"

    # Legacy ISO-dash video filename timestamp extraction
    dt, source = extract_capture_timestamp("field_2026-04-04_15-30-45.mp4")
    assert source == "video_filename"
    assert dt == datetime(2026, 4, 4, 15, 30, 45, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_mass_storage_adapter_discovers_match_footage_and_propagates_sidecar(tmp_path: Path) -> None:
    usb_root = tmp_path / "usb_drive"
    _write_sidecar_clip(
        usb_root / "Match Footage" / "2026_TXHOU",
        "20260404_150000_TXHOU_Q17_field-side_deadbeef.mp4",
        b"usb-field-clip",
        camera_view="Field-side",
        title_card_seconds=1.0,
        duration_seconds=135.2,
    )

    app = _cart_app(tmp_path, media_watch_dirs=[str(usb_root)])
    ctrl = app.state.controller
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXHOU", season_year=2026)
    await ctrl.state.set_manual_match(event_code="TXHOU", match_type="Q", match_number=17, season_year=2026)

    adapter = MassStorageAdapter()
    devices = await adapter.detect_devices(ctrl.config)
    assert len(devices) == 1
    assert devices[0].root_path == usb_root

    worker = MediaIngestWorker(ctrl.state, adapters=[adapter])
    await worker.sync_once()

    found = ctrl.state.store.get_bundle("2026_TXHOU_Q17")
    assert found is not None
    _, manifest = found
    field_entries = [f for f in manifest.files if f.category == "field_video"]
    assert len(field_entries) == 1
    entry = field_entries[0]
    assert entry.camera_view == "Field-side"
    assert entry.title_card_seconds == 1.0
    assert entry.duration_seconds == 135.2


@pytest.mark.asyncio
async def test_media_push_security_dedup_validation_and_friendly_event_fallback(tmp_path: Path) -> None:
    app = _cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXHOU", season_year=2026)
    await ctrl.state.set_manual_match(event_code="TXHOU", match_type="Q", match_number=17, season_year=2026)

    payload = b"field-recorder-sample-mp4-data"
    sha = hashlib.sha256(payload).hexdigest()
    meta = {
        "event_code": "TXHOU",
        "season_year": 2026,
        "match_type": "Q",
        "match_number": 17,
        "camera_view": "Field-side",
        "title_card_seconds": 1.0,
        "duration_seconds": 142.5,
        "recorded_at_utc": "2026-04-04T15:00:00.000Z",
    }

    async with _client(app, peer="10.1.18.248") as recorder_client:
        health = await recorder_client.get("/api/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["active_event_code"] == "TXHOU"
        assert hdata["active_event_year"] == 2026
        assert hdata["active_match_label"] == "Q17"
        assert hdata["media_push_supported"] is True

        # Legacy touchscreen /api/media/upload stays strictly blocked from LAN
        legacy_up = await recorder_client.post(
            "/api/media/upload",
            files={"file": ("clip.mp4", payload, "video/mp4")},
        )
        assert legacy_up.status_code == 403

        # Cross-origin browser request blocked
        evil = await recorder_client.post(
            "/api/media/push",
            headers={"Origin": "http://evil.example"},
            data={"device_id": "rec-1", "expected_sha256": sha, "metadata": json.dumps(meta)},
            files={"file": ("clip.mp4", payload, "video/mp4")},
        )
        assert evil.status_code == 403

        # Disallowed file extension rejected
        bad_ext = await recorder_client.post(
            "/api/media/push",
            data={"device_id": "rec-1", "expected_sha256": sha, "metadata": json.dumps(meta)},
            files={"file": ("evil.exe", payload, "application/octet-stream")},
        )
        assert bad_ext.status_code == 400

        # Mismatched expected_sha256 rejected with zero files committed
        bad_sha = await recorder_client.post(
            "/api/media/push",
            data={"device_id": "rec-1", "expected_sha256": "0" * 64, "metadata": json.dumps(meta)},
            files={"file": ("20260404_150000_TXHOU_Q17_field-side_00001111.mp4", payload, "video/mp4")},
        )
        assert bad_sha.status_code == 400
        assert ctrl.state.store.get_bundle("2026_TXHOU_Q17") is None

        # Valid LAN push succeeds with SHA-256 ACK and metadata
        ok = await recorder_client.post(
            "/api/media/push",
            data={"device_id": "rec-1", "expected_sha256": sha, "metadata": json.dumps(meta)},
            files={"file": ("20260404_150000_TXHOU_Q17_field-side_a1b2c3d4.mp4", payload, "video/mp4")},
        )
        assert ok.status_code == 200, ok.text
        res = ok.json()
        assert res["status"] == "ingested"
        assert res["deduplicated"] is False
        assert res["sha256"] == sha
        assert res["camera_view"] == "Field-side"
        assert res["title_card_seconds"] == 1.0
        assert res["duration_seconds"] == 142.5
        assert res["bundle_id"] == "2026_TXHOU_Q17"

        # Repeating same payload deduplicates cleanly
        dup = await recorder_client.post(
            "/api/media/push",
            data={"device_id": "rec-1", "expected_sha256": sha, "metadata": json.dumps(meta)},
            files={"file": ("20260404_150000_TXHOU_Q17_field-side_a1b2c3d4.mp4", payload, "video/mp4")},
        )
        assert dup.status_code == 200
        dup_json = dup.json()
        assert dup_json["status"] == "duplicate"
        assert dup_json["deduplicated"] is True
        assert dup_json["sha256"] == sha

        # Friendly display name with null event_code routes to Active Event (no rogue event folder)
        payload2 = b"friendly-event-name-clip-bytes"
        sha2 = hashlib.sha256(payload2).hexdigest()
        friendly_meta = {
            "event_code": None,
            "event_display_name": "Houston District",
            "season_year": 2026,
            "match_type": "Q",
            "match_number": 18,
            "camera_view": "Full field",
            "title_card_seconds": 0.0,
            "duration_seconds": 140.0,
        }
        friendly_resp = await recorder_client.post(
            "/api/media/push",
            data={"device_id": "rec-1", "expected_sha256": sha2, "metadata": json.dumps(friendly_meta)},
            files={"file": ("20260404_151000_Houston_District_Q18_full-field_bbbb2222.mp4", payload2, "video/mp4")},
        )
        assert friendly_resp.status_code == 200, friendly_resp.text
        assert friendly_resp.json()["bundle_id"] == "2026_TXHOU_Q18"
        event_dirs = sorted(p.name for p in ctrl.state.store.root.iterdir() if p.is_dir())
        assert event_dirs == ["2026_TXHOU"]


def test_classify_video_sources_single_vs_dual_views() -> None:
    now = datetime(2026, 4, 4, 15, 0, tzinfo=timezone.utc)
    single_manifest = MatchManifest(
        bundle_id="2026_TXHOU_Q1",
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
        created_at=now,
        updated_at=now,
        files=[
            BundleFileEntry(
                relative_path="video/q1_field.mp4",
                category="field_video",
                source_device="field-recorder-1",
                original_filename="q1_field.mp4",
                size_bytes=123,
                sha256="a" * 64,
                camera_view="Field-side",
                title_card_seconds=1.0,
                duration_seconds=130.0,
            )
        ],
    )
    single_out = classify_video_sources(single_manifest)
    assert len(single_out) == 1
    assert single_out[0]["source_label"] == "Field Video"
    assert single_out[0]["camera_view"] == "Field-side"
    assert single_out[0]["title_card_seconds"] == 1.0


@pytest.mark.asyncio
async def test_node_field_recorder_to_cart_hub_to_debrief_end_to_end(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node not installed")

    cart_port = _free_port()
    cart_cfg = CartConfig(
        bind_host="127.0.0.1",
        bind_port=cart_port,
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
    )
    cart_app = create_cart_app(cart_cfg, start_workers=False)
    await cart_app.state.controller.initialize()
    await cart_app.state.controller.state.set_active_event("TXHOU", season_year=2026)
    await cart_app.state.controller.state.set_manual_match(
        event_code="TXHOU", match_type="Q", match_number=17, season_year=2026
    )

    uv_config = uvicorn.Config(cart_app, host="127.0.0.1", port=cart_port, log_level="error")
    uv_server = uvicorn.Server(uv_config)
    cart_thread = threading.Thread(target=uv_server.run, daemon=True)
    cart_thread.start()

    rec_data = tmp_path / "recorder_data"
    clip_dir = rec_data / "Match Footage" / "2026_TXHOU"
    _write_sidecar_clip(
        clip_dir,
        "20260404_150000_TXHOU_Q17_field-side_1111aaaa.mp4",
        b"e2e-field-side-video-bytes",
        camera_view="Field-side",
        title_card_seconds=1.0,
        duration_seconds=142.0,
    )
    _write_sidecar_clip(
        clip_dir,
        "20260404_150001_TXHOU_Q17_full-field_2222bbbb.mp4",
        b"e2e-full-field-video-bytes",
        camera_view="Full field",
        title_card_seconds=0.0,
        duration_seconds=141.0,
    )

    repo_root = Path(__file__).resolve().parents[1]
    rec_script = repo_root / "field-recorder" / "recorder.mjs"
    env = {
        **os.environ,
        "RECORDER_DATA": str(rec_data),
        "RECORDER_PORT": "0",
        "RECORDER_CART_URL": f"http://127.0.0.1:{cart_port}",
        "RECORDER_DEVICE_ID": "e2e-field-rig",
    }
    proc = subprocess.Popen(
        ["node", str(rec_script)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        # Wait for Cart Hub
        deadline = time.monotonic() + 10.0
        while not uv_server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert uv_server.started, "Cart Hub test server failed to start"

        # Read field-recorder URL
        rec_url = None
        assert proc.stdout is not None
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            if "http://127.0.0.1:" in line:
                rec_url = line.strip().split()[-1]
                break
        assert rec_url is not None, f"field-recorder failed to start: {proc.stderr.read() if proc.stderr else ''}"

        # Trigger explicit sync (safe even if startup auto-sync is in flight)
        async with httpx.AsyncClient(timeout=15.0) as http_client:
            sync_resp = await http_client.post(f"{rec_url}/api/cart/sync", headers={"Origin": rec_url})
            assert sync_resp.status_code == 200
            sync_state = sync_resp.json()
            assert sync_state["connected"] is True
            assert sync_state["lastError"] is None, sync_state
            assert sync_state["pendingCount"] == 0
            assert sync_state["syncedCount"] == 2

        sync_file = json.loads((rec_data / ".cart-sync-state.json").read_text(encoding="utf-8"))
        assert len(sync_file["synced"]) == 2

        # Sync real Cart Hub bundle into DebriefAgent and verify Player API output
        debrief_cfg = DebriefConfig(
            cart_url=f"http://127.0.0.1:{cart_port}",
            archive_root=str(tmp_path / "debrief_archive"),
            data_dir=str(tmp_path / "debrief_state"),
        )
        debrief_ctrl = DebriefAgentController(debrief_cfg)
        debrief_app = create_debrief_app(debrief_cfg, start_workers=False, controller=debrief_ctrl)
        pulled = await debrief_ctrl.sync_engine.sync_once()
        assert pulled >= 2

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=debrief_app, client=("127.0.0.1", 51111)),
            base_url="http://127.0.0.1:8095",
        ) as debrief_client:
            resp = await debrief_client.get("/api/events/2026_TXHOU/matches")
            assert resp.status_code == 200
            matches = resp.json()["matches"]
            assert len(matches) == 1
            videos = matches[0]["videos"]
            by_label = {v["source_label"]: v for v in videos}
            assert set(by_label.keys()) == {"Field-side Video", "Full Field Video"}
            assert by_label["Field-side Video"]["camera_view"] == "Field-side"
            assert by_label["Field-side Video"]["title_card_seconds"] == 1.0
            assert by_label["Field-side Video"]["duration_seconds"] == 142.0
            assert by_label["Full Field Video"]["camera_view"] == "Full field"
            assert by_label["Full Field Video"]["title_card_seconds"] == 0.0
            assert by_label["Full Field Video"]["duration_seconds"] == 141.0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        uv_server.should_exit = True
        cart_thread.join(timeout=5)
