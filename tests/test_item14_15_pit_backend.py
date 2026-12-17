"""Regression tests for M4 Commit 3: Pit Agent worker hardening, status caching, and config sync."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from frc_match_core import (
    BundleEditOp,
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    compute_file_sha256,
)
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
