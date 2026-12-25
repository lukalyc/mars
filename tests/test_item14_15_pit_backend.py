"""Regression tests for M4 Commit 3: Pit Agent worker hardening, status caching, and config sync."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.testclient import TestClient
from frc_match_core import (
    BundleEditOp,
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    compute_file_sha256,
)
from frc_match_core.models import utc_now
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig, load_pit_config, save_pit_config
from pit_agent.postprocess import PostProcessWorker
from pit_agent.sync_engine import PitLiveStatus


def _seed_bundle(
    store: BundleStore,
    *,
    event_code: str = "Manor",
    season_year: int = 2026,
    match_type: str | None = "Q",
    match_number: int | None = 5,
    display_name: str = "Q5",
    event_dir: str = "2026_Manor",
    match_dir: str = "Q5",
    bundle_kind: str = "match",
    drive_approval: str = "auto",
    files: list[tuple[str, str, bytes, str]] | None = None,
) -> tuple[Path, MatchManifest]:
    bdir, _ = store.ensure_bundle(
        event_code=event_code,
        season_year=season_year,
        match_type=match_type,
        match_number=match_number,
        display_name=display_name,
        event_dir=event_dir,
        match_dir=match_dir,
        bundle_kind=bundle_kind,  # type: ignore[arg-type]
        drive_approval=drive_approval,  # type: ignore[arg-type]
    )
    if files:
        for rel, category, payload, confidence in files:
            fpath = bdir / rel
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_bytes(payload)
            entry = BundleFileEntry(
                relative_path=rel,
                category=category,  # type: ignore[arg-type]
                original_filename=Path(rel).name,
                size_bytes=len(payload),
                sha256=compute_file_sha256(fpath),
                source_device="roborio",
                sort_confidence=confidence,  # type: ignore[arg-type]
            )
            store.record_file(bdir, entry)
        manifest = store.load_manifest(bdir)
        assert manifest is not None
        manifest.bundle_kind = bundle_kind  # type: ignore[assignment]
        manifest.drive_approval = drive_approval  # type: ignore[assignment]
        store.save_manifest(bdir, manifest)
    manifest = store.load_manifest(bdir)
    assert manifest is not None
    return bdir, manifest


@pytest.mark.asyncio
async def test_sync_preserves_local_only_across_record_file_in_http_and_shuttle(
    tmp_path: Path,
) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    try:
        # 1) Pit has match Q5 explicitly marked local_only
        pit_bdir, _ = _seed_bundle(
            pit_ctrl.store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/a.wpilog", "robot_log", b"log-a", "verified")],
        )
        # Also test a bundle where test -> match upgrade should become auto
        _seed_bundle(
            pit_ctrl.store,
            event_code="Manor",
            match_type=None,
            match_number=None,
            display_name="Test 03-29 10:00",
            match_dir="Test_20260329_100000",
            bundle_kind="test",
            drive_approval="local_only",
            files=[("robot/test.wpilog", "robot_log", b"log-t", "verified")],
        )
        # And match -> test transition with approved metadata on Shuttle
        _seed_bundle(
            pit_ctrl.store,
            match_number=7,
            display_name="Q7",
            match_dir="Q7",
            bundle_kind="match",
            drive_approval="auto",
            files=[("robot/q7.wpilog", "robot_log", b"log-q7", "verified")],
        )

        # Remote Cart archive with Q5 marked "auto" (metadata-only first, then a new file arrives)
        cart_store = BundleStore(tmp_path / "cart_archive")
        cart_q5_dir, cart_q5 = _seed_bundle(
            cart_store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="auto",
            files=[("robot/a.wpilog", "robot_log", b"log-a", "verified")],
        )
        _, cart_upgraded = _seed_bundle(
            cart_store,
            event_code="Manor",
            match_type=None,
            match_number=None,
            display_name="Test 03-29 10:00",
            match_dir="Test_20260329_100000",
            bundle_kind="match",
            drive_approval="auto",
            files=[("robot/test.wpilog", "robot_log", b"log-t", "verified")],
        )

        from fastapi import FastAPI
        from fastapi.responses import FileResponse

        fake_cart = FastAPI()

        @fake_cart.get("/api/bundles")
        def _bundles() -> list[dict[str, Any]]:
            return [m.model_dump(mode="json") for m in cart_store.list_bundles()]

        @fake_cart.get("/api/edits")
        def _edits() -> list[dict[str, Any]]:
            return []

        @fake_cart.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
        def _file(bundle_id: str, rel_path: str) -> FileResponse:
            found = cart_store.get_bundle(bundle_id)
            assert found is not None
            return FileResponse(found[0] / rel_path)

        @fake_cart.post("/api/bundles/{bundle_id}/ack-pit-sync")
        def _ack(bundle_id: str) -> dict[str, str]:
            return {"status": "ok"}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake_cart), base_url="http://cart-test"
        ) as client:
            # Metadata-only HTTP sync keeps Q5 local_only, upgrades test->match to auto
            await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-test", http_client=client)
            q5_after_meta = pit_ctrl.store.load_manifest(pit_bdir)
            assert q5_after_meta is not None
            assert q5_after_meta.drive_approval == "local_only"

            upgraded_after = pit_ctrl.store.get_bundle(cart_upgraded.bundle_id)
            assert upgraded_after is not None
            assert upgraded_after[1].bundle_kind == "match"
            assert upgraded_after[1].drive_approval == "auto"

            # Add late file to Cart Q5 -> Pit calls record_file() which would clobber to "auto" without fix
            late_clip = cart_q5_dir / "limelight" / "late.mp4"
            late_clip.parent.mkdir(parents=True, exist_ok=True)
            late_clip.write_bytes(b"mp4-late")
            cart_store.record_file(
                cart_q5_dir,
                BundleFileEntry(
                    relative_path="limelight/late.mp4",
                    category="limelight_video",
                    original_filename="late.mp4",
                    size_bytes=late_clip.stat().st_size,
                    sha256=compute_file_sha256(late_clip),
                    source_device="limelight-front",
                ),
            )
            cart_q5_reloaded = cart_store.load_manifest(cart_q5_dir)
            assert cart_q5_reloaded is not None
            cart_q5_reloaded.drive_approval = "auto"
            cart_store.save_manifest(cart_q5_dir, cart_q5_reloaded)

            pulled = await pit_ctrl.sync_engine.sync_from_cart_http(
                "http://cart-test", http_client=client
            )
            assert pulled == 1
            q5_after_file = pit_ctrl.store.load_manifest(pit_bdir)
            assert q5_after_file is not None
            assert len(q5_after_file.files) == 2
            assert q5_after_file.drive_approval == "local_only"

        # 2) Mirror verification via Shuttle SSD sync
        shuttle_dir = tmp_path / "shuttle"
        shuttle_dir.mkdir()
        (shuttle_dir / ".frc-shuttle.json").write_text(
            json.dumps({"label": "FRC_SHUTTLE", "team_number": 118, "shuttle_id": "test-shuttle-1"}),
            encoding="utf-8",
        )
        shuttle_store = BundleStore(shuttle_dir)
        sh_q5_dir, _ = _seed_bundle(
            shuttle_store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/a.wpilog", "robot_log", b"log-a", "verified"),
                ("limelight/late.mp4", "limelight_video", b"mp4-late", "verified"),
                ("video/field.mp4", "field_video", b"field-clip", "verified"),
            ],
        )
        _seed_bundle(
            shuttle_store,
            match_number=7,
            display_name="Q7",
            match_dir="Q7",
            bundle_kind="test",
            drive_approval="approved",
            files=[("robot/q7.wpilog", "robot_log", b"log-q7", "verified")],
        )

        # Metadata-only Shuttle sync on Q7 (match->test, approved) AND new-file Shuttle sync on Q5 (local_only)
        sh_pulled = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
        assert sh_pulled == 1  # video/field.mp4
        q5_after_shuttle = pit_ctrl.store.load_manifest(pit_bdir)
        assert q5_after_shuttle is not None
        assert len(q5_after_shuttle.files) == 3
        assert q5_after_shuttle.drive_approval == "local_only"

        # Subsequent metadata-only Shuttle sync on Q5 still preserves local_only
        assert await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir) == 0
        q5_meta_shuttle = pit_ctrl.store.load_manifest(pit_bdir)
        assert q5_meta_shuttle is not None
        assert q5_meta_shuttle.drive_approval == "local_only"

        q7_after = pit_ctrl.store.get_bundle("2026_Manor_Q7")
        assert q7_after is not None
        assert q7_after[1].bundle_kind == "test"
        assert q7_after[1].drive_approval == "approved"
        assert sh_q5_dir.exists()
    finally:
        await pit_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_postprocess_worker_dedup_timeout_kill_and_deleted_bundle_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Default PitConfig keeps FFmpeg disabled
    assert PitConfig().ffmpeg_enabled is False

    store = BundleStore(tmp_path / "pit_archive")
    bdir, manifest = _seed_bundle(
        store,
        match_number=8,
        display_name="Q8",
        match_dir="Q8",
        files=[("limelight/clip.avi", "limelight_video", b"avi-bytes", "verified")],
    )
    entry = manifest.files[0]

    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        ffmpeg_enabled=True,
        ffmpeg_executable="ffmpeg",
    )
    status = PitLiveStatus()
    worker = PostProcessWorker(cfg, store, status)

    monkeypatch.setattr("pit_agent.postprocess.shutil.which", lambda _exe: sys.executable)
    from frc_match_core.video_transcode import VideoColorInfo

    async def _noop_probe(*_args: Any, **_kwargs: Any) -> VideoColorInfo:
        return VideoColorInfo()

    async def _sw_encoder(*_args: Any, **_kwargs: Any) -> str:
        return "libx264"

    monkeypatch.setattr("pit_agent.postprocess.probe_video_color", _noop_probe)
    monkeypatch.setattr("pit_agent.postprocess.resolve_video_encoder", _sw_encoder)

    # 1) Queue deduplication via _queued_keys and _in_flight_keys
    await worker.enqueue_bundle_entries(bdir, manifest, [entry])
    await worker.enqueue_bundle_entries(bdir, manifest, [entry])
    assert worker._queue.qsize() == 1

    worker._in_flight_keys.add((manifest.bundle_id, entry.relative_path))
    worker._queued_keys.clear()
    await worker.enqueue_bundle_entries(bdir, manifest, [entry])
    assert worker._queue.qsize() == 1  # Still only the first item; second skipped due to _in_flight_keys
    worker._in_flight_keys.clear()

    # 2) Hung FFmpeg subprocess is killed on timeout and cleans up .part / active_file
    worker._ffmpeg_timeout_seconds = 0.15
    real_create_subproc = asyncio.create_subprocess_exec
    spawned_procs: list[asyncio.subprocess.Process] = []

    async def slow_ffmpeg_proc(*_args: Any, **_kwargs: Any) -> asyncio.subprocess.Process:
        proc = await real_create_subproc(
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        spawned_procs.append(proc)
        return proc

    monkeypatch.setattr("pit_agent.postprocess.asyncio.create_subprocess_exec", slow_ffmpeg_proc)
    res_timeout = await worker.process_one(bdir, manifest.bundle_id, entry)
    assert res_timeout is None
    assert len(spawned_procs) == 1
    assert spawned_procs[0].returncode is not None
    assert status.ffmpeg_active_file is None
    assert (manifest.bundle_id, entry.relative_path) not in worker._in_flight_keys
    assert list((bdir / "limelight").glob("*.part")) == []

    # 3) Deleted bundle mid-transcode must NOT resurrect bundle directory
    worker._ffmpeg_timeout_seconds = 5.0

    async def fake_ok_ffmpeg_proc(*args: Any, **_kwargs: Any) -> asyncio.subprocess.Process:
        out_part = Path(args[-1])
        out_part.parent.mkdir(parents=True, exist_ok=True)
        out_part.write_bytes(b"fake-mp4-data")
        # Delete the bundle while FFmpeg was running
        store.delete_bundle(manifest.bundle_id)
        return await real_create_subproc(
            sys.executable,
            "-c",
            "import sys; sys.exit(0)",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    monkeypatch.setattr("pit_agent.postprocess.asyncio.create_subprocess_exec", fake_ok_ffmpeg_proc)
    # Re-seed briefly so pre-check passes, then fake_ok_ffmpeg_proc deletes it mid-flight
    bdir, manifest = _seed_bundle(
        store,
        match_number=8,
        display_name="Q8",
        match_dir="Q8",
        files=[("limelight/clip.avi", "limelight_video", b"avi-bytes", "verified")],
    )
    res_deleted = await worker.process_one(bdir, manifest.bundle_id, manifest.files[0])
    assert res_deleted is None
    assert store.get_bundle(manifest.bundle_id) is None
    assert not bdir.exists()


@pytest.mark.asyncio
async def test_cart_discovery_poll_once_fails_over_when_primary_sync_fails(
    tmp_path: Path,
) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        cart_hub_url="http://10.1.18.250:8080",
        allowed_cart_hosts=["10.1.18.250", "10.1.18.251"],
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    ctrl = PitAgentController(pit_cfg)
    await ctrl.initialize()

    try:
        ctrl.cart_discovery._discovered_urls.add("http://10.1.18.251:8080")
        attempted_syncs: list[str] = []

        async def always_ok_probe(_client: httpx.AsyncClient, _url: str) -> bool:
            return True

        async def fake_sync(url: str, **_kwargs: Any) -> int:
            attempted_syncs.append(url)
            if url == "http://10.1.18.250:8080":
                raise PermissionError("untrusted pairing challenge on primary")
            return 3

        with (
            patch.object(ctrl.cart_discovery, "_probe_url", side_effect=always_ok_probe),
            patch.object(ctrl.sync_engine, "sync_from_cart_http", side_effect=fake_sync),
        ):
            pulled = await ctrl.cart_discovery.poll_once()

        assert pulled == 3
        assert attempted_syncs == ["http://10.1.18.250:8080", "http://10.1.18.251:8080"]

        # Also test ConnectError during sync_from_cart_http failover
        attempted_syncs.clear()

        async def fake_sync_connect_err(url: str, **_kwargs: Any) -> int:
            attempted_syncs.append(url)
            if url == "http://10.1.18.250:8080":
                raise httpx.ConnectError("connection reset mid-sync")
            return 2

        with (
            patch.object(ctrl.cart_discovery, "_probe_url", side_effect=always_ok_probe),
            patch.object(ctrl.sync_engine, "sync_from_cart_http", side_effect=fake_sync_connect_err),
        ):
            pulled2 = await ctrl.cart_discovery.poll_once()

        assert pulled2 == 2
        assert attempted_syncs == ["http://10.1.18.250:8080", "http://10.1.18.251:8080"]
    finally:
        await ctrl.ledger.close()


def test_advantagescope_ttl_cache_and_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_now = [1000.0]
    monkeypatch.setattr("pit_agent.app.time.monotonic", lambda: fake_now[0])

    probe_results: list[Path | None] = [
        None,
        tmp_path / "AdvantageScope.exe",
        None,
        tmp_path / "AdvantageScope.exe",
        None,
    ]
    probe_calls: list[str | None] = []

    def spy_find(configured: str | None = None) -> Path | None:
        idx = len(probe_calls)
        probe_calls.append(configured)
        return probe_results[idx] if idx < len(probe_results) else None

    monkeypatch.setattr("pit_agent.app.find_advantagescope_executable", spy_find)

    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    ctrl = PitAgentController(cfg)
    # __init__ runs 1 probe, leaving _ascope_cache_mono=None so post-init monkeypatches apply
    probe_calls.clear()
    probe_results[:] = [
        tmp_path / "AdvantageScope.exe",  # call 1: initial /api/status
        None,  # call 2: TTL expiry
        tmp_path / "AdvantageScope.exe",  # call 3: PUT /api/config
        None,  # call 4: POST /api/diagnostics/recheck
        tmp_path / "AdvantageScope.exe",  # call 5: direct ctrl.config.advantagescope_exe edit
    ]

    app = create_pit_app(cfg, start_workers=False, controller=ctrl)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # 5 calls within 30s -> only 1 probe
        for _ in range(3):
            r = client.get("/api/status")
            assert r.status_code == 200
            assert r.json()["advantagescope_available"] is True
        with client.websocket_connect("/ws/status") as ws:
            initial = ws.receive_json()
            assert initial["advantagescope_available"] is True
        assert client.get("/api/status").status_code == 200
        assert len(probe_calls) == 1

        # Advance past 30s TTL -> re-probes
        fake_now[0] += 30.1
        r_expired = client.get("/api/status")
        assert r_expired.status_code == 200
        assert r_expired.json()["advantagescope_available"] is False
        assert len(probe_calls) == 2

        # Within 30s window, PUT /api/config forces re-probe
        r_put = client.put("/api/config", json={"tba_enabled": False})
        assert r_put.status_code == 200
        assert len(probe_calls) == 3
        assert client.get("/api/status").json()["advantagescope_available"] is True
        assert len(probe_calls) == 3

        # Within 30s window, POST /api/diagnostics/recheck forces re-probe
        r_recheck = client.post("/api/diagnostics/recheck")
        assert r_recheck.status_code == 200
        assert len(probe_calls) == 4
        assert client.get("/api/status").json()["advantagescope_available"] is False
        assert len(probe_calls) == 4

        # Direct mutation of ctrl.config.advantagescope_exe invalidates cache immediately
        fake_exe = tmp_path / "AdvantageScope.exe"
        fake_exe.write_bytes(b"exe")
        ctrl.config.advantagescope_exe = str(fake_exe)
        r_mutated = client.get("/api/status")
        assert r_mutated.status_code == 200
        assert r_mutated.json()["advantagescope_available"] is True
        assert len(probe_calls) == 5


@pytest.mark.asyncio
async def test_pit_status_counts_unified_across_all_endpoints(tmp_path: Path) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    ctrl = PitAgentController(cfg)
    # 2 match bundles (1 pending_review, 1 auto)
    _seed_bundle(
        ctrl.store,
        match_number=1,
        display_name="Q1",
        match_dir="Q1",
        bundle_kind="match",
        drive_approval="pending_review",
        files=[("robot/q1.wpilog", "robot_log", b"q1", "needs_review")],
    )
    _seed_bundle(
        ctrl.store,
        match_number=2,
        display_name="Q2",
        match_dir="Q2",
        bundle_kind="match",
        drive_approval="auto",
        files=[("robot/q2.wpilog", "robot_log", b"q2", "verified")],
    )
    # 1 non-empty test bundle (local_only)
    _seed_bundle(
        ctrl.store,
        match_type=None,
        match_number=None,
        display_name="Test 03-29 12:00",
        match_dir="Test_20260329_120000",
        bundle_kind="test",
        drive_approval="local_only",
        files=[("robot/test.wpilog", "robot_log", b"t", "verified")],
    )
    # 1 non-empty unsorted bundle with 3 files (local_only)
    _seed_bundle(
        ctrl.store,
        event_code="_UNSORTED",
        match_type=None,
        match_number=None,
        display_name="Unsorted 03-29 12:05",
        event_dir="_UNSORTED",
        match_dir="Run_20260329_120500",
        bundle_kind="unsorted",
        drive_approval="local_only",
        files=[
            ("robot/u1.wpilog", "robot_log", b"u1", "verified"),
            ("robot/u2.wpilog", "robot_log", b"u2", "verified"),
            ("robot/u3.wpilog", "robot_log", b"u3", "verified"),
        ],
    )
    # 1 non-empty staged bundle (pending_review) + 1 empty staged bundle (must be ignored)
    _seed_bundle(
        ctrl.store,
        event_code="_STAGING",
        match_type=None,
        match_number=None,
        display_name="Staged 1",
        event_dir="_STAGING",
        match_dir="INBOX",
        bundle_kind="staged",
        drive_approval="pending_review",
        files=[("robot/s1.wpilog", "robot_log", b"s1", "needs_review")],
    )
    _seed_bundle(
        ctrl.store,
        event_code="_STAGING",
        match_type=None,
        match_number=None,
        display_name="Empty Staged",
        event_dir="_STAGING",
        match_dir="EMPTY",
        bundle_kind="staged",
        drive_approval="pending_review",
        files=None,
    )

    expected = {
        "matches_total": 3,
        "unsorted_file_count": 3,
        "needs_review_count": 2,
        "local_only_count": 2,
    }

    def _assert_counts(payload: dict[str, Any]) -> None:
        for k, v in expected.items():
            assert payload[k] == v, f"Mismatch for {k}: {payload[k]} != {v}"

    await ctrl.initialize()
    _assert_counts(ctrl.status.model_dump(mode="json"))

    captured_broadcast: list[dict[str, Any]] = []
    orig_broadcast = ctrl.ws_hub.broadcast

    async def spy_broadcast(payload: dict[str, Any]) -> None:
        captured_broadcast.append(payload)
        await orig_broadcast(payload)

    ctrl.ws_hub.broadcast = spy_broadcast  # type: ignore[method-assign]
    await ctrl.broadcast_status()
    assert len(captured_broadcast) == 1
    _assert_counts(captured_broadcast[0])
    await ctrl.ledger.close()

    app = create_pit_app(cfg, start_workers=False, controller=ctrl)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        st_http = client.get("/api/status")
        assert st_http.status_code == 200
        _assert_counts(st_http.json())

        with client.websocket_connect("/ws/status") as ws:
            ws_initial = ws.receive_json()
            _assert_counts(ws_initial)

        diag_bundle = client.get("/api/diagnostics/bundle")
        assert diag_bundle.status_code == 200
        _assert_counts(diag_bundle.json()["live_status"])


@pytest.mark.asyncio
@pytest.mark.parametrize("start_workers", [False, True])
async def test_lifespan_closes_ledger_for_both_worker_modes(
    tmp_path: Path, start_workers: bool
) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    app = create_pit_app(cfg, start_workers=start_workers)
    ctrl: PitAgentController = app.state.controller
    async with app.router.lifespan_context(app):
        assert ctrl.ledger._conn is not None
    assert ctrl.ledger._conn is None


@pytest.mark.asyncio
async def test_apply_edit_op_src_emptied_purges_drive_ghost_manifest_before_moving_ledger_records(
    tmp_path: Path,
) -> None:
    deleted_calls: list[tuple[str, bool, bool]] = []

    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_root_folder="FRC_MatchData",
        scan_system_drives=False,
    )
    ctrl = PitAgentController(cfg)
    await ctrl.initialize()

    try:
        # Subcase A: only data file synced to Drive (no manifest.json sync record)
        _, q10 = _seed_bundle(
            ctrl.store,
            match_number=10,
            display_name="Q10",
            match_dir="Q10",
            files=[("robot/a.wpilog", "robot_log", b"a10", "verified")],
        )
        await ctrl.ledger.mark_sync_status(
            bundle_id=q10.bundle_id,
            relative_path="robot/a.wpilog",
            target="google_drive",
            sha256=q10.files[0].sha256,
            status="complete",
        )
        await ctrl.ledger.mark_ingested(
            source_id="cart:http",
            original_name="robot/a.wpilog",
            size_bytes=q10.files[0].size_bytes,
            mtime_epoch=0.0,
            sha256=q10.files[0].sha256,
            bundle_id=q10.bundle_id,
            relative_path="robot/a.wpilog",
        )

        # Subcase B: only manifest.json synced to Drive
        _, q12 = _seed_bundle(
            ctrl.store,
            match_number=12,
            display_name="Q12",
            match_dir="Q12",
            files=[("robot/b.wpilog", "robot_log", b"b12", "verified")],
        )
        await ctrl.ledger.mark_sync_status(
            bundle_id=q12.bundle_id,
            relative_path="manifest.json",
            target="google_drive",
            sha256="manifest-hash",
            status="complete",
        )

        # Subcase C: 2 files in Q14, move 1 -> file-level delete only
        _, q14 = _seed_bundle(
            ctrl.store,
            match_number=14,
            display_name="Q14",
            match_dir="Q14",
            files=[
                ("robot/c1.wpilog", "robot_log", b"c1", "verified"),
                ("robot/c2.wpilog", "robot_log", b"c2", "verified"),
            ],
        )
        await ctrl.ledger.mark_sync_status(
            bundle_id=q14.bundle_id,
            relative_path="robot/c1.wpilog",
            target="google_drive",
            sha256=q14.files[0].sha256,
            status="complete",
        )

        # Subcase D: delete_file of sole file in Q15 where manifest.json was synced
        _, q15 = _seed_bundle(
            ctrl.store,
            match_number=15,
            display_name="Q15",
            match_dir="Q15",
            files=[("robot/d1.wpilog", "robot_log", b"d1", "verified")],
        )
        await ctrl.ledger.mark_sync_status(
            bundle_id=q15.bundle_id,
            relative_path="manifest.json",
            target="google_drive",
            sha256="manifest-hash-15",
            status="complete",
        )

        async def spy_delete_exec(remote_dest: str, is_dir: bool) -> None:
            # Verify ledger sync_records have NOT been wiped yet when purge runs!
            bid = (
                "2026_Manor_Q10"
                if "Q10" in remote_dest
                else "2026_Manor_Q12"
                if "Q12" in remote_dest
                else "2026_Manor_Q14"
                if "Q14" in remote_dest
                else "2026_Manor_Q15"
            )
            had_synced = await ctrl.ledger.has_any_synced(bid, "google_drive")
            deleted_calls.append((remote_dest, is_dir, had_synced))

        ctrl.cloud_uploader._delete_executor = spy_delete_exec

        # Execute Subcase A
        await ctrl.apply_edit_op(
            BundleEditOp(
                op_id="op-a",
                origin="pit",
                op_type="move_file",
                src_bundle_id=q10.bundle_id,
                src_relative_path="robot/a.wpilog",
                target_event_code="Manor",
                target_season_year=2026,
                target_match_type="Q",
                target_match_number=11,
                target_display_name="Q11",
                target_event_dir="2026_Manor",
                target_match_dir="Q11",
                target_bundle_kind="match",
            )
        )
        assert deleted_calls[-1] == ("team118-gdrive:/FRC_MatchData/2026_Manor/Q10", True, True)
        assert not await ctrl.ledger.has_any_synced(q10.bundle_id, "google_drive")
        assert await ctrl.ledger.is_ingested("cart:http", "robot/a.wpilog", q10.files[0].size_bytes)

        # Execute Subcase B
        await ctrl.apply_edit_op(
            BundleEditOp(
                op_id="op-b",
                origin="pit",
                op_type="move_file",
                src_bundle_id=q12.bundle_id,
                src_relative_path="robot/b.wpilog",
                target_event_code="Manor",
                target_season_year=2026,
                target_match_type="Q",
                target_match_number=13,
                target_display_name="Q13",
                target_event_dir="2026_Manor",
                target_match_dir="Q13",
                target_bundle_kind="match",
            )
        )
        assert deleted_calls[-1] == ("team118-gdrive:/FRC_MatchData/2026_Manor/Q12", True, True)

        # Execute Subcase C (partial move -> file delete only)
        await ctrl.apply_edit_op(
            BundleEditOp(
                op_id="op-c",
                origin="pit",
                op_type="move_file",
                src_bundle_id=q14.bundle_id,
                src_relative_path="robot/c1.wpilog",
                target_event_code="Manor",
                target_season_year=2026,
                target_match_type="Q",
                target_match_number=16,
                target_display_name="Q16",
                target_event_dir="2026_Manor",
                target_match_dir="Q16",
                target_bundle_kind="match",
            )
        )
        assert deleted_calls[-1] == (
            "team118-gdrive:/FRC_MatchData/2026_Manor/Q14/robot/c1.wpilog",
            False,
            True,
        )

        # Execute Subcase D (delete_file sole file -> single directory purge, no redundant file delete)
        before_d = len(deleted_calls)
        await ctrl.apply_edit_op(
            BundleEditOp(
                op_id="op-d",
                origin="pit",
                op_type="delete_file",
                src_bundle_id=q15.bundle_id,
                src_relative_path="robot/d1.wpilog",
            )
        )
        assert len(deleted_calls) == before_d + 1
        assert deleted_calls[-1] == ("team118-gdrive:/FRC_MatchData/2026_Manor/Q15", True, True)
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_put_config_active_event_preserves_mixed_case_syncs_state_and_handles_offline_cart(
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "pit-config.yaml"
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    save_pit_config(cfg_path, cfg)

    app = create_pit_app(cfg, config_path=cfg_path, start_workers=False)
    ctrl: PitAgentController = app.state.controller
    async with app.router.lifespan_context(app):
        # Simulate Cart previously connected at an unreachable port
        ctrl.status.cart_connected = True
        ctrl.status.cart_url = "http://127.0.0.1:59999"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8090",
        ) as api:
            resp = await api.put(
                "/api/config",
                json={"active_event_code": "Manor", "active_event_year": 2026},
            )
            assert resp.status_code == 200
            assert resp.json()["active_event_code"] == "Manor"
            assert ctrl.config.active_event_code == "Manor"
            assert load_pit_config(cfg_path).active_event_code == "Manor"
            assert ctrl.active_event.event_code == "Manor"
            assert ctrl.status.active_event_code == "Manor"

            active_ev_disk = json.loads(
                (Path(cfg.data_dir) / "active_event.json").read_text(encoding="utf-8")
            )
            assert active_ev_disk["event_code"] == "Manor"
            assert (await api.get("/api/event")).json()["event_code"] == "Manor"

            # tba_worker.refresh_once() must NOT clobber "Manor" -> "MANOR"
            await ctrl.tba_worker.refresh_once()
            assert ctrl.status.active_event_code == "Manor"

            # Simulated restart preserves mixed-case event
            restarted_ctrl = PitAgentController(load_pit_config(cfg_path), config_path=cfg_path)
            assert restarted_ctrl.active_event.event_code == "Manor"
            assert restarted_ctrl.status.active_event_code == "Manor"
            await restarted_ctrl.ledger.close()

            # Year prefix and spaces normalize cleanly while preserving case
            resp2 = await api.put(
                "/api/config",
                json={"active_event_code": "2026_Houston District"},
            )
            assert resp2.status_code == 200
            assert resp2.json()["active_event_code"] == "Houston_District"
            assert ctrl.status.active_event_code == "Houston_District"

            # Clearing active_event_code falls back cleanly to TEST
            resp3 = await api.put("/api/config", json={"active_event_code": ""})
            assert resp3.status_code == 200
            assert resp3.json()["active_event_code"] is None
            assert ctrl.active_event.event_code == "TEST"
            assert ctrl.status.active_event_code == "TEST"
            cleared_disk = json.loads(
                (Path(cfg.data_dir) / "active_event.json").read_text(encoding="utf-8")
            )
            assert cleared_disk["event_code"] == "TEST"


@pytest.mark.asyncio
async def test_approve_drive_upload_404_when_vanished_and_status_exposes_rclone_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        scan_system_drives=False,
    )
    which_path = [r"/usr/local/bin/rclone"]
    monkeypatch.setattr("pit_agent.cloud_uploader.shutil.which", lambda _exe: which_path[0])

    app = create_pit_app(cfg, start_workers=False)
    ctrl: PitAgentController = app.state.controller
    async with app.router.lifespan_context(app):
        _seed_bundle(
            ctrl.store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="pending_review",
            files=[("robot/q5.wpilog", "robot_log", b"q5", "needs_review")],
        )

        # Status exposes rclone_enabled & rclone_path initially, on PUT /api/config, and on recheck
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8090",
        ) as api:
            st1 = (await api.get("/api/status")).json()
            assert st1["rclone_enabled"] is True
            assert st1["rclone_path"] == "/usr/local/bin/rclone"

            await api.put("/api/config", json={"rclone_enabled": False})
            st2 = (await api.get("/api/status")).json()
            assert st2["rclone_enabled"] is False
            assert st2["rclone_path"] == "/usr/local/bin/rclone"

            which_path[0] = "/opt/rclone/rclone"
            await api.put("/api/config", json={"rclone_enabled": True})
            st3 = (await api.get("/api/status")).json()
            assert st3["rclone_enabled"] is True
            assert st3["rclone_path"] == "/opt/rclone/rclone"

            which_path[0] = "/usr/bin/rclone-rechecked"
            rec = await api.post("/api/diagnostics/recheck")
            assert rec.status_code == 200
            st4 = (await api.get("/api/status")).json()
            assert st4["rclone_path"] == "/usr/bin/rclone-rechecked"

            # Vanished bundle mid-op returns HTTP 404 instead of AssertionError
            orig_apply = ctrl.apply_edit_op

            async def vanish_after_apply(op: BundleEditOp, *, record: bool = True) -> bool:
                res = await orig_apply(op, record=record)
                ctrl.store.delete_bundle(op.src_bundle_id)
                return res

            monkeypatch.setattr(ctrl, "apply_edit_op", vanish_after_apply)
            res_approve = await api.post(
                "/api/matches/2026_Manor_Q5/approve-drive",
                json={"drive_approval": "approved"},
            )
            assert res_approve.status_code == 404
            assert res_approve.json()["detail"] == "Match bundle not found"


@pytest.mark.asyncio
async def test_mid_sync_cloud_uploader_and_broadcast_race_on_local_only_bundle_http_and_shuttle(
    tmp_path: Path,
) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_root_folder="FRC_MatchData",
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    uploaded_dests: list[str] = []

    async def spy_upload(_local_path: Path, remote_dest: str) -> None:
        uploaded_dests.append(remote_dest)

    pit_ctrl.cloud_uploader._upload_executor = spy_upload

    observed_local_only_counts: list[int] = []
    orig_broadcast_status = pit_ctrl.broadcast_status

    async def spy_broadcast_status() -> None:
        await orig_broadcast_status()
        observed_local_only_counts.append(pit_ctrl.status.local_only_count)

    pit_ctrl.broadcast_status = spy_broadcast_status  # type: ignore[method-assign]
    pit_ctrl.sync_engine._on_status_change = spy_broadcast_status

    try:
        pit_q5_dir, _ = _seed_bundle(
            pit_ctrl.store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/orig.wpilog", "robot_log", b"orig-log", "verified")],
        )

        # Part A: Cart HTTP late ingestion on existing local_only Q5 + brand-new local_only Q8 + brand-new pending_review Q9
        cart_store = BundleStore(tmp_path / "cart_archive")
        _seed_bundle(
            cart_store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/orig.wpilog", "robot_log", b"orig-log", "verified"),
                ("robot/late1.wpilog", "robot_log", b"late1-log", "verified"),
                ("limelight/late2.mp4", "limelight_video", b"late2-mp4", "verified"),
            ],
        )
        _seed_bundle(
            cart_store,
            match_number=8,
            display_name="Q8",
            match_dir="Q8",
            bundle_kind="match",
            drive_approval="local_only",
            files=[
                ("robot/n1.wpilog", "robot_log", b"n1-log", "verified"),
                ("limelight/n2.mp4", "limelight_video", b"n2-mp4", "verified"),
            ],
        )
        _seed_bundle(
            cart_store,
            match_number=9,
            display_name="Q9",
            match_dir="Q9",
            bundle_kind="match",
            drive_approval="pending_review",
            files=[
                ("robot/p1.wpilog", "robot_log", b"p1-log", "verified"),
                ("robot/p2.wpilog", "robot_log", b"p2-log", "needs_review"),
            ],
        )

        fake_cart = FastAPI()

        @fake_cart.get("/api/bundles")
        def _bundles() -> list[dict[str, Any]]:
            return sorted(
                [m.model_dump(mode="json") for m in cart_store.list_bundles()],
                key=lambda m: m["bundle_id"],
            )

        @fake_cart.get("/api/edits")
        def _edits() -> list[dict[str, Any]]:
            return []

        @fake_cart.post("/api/bundles/{bundle_id}/ack-pit-sync")
        def _ack(bundle_id: str) -> dict[str, str]:
            return {"status": "ok"}

        @fake_cart.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
        def _file(bundle_id: str, rel_path: str) -> Any:
            found = cart_store.get_bundle(bundle_id)
            assert found is not None
            fpath = found[0] / rel_path
            if rel_path in ("limelight/late2.mp4", "limelight/n2.mp4", "robot/p2.wpilog"):
                payload = fpath.read_bytes()

                async def _stream_mid_check():
                    yield payload[:4]
                    fresh = BundleStore(pit_cfg.archive_path)
                    if bundle_id == "2026_Manor_Q5":
                        m = fresh.load_manifest(pit_q5_dir)
                        assert m is not None and m.drive_approval == "local_only"
                        await pit_ctrl.broadcast_status()
                        assert pit_ctrl.status.local_only_count >= 1
                    elif bundle_id == "2026_Manor_Q8":
                        q8_loaded = fresh.get_bundle("2026_Manor_Q8")
                        assert q8_loaded is not None and q8_loaded[1].drive_approval == "local_only"
                    elif bundle_id == "2026_Manor_Q9":
                        q9_loaded = fresh.get_bundle("2026_Manor_Q9")
                        assert q9_loaded is not None and q9_loaded[1].drive_approval == "pending_review"
                    enqueued = await pit_ctrl.cloud_uploader.enqueue_all_pending()
                    await pit_ctrl.cloud_uploader.drain_queue()
                    assert enqueued == 0
                    assert uploaded_dests == []
                    yield payload[4:]

                return StreamingResponse(_stream_mid_check(), media_type="application/octet-stream")
            return FileResponse(fpath)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake_cart), base_url="http://cart-test"
        ) as client:
            pulled_http = await pit_ctrl.sync_engine.sync_from_cart_http(
                "http://cart-test", http_client=client
            )
            assert pulled_http == 6

        # Part B: Shuttle SSD late ingestion on Q5 + brand-new local_only Q10
        shuttle_dir = tmp_path / "shuttle"
        shuttle_dir.mkdir()
        (shuttle_dir / ".frc-shuttle.json").write_text(
            json.dumps({"label": "FRC_SHUTTLE", "team_number": 118, "shuttle_id": "sh-race"}),
            encoding="utf-8",
        )
        shuttle_store = BundleStore(shuttle_dir)
        _seed_bundle(
            shuttle_store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/orig.wpilog", "robot_log", b"orig-log", "verified"),
                ("robot/late1.wpilog", "robot_log", b"late1-log", "verified"),
                ("limelight/late2.mp4", "limelight_video", b"late2-mp4", "verified"),
                ("video/sh1.mp4", "field_video", b"sh1-mp4", "verified"),
                ("video/sh2.mp4", "field_video", b"sh2-mp4", "verified"),
            ],
        )
        _seed_bundle(
            shuttle_store,
            match_number=10,
            display_name="Q10",
            match_dir="Q10",
            bundle_kind="match",
            drive_approval="local_only",
            files=[
                ("robot/s1.wpilog", "robot_log", b"s1-log", "verified"),
                ("limelight/s2.mp4", "limelight_video", b"s2-mp4", "verified"),
            ],
        )

        orig_copy = pit_ctrl.sync_engine._copy_verified_file

        async def checked_copy(src: Path, dest: Path, expected_size: int, expected_sha256: str) -> None:
            if src.name in ("sh2.mp4", "s2.mp4"):
                fresh = BundleStore(pit_cfg.archive_path)
                m5 = fresh.load_manifest(pit_q5_dir)
                assert m5 is not None and m5.drive_approval == "local_only"
                if src.name == "s2.mp4":
                    q10_loaded = fresh.get_bundle("2026_Manor_Q10")
                    assert q10_loaded is not None and q10_loaded[1].drive_approval == "local_only"
                await pit_ctrl.broadcast_status()
                assert pit_ctrl.status.local_only_count >= 1
                enqueued = await pit_ctrl.cloud_uploader.enqueue_all_pending()
                await pit_ctrl.cloud_uploader.drain_queue()
                assert enqueued == 0
                assert uploaded_dests == []
            await orig_copy(src, dest, expected_size, expected_sha256)

        pit_ctrl.sync_engine._copy_verified_file = checked_copy  # type: ignore[method-assign]
        pulled_sh = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
        assert pulled_sh == 4

        assert uploaded_dests == []
        assert observed_local_only_counts and all(c >= 1 for c in observed_local_only_counts)
        final_q5 = pit_ctrl.store.load_manifest(pit_q5_dir)
        assert final_q5 is not None
        assert len(final_q5.files) == 5
        assert final_q5.drive_approval == "local_only"
        final_q8 = pit_ctrl.store.get_bundle("2026_Manor_Q8")
        assert final_q8 is not None and final_q8[1].drive_approval == "local_only"
        final_q9 = pit_ctrl.store.get_bundle("2026_Manor_Q9")
        assert final_q9 is not None and final_q9[1].drive_approval == "pending_review"
        final_q10 = pit_ctrl.store.get_bundle("2026_Manor_Q10")
        assert final_q10 is not None and final_q10[1].drive_approval == "local_only"
    finally:
        await pit_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_cancelled_error_mid_bundle_preserves_local_only_on_disk_http_and_shuttle(
    tmp_path: Path,
) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_root_folder="FRC_MatchData",
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    try:
        q5_dir, _ = _seed_bundle(
            pit_ctrl.store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/orig.wpilog", "robot_log", b"orig", "verified")],
        )
        q6_dir, _ = _seed_bundle(
            pit_ctrl.store,
            match_number=6,
            display_name="Q6",
            match_dir="Q6",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/orig.wpilog", "robot_log", b"orig6", "verified")],
        )

        # Part A & B: HTTP CancelledError mid-File-2 on existing Q5 + mid-File-1 on brand-new Q11
        cart_store = BundleStore(tmp_path / "cart_archive")
        _seed_bundle(
            cart_store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/orig.wpilog", "robot_log", b"orig", "verified"),
                ("robot/f1.wpilog", "robot_log", b"f1-bytes", "verified"),
                ("limelight/f2.mp4", "limelight_video", b"f2-bytes", "verified"),
            ],
        )
        _seed_bundle(
            cart_store,
            match_number=11,
            display_name="Q11",
            match_dir="Q11",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/b1.wpilog", "robot_log", b"b1-bytes", "verified")],
        )

        http_block_event = asyncio.Event()
        block_target = ["limelight/f2.mp4"]
        served_bundles: list[str] = ["2026_Manor_Q5"]

        fake_cart = FastAPI()

        @fake_cart.get("/api/bundles")
        def _bundles() -> list[dict[str, Any]]:
            return [
                m.model_dump(mode="json")
                for m in cart_store.list_bundles()
                if m.bundle_id in served_bundles
            ]

        @fake_cart.get("/api/edits")
        def _edits() -> list[dict[str, Any]]:
            return []

        @fake_cart.post("/api/bundles/{bundle_id}/ack-pit-sync")
        def _ack(bundle_id: str) -> dict[str, str]:
            return {"status": "ok"}

        @fake_cart.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
        def _file(bundle_id: str, rel_path: str) -> Any:
            found = cart_store.get_bundle(bundle_id)
            assert found is not None
            fpath = found[0] / rel_path
            if rel_path == block_target[0]:
                async def _hang():
                    yield b"part"
                    http_block_event.set()
                    await asyncio.Future()

                return StreamingResponse(_hang(), media_type="application/octet-stream")
            return FileResponse(fpath)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake_cart), base_url="http://cart-test"
        ) as client:
            task_q5 = asyncio.create_task(
                pit_ctrl.sync_engine.sync_from_cart_http("http://cart-test", http_client=client)
            )
            await asyncio.wait_for(http_block_event.wait(), timeout=2.0)
            task_q5.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task_q5

            disk_q5 = BundleStore(pit_cfg.archive_path).load_manifest(q5_dir)
            assert disk_q5 is not None
            assert disk_q5.drive_approval == "local_only"
            assert any(f.relative_path == "robot/f1.wpilog" for f in disk_q5.files)
            assert pit_ctrl.status.cart_syncing is False
            assert list(q5_dir.rglob("*.part")) == []

            # Cancel during File 1 of brand-new Q11 -> empty stub deleted
            http_block_event.clear()
            served_bundles[:] = ["2026_Manor_Q11"]
            block_target[0] = "robot/b1.wpilog"
            task_q11 = asyncio.create_task(
                pit_ctrl.sync_engine.sync_from_cart_http("http://cart-test", http_client=client)
            )
            await asyncio.wait_for(http_block_event.wait(), timeout=2.0)
            task_q11.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task_q11
            assert BundleStore(pit_cfg.archive_path).get_bundle("2026_Manor_Q11") is None
            assert pit_ctrl.status.cart_syncing is False

        # Part C & D: Shuttle CancelledError mid-File-2 on Q6 + mid-File-1 on brand-new Q12
        shuttle_dir = tmp_path / "shuttle"
        shuttle_dir.mkdir()
        (shuttle_dir / ".frc-shuttle.json").write_text(
            json.dumps({"label": "FRC_SHUTTLE", "team_number": 118, "shuttle_id": "sh-cancel"}),
            encoding="utf-8",
        )
        shuttle_store = BundleStore(shuttle_dir)
        _seed_bundle(
            shuttle_store,
            match_number=6,
            display_name="Q6",
            match_dir="Q6",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/orig.wpilog", "robot_log", b"orig6", "verified"),
                ("robot/s1.wpilog", "robot_log", b"s1-bytes", "verified"),
                ("limelight/s2.mp4", "limelight_video", b"s2-bytes", "verified"),
            ],
        )

        sh_block_event = asyncio.Event()
        sh_block_name = ["s2.mp4"]
        orig_copy = pit_ctrl.sync_engine._copy_verified_file

        async def cancelable_copy(src: Path, dest: Path, expected_size: int, expected_sha256: str) -> None:
            if src.name == sh_block_name[0]:
                sh_block_event.set()
                await asyncio.Future()
            await orig_copy(src, dest, expected_size, expected_sha256)

        pit_ctrl.sync_engine._copy_verified_file = cancelable_copy  # type: ignore[method-assign]
        task_q6 = asyncio.create_task(pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir))
        await asyncio.wait_for(sh_block_event.wait(), timeout=2.0)
        task_q6.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_q6

        disk_q6 = BundleStore(pit_cfg.archive_path).load_manifest(q6_dir)
        assert disk_q6 is not None
        assert disk_q6.drive_approval == "local_only"
        assert any(f.relative_path == "robot/s1.wpilog" for f in disk_q6.files)
        assert pit_ctrl.status.shuttle_syncing is False
        assert list(q6_dir.rglob("*.part")) == []

        # Brand-new Q12 cancelled mid-File-1 -> empty stub deleted
        _seed_bundle(
            shuttle_store,
            match_number=12,
            display_name="Q12",
            match_dir="Q12",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/c1.wpilog", "robot_log", b"c1-bytes", "verified")],
        )
        sh_block_event.clear()
        sh_block_name[0] = "c1.wpilog"
        task_q12 = asyncio.create_task(pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir))
        await asyncio.wait_for(sh_block_event.wait(), timeout=2.0)
        task_q12.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_q12
        assert BundleStore(pit_cfg.archive_path).get_bundle("2026_Manor_Q12") is None
        assert pit_ctrl.status.shuttle_syncing is False

        assert await pit_ctrl.cloud_uploader.enqueue_all_pending() == 0
    finally:
        await pit_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_overlapping_http_and_shuttle_sync_on_same_local_only_bundle_preserves_local_only(
    tmp_path: Path,
) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_root_folder="FRC_MatchData",
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    uploaded_dests: list[str] = []

    async def spy_upload(_local_path: Path, remote_dest: str) -> None:
        uploaded_dests.append(remote_dest)

    pit_ctrl.cloud_uploader._upload_executor = spy_upload

    try:
        assert pit_ctrl.sync_engine._cart_sync_lock is not pit_ctrl.sync_engine._shuttle_sync_lock

        # 1) Forward direction: Cart HTTP paused mid-Q5, Shuttle overlaps on Q5 + unrelated Q9
        q5_dir, _ = _seed_bundle(
            pit_ctrl.store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/orig.wpilog", "robot_log", b"orig", "verified")],
        )
        cart_store = BundleStore(tmp_path / "cart_archive")
        _seed_bundle(
            cart_store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/orig.wpilog", "robot_log", b"orig", "verified"),
                ("robot/http1.wpilog", "robot_log", b"http1", "verified"),
                ("limelight/http2.mp4", "limelight_video", b"http2", "verified"),
            ],
        )

        shuttle_dir = tmp_path / "shuttle"
        shuttle_dir.mkdir()
        (shuttle_dir / ".frc-shuttle.json").write_text(
            json.dumps({"label": "FRC_SHUTTLE", "team_number": 118, "shuttle_id": "sh-overlap"}),
            encoding="utf-8",
        )
        shuttle_store = BundleStore(shuttle_dir)
        _seed_bundle(
            shuttle_store,
            match_number=5,
            display_name="Q5",
            match_dir="Q5",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/orig.wpilog", "robot_log", b"orig", "verified"),
                ("robot/sh1.wpilog", "robot_log", b"sh1", "verified"),
            ],
        )
        _seed_bundle(
            shuttle_store,
            match_number=9,
            display_name="Q9",
            match_dir="Q9",
            bundle_kind="match",
            drive_approval="local_only",
            files=[("robot/q9.wpilog", "robot_log", b"q9-only", "verified")],
        )

        cart_mid = asyncio.Event()
        cart_release = asyncio.Event()
        shuttle_release = asyncio.Event()
        http_pause_file = ["limelight/http2.mp4"]
        active_cart_ids = ["2026_Manor_Q5"]

        fake_cart = FastAPI()

        @fake_cart.get("/api/bundles")
        def _bundles() -> list[dict[str, Any]]:
            return [
                m.model_dump(mode="json")
                for m in cart_store.list_bundles()
                if m.bundle_id in active_cart_ids
            ]

        @fake_cart.get("/api/edits")
        def _edits() -> list[dict[str, Any]]:
            return []

        @fake_cart.post("/api/bundles/{bundle_id}/ack-pit-sync")
        def _ack(bundle_id: str) -> dict[str, str]:
            return {"status": "ok"}

        @fake_cart.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
        def _file(bundle_id: str, rel_path: str) -> Any:
            found = cart_store.get_bundle(bundle_id)
            assert found is not None
            fpath = found[0] / rel_path
            if rel_path == http_pause_file[0]:
                payload = fpath.read_bytes()

                async def _pause_stream():
                    yield payload[:2]
                    cart_mid.set()
                    await asyncio.wait_for(cart_release.wait(), timeout=5.0)
                    yield payload[2:]

                return StreamingResponse(_pause_stream(), media_type="application/octet-stream")
            return FileResponse(fpath)

        orig_copy = pit_ctrl.sync_engine._copy_verified_file
        sh_pause_name = ["sh1.wpilog"]
        sh_mid = asyncio.Event()

        async def gated_copy(src: Path, dest: Path, expected_size: int, expected_sha256: str) -> None:
            if src.name == sh_pause_name[0]:
                sh_mid.set()
                await asyncio.wait_for(shuttle_release.wait(), timeout=5.0)
            await orig_copy(src, dest, expected_size, expected_sha256)

        pit_ctrl.sync_engine._copy_verified_file = gated_copy  # type: ignore[method-assign]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake_cart), base_url="http://cart-test"
        ) as client:
            t_cart = asyncio.create_task(
                pit_ctrl.sync_engine.sync_from_cart_http("http://cart-test", http_client=client)
            )
            await asyncio.wait_for(cart_mid.wait(), timeout=2.0)
            t_shuttle = asyncio.create_task(pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir))
            await asyncio.sleep(0.03)
            # Release Cart BEFORE awaiting Shuttle -> deadlock-free with per-bundle lock
            cart_release.set()
            await asyncio.wait_for(t_cart, timeout=2.0)
            shuttle_release.set()
            await asyncio.wait_for(t_shuttle, timeout=2.0)

            disk_q5 = BundleStore(pit_cfg.archive_path).load_manifest(q5_dir)
            assert disk_q5 is not None
            assert disk_q5.drive_approval == "local_only"
            assert {f.relative_path for f in disk_q5.files} == {
                "robot/orig.wpilog",
                "robot/http1.wpilog",
                "limelight/http2.mp4",
                "robot/sh1.wpilog",
            }
            disk_q9 = BundleStore(pit_cfg.archive_path).get_bundle("2026_Manor_Q9")
            assert disk_q9 is not None and disk_q9[1].drive_approval == "local_only"

            # 2) Reverse direction: Shuttle paused mid-Q6, Cart HTTP overlaps on Q6
            q6_dir, _ = _seed_bundle(
                pit_ctrl.store,
                match_number=6,
                display_name="Q6",
                match_dir="Q6",
                bundle_kind="match",
                drive_approval="local_only",
                files=[("robot/orig6.wpilog", "robot_log", b"orig6", "verified")],
            )
            _seed_bundle(
                shuttle_store,
                match_number=6,
                display_name="Q6",
                match_dir="Q6",
                bundle_kind="match",
                drive_approval="auto",
                files=[
                    ("robot/orig6.wpilog", "robot_log", b"orig6", "verified"),
                    ("robot/s1.wpilog", "robot_log", b"s1", "verified"),
                    ("limelight/s2.mp4", "limelight_video", b"s2", "verified"),
                ],
            )
            _seed_bundle(
                cart_store,
                match_number=6,
                display_name="Q6",
                match_dir="Q6",
                bundle_kind="match",
                drive_approval="auto",
                files=[
                    ("robot/orig6.wpilog", "robot_log", b"orig6", "verified"),
                    ("robot/h1.wpilog", "robot_log", b"h1", "verified"),
                ],
            )
            sh_mid.clear()
            shuttle_release.clear()
            cart_release.clear()
            sh_pause_name[0] = "s2.mp4"
            active_cart_ids[:] = ["2026_Manor_Q6"]
            http_pause_file[0] = "robot/h1.wpilog"

            t_sh2 = asyncio.create_task(pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir))
            await asyncio.wait_for(sh_mid.wait(), timeout=2.0)
            t_cart2 = asyncio.create_task(
                pit_ctrl.sync_engine.sync_from_cart_http("http://cart-test", http_client=client)
            )
            await asyncio.sleep(0.03)
            shuttle_release.set()
            await asyncio.wait_for(t_sh2, timeout=2.0)
            cart_release.set()
            await asyncio.wait_for(t_cart2, timeout=2.0)

            disk_q6 = BundleStore(pit_cfg.archive_path).load_manifest(q6_dir)
            assert disk_q6 is not None
            assert disk_q6.drive_approval == "local_only"
            assert {f.relative_path for f in disk_q6.files} == {
                "robot/orig6.wpilog",
                "robot/s1.wpilog",
                "limelight/s2.mp4",
                "robot/h1.wpilog",
            }

        assert await pit_ctrl.cloud_uploader.enqueue_all_pending() == 0
        assert uploaded_dests == []
    finally:
        await pit_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_postprocess_partial_move_delete_and_local_only_preservation_mid_transcode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = BundleStore(tmp_path / "pit_archive")
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        ffmpeg_enabled=True,
        ffmpeg_executable="ffmpeg",
    )
    status = PitLiveStatus()
    mp4_ready_calls: list[str] = []

    async def on_ready(_bdir: Path, manifest: MatchManifest, mp4_entry: BundleFileEntry) -> None:
        mp4_ready_calls.append(f"{manifest.bundle_id}:{mp4_entry.relative_path}")

    worker = PostProcessWorker(cfg, store, status, on_mp4_ready=on_ready)
    monkeypatch.setattr("pit_agent.postprocess.shutil.which", lambda _exe: sys.executable)
    from frc_match_core.video_transcode import VideoColorInfo

    async def _noop_probe(*_args: Any, **_kwargs: Any) -> VideoColorInfo:
        return VideoColorInfo()

    async def _fake_encoder(*_args: Any, **_kwargs: Any) -> str:
        return "libx264"

    monkeypatch.setattr("pit_agent.postprocess.probe_video_color", _noop_probe)
    monkeypatch.setattr("pit_agent.postprocess.resolve_video_encoder", _fake_encoder)
    real_create_subproc = asyncio.create_subprocess_exec

    # Subcase A: Partial move_file of clip.avi to Q19 while keep.wpilog keeps Q18 alive
    q18_dir, q18_m = _seed_bundle(
        store,
        match_number=18,
        display_name="Q18",
        match_dir="Q18",
        files=[
            ("robot/keep.wpilog", "robot_log", b"keep-log", "verified"),
            ("limelight/clip.avi", "limelight_video", b"avi-bytes", "verified"),
        ],
    )
    clip_entry = next(f for f in q18_m.files if f.relative_path == "limelight/clip.avi")

    async def fake_ffmpeg_move(*args: Any, **_kwargs: Any) -> asyncio.subprocess.Process:
        out_part = Path(args[-1])
        out_part.parent.mkdir(parents=True, exist_ok=True)
        out_part.write_bytes(b"fake-mp4")
        store.move_file(
            q18_m.bundle_id,
            "limelight/clip.avi",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=19,
            target_display_name="Q19",
        )
        return await real_create_subproc(
            sys.executable,
            "-c",
            "import sys; sys.exit(0)",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    monkeypatch.setattr("pit_agent.postprocess.asyncio.create_subprocess_exec", fake_ffmpeg_move)
    res_move = await worker.process_one(q18_dir, q18_m.bundle_id, clip_entry)
    assert res_move is None
    assert mp4_ready_calls == []
    q18_after = store.get_bundle(q18_m.bundle_id)
    assert q18_after is not None
    assert [f.relative_path for f in q18_after[1].files] == ["robot/keep.wpilog"]
    assert not (q18_dir / "limelight" / "clip.mp4").exists()
    assert list(q18_dir.rglob("*.part")) == []
    q19_after = store.get_bundle("2026_Manor_Q19")
    assert q19_after is not None
    assert [f.relative_path for f in q19_after[1].files] == ["limelight/clip.avi"]
    assert worker._in_flight_keys == set()
    assert status.ffmpeg_active_file is None

    # Subcase B: Partial delete_file of del.avi mid-transcode while keep.wpilog keeps Q20 alive
    q20_dir, q20_m = _seed_bundle(
        store,
        match_number=20,
        display_name="Q20",
        match_dir="Q20",
        files=[
            ("robot/keep.wpilog", "robot_log", b"keep-log-20", "verified"),
            ("limelight/del.avi", "limelight_video", b"del-bytes", "verified"),
        ],
    )
    del_entry = next(f for f in q20_m.files if f.relative_path == "limelight/del.avi")

    async def fake_ffmpeg_del(*args: Any, **_kwargs: Any) -> asyncio.subprocess.Process:
        out_part = Path(args[-1])
        out_part.parent.mkdir(parents=True, exist_ok=True)
        out_part.write_bytes(b"fake-mp4")
        store.delete_file(q20_m.bundle_id, "limelight/del.avi")
        return await real_create_subproc(
            sys.executable,
            "-c",
            "import sys; sys.exit(0)",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    monkeypatch.setattr("pit_agent.postprocess.asyncio.create_subprocess_exec", fake_ffmpeg_del)
    res_del = await worker.process_one(q20_dir, q20_m.bundle_id, del_entry)
    assert res_del is None
    assert mp4_ready_calls == []
    q20_after = store.get_bundle(q20_m.bundle_id)
    assert q20_after is not None
    assert [f.relative_path for f in q20_after[1].files] == ["robot/keep.wpilog"]
    assert not (q20_dir / "limelight" / "del.mp4").exists()

    # Subcase C: pre_commit disappearance during compute_file_sha256 yield removes final_dest
    q21_dir, q21_m = _seed_bundle(
        store,
        match_number=21,
        display_name="Q21",
        match_dir="Q21",
        files=[
            ("robot/keep.wpilog", "robot_log", b"keep-log-21", "verified"),
            ("limelight/race.avi", "limelight_video", b"race-bytes", "verified"),
        ],
    )
    race_entry = next(f for f in q21_m.files if f.relative_path == "limelight/race.avi")

    async def fake_ffmpeg_ok(*args: Any, **_kwargs: Any) -> asyncio.subprocess.Process:
        out_part = Path(args[-1])
        out_part.parent.mkdir(parents=True, exist_ok=True)
        out_part.write_bytes(b"fake-mp4")
        return await real_create_subproc(
            sys.executable,
            "-c",
            "import sys; sys.exit(0)",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    def delete_during_hash(path: Path) -> str:
        digest = compute_file_sha256(path)
        if path.name == "race.mp4":
            store.delete_file(q21_m.bundle_id, "limelight/race.avi")
        return digest

    monkeypatch.setattr("pit_agent.postprocess.asyncio.create_subprocess_exec", fake_ffmpeg_ok)
    monkeypatch.setattr("pit_agent.postprocess.compute_file_sha256", delete_during_hash)
    res_precommit = await worker.process_one(q21_dir, q21_m.bundle_id, race_entry)
    assert res_precommit is None
    assert mp4_ready_calls == []
    assert not (q21_dir / "limelight" / "race.mp4").exists()

    # Subcase D: PostProcessWorker on a match local_only bundle preserves local_only after recording .mp4
    monkeypatch.setattr("pit_agent.postprocess.compute_file_sha256", compute_file_sha256)
    q22_dir, q22_m = _seed_bundle(
        store,
        match_number=22,
        display_name="Q22",
        match_dir="Q22",
        bundle_kind="match",
        drive_approval="local_only",
        files=[("limelight/local.avi", "limelight_video", b"local-avi", "verified")],
    )
    local_entry = q22_m.files[0]
    res_local = await worker.process_one(q22_dir, q22_m.bundle_id, local_entry)
    assert res_local is not None
    q22_after = store.get_bundle(q22_m.bundle_id)
    assert q22_after is not None
    assert q22_after[1].drive_approval == "local_only"
    assert mp4_ready_calls == [f"{q22_m.bundle_id}:limelight/local.mp4"]


@pytest.mark.asyncio
async def test_partial_delete_file_clears_drive_sync_records_so_reingest_reuploads(
    tmp_path: Path,
) -> None:
    mock_drive = tmp_path / "mock_drive"
    t0 = utc_now() - timedelta(minutes=10)
    t1 = t0 + timedelta(minutes=5)
    t2 = t1 + timedelta(minutes=5)

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        shuttle_mount_paths=[],
        pairing_token="paired-secret",
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote=f"local:{mock_drive}",
        rclone_root_folder="FRC_MatchData",
        scan_system_drives=False,
        pairing_token="paired-secret",
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    uploaded_dests: list[str] = []
    orig_copyto = pit_ctrl.cloud_uploader._run_rclone_copyto

    async def spy_copyto(local_path: Path, remote_dest: str) -> None:
        uploaded_dests.append(remote_dest)
        await orig_copyto(local_path, remote_dest)

    pit_ctrl.cloud_uploader._run_rclone_copyto = spy_copyto  # type: ignore[method-assign]

    try:
        # 1) Seed Cart Q20 with e1.wpilog + e2.wpilog at t0 and sync/upload to mock_drive
        cart_bdir, _ = cart_ctrl.store.ensure_bundle(
            event_code="Manor",
            season_year=2026,
            match_type="Q",
            match_number=20,
            display_name="Q20",
            event_dir="2026_Manor",
            match_dir="Q20",
            bundle_kind="match",
            drive_approval="auto",
        )
        e1_bytes = b"same-e1-bytes"
        e2_bytes = b"kept-e2-bytes"
        for rel, data in [("robot/e1.wpilog", e1_bytes), ("robot/e2.wpilog", e2_bytes)]:
            fp = cart_bdir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(data)
            cart_ctrl.store.record_file(
                cart_bdir,
                BundleFileEntry(
                    relative_path=rel,
                    category="robot_log",
                    source_device="roborio",
                    original_filename=fp.name,
                    size_bytes=len(data),
                    sha256=compute_file_sha256(fp),
                    ingested_at=t0,
                    sort_confidence="verified",
                ),
            )
        e1_sha = compute_file_sha256(cart_bdir / "robot/e1.wpilog")

        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app, client=("10.1.18.240", 50000)),
            base_url="http://10.1.18.250:8080",
        ) as cart_client:
            pulled1 = await pit_ctrl.sync_engine.sync_from_cart_http(
                "http://10.1.18.250:8080", http_client=cart_client
            )
            assert pulled1 == 2
            await pit_ctrl.cloud_uploader.drain_queue()
            drive_q20 = mock_drive / "FRC_MatchData" / "2026_Manor" / "Q20"
            assert (drive_q20 / "robot" / "e1.wpilog").read_bytes() == e1_bytes
            assert (drive_q20 / "robot" / "e2.wpilog").read_bytes() == e2_bytes
            assert await pit_ctrl.ledger.is_synced("2026_Manor_Q20", "robot/e1.wpilog", "google_drive", e1_sha)

            # 2) Partial delete_file at t1 clears e1 sync_records & Drive file, keeps e2 & manifest
            await cart_ctrl.state.apply_edit_op(
                BundleEditOp(
                    op_id="del-e1",
                    origin="cart",
                    created_at=t1,
                    op_type="delete_file",
                    src_bundle_id="2026_Manor_Q20",
                    src_relative_path="robot/e1.wpilog",
                    file_sha256=e1_sha,
                )
            )
            await pit_ctrl.sync_engine.sync_from_cart_http(
                "http://10.1.18.250:8080", http_client=cart_client
            )
            assert not (drive_q20 / "robot" / "e1.wpilog").exists()
            assert (drive_q20 / "robot" / "e2.wpilog").read_bytes() == e2_bytes
            assert await pit_ctrl.ledger.get_sync_status("2026_Manor_Q20", "robot/e1.wpilog", "google_drive") is None
            assert await pit_ctrl.ledger.get_sync_status("2026_Manor_Q20", "robot/e1.wpilog", "pit_local") is None
            assert await pit_ctrl.ledger.get_sync_status("2026_Manor_Q20", "robot/e2.wpilog", "google_drive") == "complete"

            # 3) Re-ingest identical e1.wpilog at t2 > t1 -> Pit pulls & re-uploads e1 without re-uploading e2
            e1_path = cart_bdir / "robot/e1.wpilog"
            e1_path.write_bytes(e1_bytes)
            re_m = cart_ctrl.store.record_file(
                cart_bdir,
                BundleFileEntry(
                    relative_path="robot/e1.wpilog",
                    category="robot_log",
                    source_device="roborio",
                    original_filename="e1.wpilog",
                    size_bytes=len(e1_bytes),
                    sha256=e1_sha,
                    ingested_at=t2,
                    sort_confidence="verified",
                ),
            )
            re_m.updated_at = t2
            cart_ctrl.store.save_manifest(cart_bdir, re_m)

            uploaded_dests.clear()
            pulled2 = await pit_ctrl.sync_engine.sync_from_cart_http(
                "http://10.1.18.250:8080", http_client=cart_client
            )
            assert pulled2 == 1
            await pit_ctrl.cloud_uploader.drain_queue()
            assert (drive_q20 / "robot" / "e1.wpilog").read_bytes() == e1_bytes
            assert any(d.endswith("/2026_Manor/Q20/robot/e1.wpilog") for d in uploaded_dests)
            assert not any(d.endswith("/2026_Manor/Q20/robot/e2.wpilog") for d in uploaded_dests)
            assert await pit_ctrl.ledger.is_synced("2026_Manor_Q20", "robot/e1.wpilog", "google_drive", e1_sha)
    finally:
        await pit_ctrl.ledger.close()
        await cart_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_test_to_match_upgrade_triggers_drive_enqueue_when_metadata_only(
    tmp_path: Path,
) -> None:
    mock_drive = tmp_path / "mock_drive"
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote=f"local:{mock_drive}",
        rclone_root_folder="FRC_MatchData",
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    try:
        # 1) Metadata-only test -> match upgrade triggers Drive upload via became_uploadable
        _, test_m = _seed_bundle(
            pit_ctrl.store,
            event_code="Manor",
            match_type=None,
            match_number=None,
            display_name="Test 03-29 10:00",
            match_dir="Test_20260329_100000",
            bundle_kind="test",
            drive_approval="local_only",
            files=[("robot/test.wpilog", "robot_log", b"test-log", "verified")],
        )
        await pit_ctrl.ledger.mark_sync_status(
            bundle_id=test_m.bundle_id,
            relative_path="robot/test.wpilog",
            target="pit_local",
            sha256=test_m.files[0].sha256,
            status="complete",
        )

        # 2) Multi-file test -> match upgrade where File 2 fails mid-sync must NOT promote/upload
        _, err_m = _seed_bundle(
            pit_ctrl.store,
            event_code="Manor",
            match_type=None,
            match_number=None,
            display_name="Test 03-29 10:05",
            match_dir="Test_20260329_100500",
            bundle_kind="test",
            drive_approval="local_only",
            files=[("robot/t1.wpilog", "robot_log", b"t1-log", "verified")],
        )
        await pit_ctrl.ledger.mark_sync_status(
            bundle_id=err_m.bundle_id,
            relative_path="robot/t1.wpilog",
            target="pit_local",
            sha256=err_m.files[0].sha256,
            status="complete",
        )

        cart_store = BundleStore(tmp_path / "cart_archive")
        _seed_bundle(
            cart_store,
            event_code="Manor",
            match_type=None,
            match_number=None,
            display_name="Test 03-29 10:00",
            match_dir="Test_20260329_100000",
            bundle_kind="match",
            drive_approval="auto",
            files=[("robot/test.wpilog", "robot_log", b"test-log", "verified")],
        )
        _seed_bundle(
            cart_store,
            event_code="Manor",
            match_type=None,
            match_number=None,
            display_name="Test 03-29 10:05",
            match_dir="Test_20260329_100500",
            bundle_kind="match",
            drive_approval="auto",
            files=[
                ("robot/t1.wpilog", "robot_log", b"t1-log", "verified"),
                ("robot/t2.wpilog", "robot_log", b"t2-fail", "verified"),
            ],
        )

        fake_cart = FastAPI()

        @fake_cart.get("/api/bundles")
        def _bundles() -> list[dict[str, Any]]:
            return [m.model_dump(mode="json") for m in cart_store.list_bundles()]

        @fake_cart.get("/api/edits")
        def _edits() -> list[dict[str, Any]]:
            return []

        @fake_cart.post("/api/bundles/{bundle_id}/ack-pit-sync")
        def _ack(bundle_id: str) -> dict[str, str]:
            return {"status": "ok"}

        @fake_cart.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
        def _file(bundle_id: str, rel_path: str) -> Any:
            if rel_path == "robot/t2.wpilog":
                from fastapi import HTTPException

                raise HTTPException(status_code=500, detail="simulated read failure")
            found = cart_store.get_bundle(bundle_id)
            assert found is not None
            return FileResponse(found[0] / rel_path)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake_cart), base_url="http://cart-test"
        ) as client:
            pulled = await pit_ctrl.sync_engine.sync_from_cart_http(
                "http://cart-test", http_client=client
            )
            assert pulled == 0

        await pit_ctrl.cloud_uploader.drain_queue()
        assert (
            mock_drive / "FRC_MatchData" / "2026_Manor" / "Test_20260329_100000" / "robot" / "test.wpilog"
        ).read_bytes() == b"test-log"
        assert not (
            mock_drive / "FRC_MatchData" / "2026_Manor" / "Test_20260329_100500"
        ).exists()
        err_after = pit_ctrl.store.get_bundle(err_m.bundle_id)
        assert err_after is not None
        assert err_after[1].bundle_kind == "test"
        assert err_after[1].drive_approval == "local_only"
    finally:
        await pit_ctrl.ledger.close()

