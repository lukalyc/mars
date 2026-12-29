"""Regression tests for M4 Commit 4 (Item 18): Companion tools & /api/ds/upload hardening."""

from __future__ import annotations

import asyncio
import builtins
import os
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from frc_match_core import BundleFileEntry, MatchManifest, compute_file_sha256

from tools.debrief_sync_client import DebriefSyncClient
from tools.ds_log_pusher import DsLogPusher


def _make_manifest(
    bundle_id: str,
    *,
    event_code: str = "Manor",
    season_year: int = 2026,
    match_type: str | None = "Q",
    match_number: int | None = 10,
    display_name: str = "Q10",
    event_dir: str = "2026_Manor",
    match_dir: str = "Q10",
    files: list[BundleFileEntry] | None = None,
) -> MatchManifest:
    return MatchManifest(
        bundle_id=bundle_id,
        event_code=event_code,
        season_year=season_year,
        match_type=match_type,  # type: ignore[arg-type]
        match_number=match_number,
        display_name=display_name,
        event_dir=event_dir,
        match_dir=match_dir,
        files=files or [],
    )


@pytest.mark.asyncio
async def test_debrief_sync_client_sha256_cache_offloads_to_thread_and_invalidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_dir = tmp_path / "remote_files"
    src_dir.mkdir()
    payload = b"WPILOG-SHA-CACHE-TEST" * 100
    remote_file = src_dir / "q10.wpilog"
    remote_file.write_bytes(payload)
    file_sha = compute_file_sha256(remote_file)

    manifest = _make_manifest(
        "2026_Manor_Q10",
        files=[
            BundleFileEntry(
                relative_path="robot/q10.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename="q10.wpilog",
                size_bytes=len(payload),
                sha256=file_sha,
            )
        ],
    )

    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> list[dict[str, Any]]:
        return [manifest.model_dump(mode="json")]

    @api_app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
    def _file(bundle_id: str, rel_path: str) -> FileResponse:
        return FileResponse(remote_file)

    @api_app.post("/api/debrief/heartbeat")
    def _hb() -> dict[str, str]:
        return {"status": "ok"}

    @api_app.post("/api/debrief/ack")
    def _ack() -> dict[str, str]:
        return {"status": "ok"}

    tablet_root = tmp_path / "tablet"
    client_sync = DebriefSyncClient(
        device_id="tab-1",
        label="Tab 1",
        cart_url="http://cart",
        archive_root=tablet_root,
    )
    # Pre-seed local file matching remote entry so Poll 1 hashes it off-loop and populates cache
    local_bdir, _ = client_sync.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=10,
        display_name="Q10",
    )
    local_file = local_bdir / "robot" / "q10.wpilog"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_bytes(payload)

    hash_threads: list[int] = []
    main_thread = threading.get_ident()
    orig_sha = compute_file_sha256

    def spy_sha(path: Path) -> str:
        hash_threads.append(threading.get_ident())
        return orig_sha(path)

    monkeypatch.setattr("tools.debrief_sync_client.compute_file_sha256", spy_sha)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        # Poll 1: hashes local file off the event-loop thread and skips download
        assert await client_sync.sync_once(http_client=api) == 0
        assert len(hash_threads) == 1
        assert hash_threads[0] != main_thread

        # Poll 2: identical (path, size, mtime_ns) hits cache -> zero extra compute_file_sha256 calls
        assert await client_sync.sync_once(http_client=api) == 0
        assert len(hash_threads) == 1

        # Mutate file contents while keeping same byte length & bumping mtime_ns -> invalidates cache
        corrupted = b"X" * len(payload)
        local_file.write_bytes(corrupted)
        st = local_file.stat()
        os.utime(local_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        pulled = await client_sync.sync_once(http_client=api)
        assert pulled == 1
        assert len(hash_threads) == 2
        assert hash_threads[1] != main_thread
        assert local_file.read_bytes() == payload

        # Poll 4 after download: cache was primed from writer.sha256 -> zero extra hashes
        assert await client_sync.sync_once(http_client=api) == 0
        assert len(hash_threads) == 2


@pytest.mark.asyncio
async def test_debrief_sync_client_keeps_avi_until_mp4_lands_locally(tmp_path: Path) -> None:
    remote_dir = tmp_path / "remote"
    remote_dir.mkdir()
    avi_bytes = b"RIFF_RAW_AVI_PAYLOAD"
    mp4_bytes = b"\x00\x00\x00\x18ftypmp42_CONVERTED"
    avi_path = remote_dir / "clip.avi"
    mp4_path = remote_dir / "clip.mp4"
    avi_path.write_bytes(avi_bytes)
    mp4_path.write_bytes(mp4_bytes)

    avi_entry = BundleFileEntry(
        relative_path="limelight/ll/clip.avi",
        category="limelight_video",
        source_device="limelight-front",
        original_filename="clip.avi",
        size_bytes=len(avi_bytes),
        sha256=compute_file_sha256(avi_path),
    )
    mp4_entry = BundleFileEntry(
        relative_path="limelight/ll/clip.mp4",
        category="limelight_video",
        source_device="limelight-front:ffmpeg",
        original_filename="clip.mp4",
        size_bytes=len(mp4_bytes),
        sha256=compute_file_sha256(mp4_path),
    )

    state: dict[str, Any] = {
        "files": [avi_entry],
        "pending_transcode": False,
        "serve_mp4_404": False,
        "acks": [],
    }
    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> Response:
        m = _make_manifest("2026_Manor_Q11", match_number=11, display_name="Q11", match_dir="Q11", files=state["files"])
        headers = {}
        if state["pending_transcode"]:
            headers["x-cart-transcode-pending-bundles"] = "2026_Manor_Q11"
        import json

        return Response(
            content=json.dumps([m.model_dump(mode="json")]),
            media_type="application/json",
            headers=headers,
        )

    @api_app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
    def _file(bundle_id: str, rel_path: str) -> Response:
        if rel_path.endswith(".avi"):
            return Response(content=avi_bytes, media_type="video/x-msvideo")
        if rel_path.endswith(".mp4"):
            if state["serve_mp4_404"]:
                return Response(status_code=404)
            return Response(content=mp4_bytes, media_type="video/mp4")
        return Response(status_code=404)

    @api_app.post("/api/debrief/heartbeat")
    def _hb() -> dict[str, str]:
        return {"status": "ok"}

    @api_app.post("/api/debrief/ack")
    def _ack() -> dict[str, str]:
        state["acks"].append("ack")
        return {"status": "ok"}

    tablet_root = tmp_path / "tablet"
    debrief = DebriefSyncClient(
        device_id="tab-avi",
        label="Tab AVI",
        cart_url="http://cart",
        archive_root=tablet_root,
    )
    local_avi = tablet_root / "2026_Manor" / "Q11" / "limelight" / "ll" / "clip.avi"
    local_mp4 = tablet_root / "2026_Manor" / "Q11" / "limelight" / "ll" / "clip.mp4"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        # Step 1: FFmpeg off/not started -> pulls .avi
        assert await debrief.sync_once(http_client=api) == 1
        assert local_avi.is_file()
        assert len(state["acks"]) == 1

        # Step 2: Cart begins transcode (pending_transcode header) -> keep already-downloaded .avi
        state["pending_transcode"] = True
        assert await debrief.sync_once(http_client=api) == 0
        assert local_avi.is_file()

        # Step 3: Cart manifest has .mp4, but file returns 404 -> .avi MUST remain intact and no false ack
        state["pending_transcode"] = False
        state["files"] = [avi_entry, mp4_entry]
        state["serve_mp4_404"] = True
        assert await debrief.sync_once(http_client=api) == 0
        assert local_avi.is_file()
        assert not local_mp4.exists()
        assert len(state["acks"]) == 1

        # Step 4: Cart serves .mp4 200 OK -> .mp4 lands locally and .avi is pruned cleanly
        state["serve_mp4_404"] = False
        assert await debrief.sync_once(http_client=api) == 1
        assert local_mp4.is_file()
        assert local_mp4.read_bytes() == mp4_bytes
        assert not local_avi.exists()
        local_m = debrief.store.load_manifest(local_mp4.parents[2])
        assert local_m is not None
        assert [f.relative_path for f in local_m.files] == ["limelight/ll/clip.mp4"]
        assert len(state["acks"]) == 2


@pytest.mark.asyncio
async def test_debrief_sync_client_prunes_when_cart_empty_cleans_parts_and_stops(
    tmp_path: Path,
) -> None:
    tablet_root = tmp_path / "tablet"
    stale_dir = tablet_root / "2026_Manor" / "Q10" / "video"
    stale_dir.mkdir(parents=True, exist_ok=True)
    stale_part = stale_dir / ".partial.mp4.part"
    stale_tmp = stale_dir / ".manifest.json.tmp"
    stale_part.write_bytes(b"half")
    stale_tmp.write_bytes(b"{")

    payload = b"Q10-LOG-BYTES"
    log_file = tmp_path / "q10.wpilog"
    log_file.write_bytes(payload)
    entry = BundleFileEntry(
        relative_path="robot/q10.wpilog",
        category="robot_log",
        source_device="roborio",
        original_filename="q10.wpilog",
        size_bytes=len(payload),
        sha256=compute_file_sha256(log_file),
    )

    cart_state: dict[str, Any] = {
        "manifests": [
            _make_manifest("2026_Manor_Q10", match_number=10, display_name="Q10", files=[entry])
        ]
    }
    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> list[dict[str, Any]]:
        return [m.model_dump(mode="json") for m in cart_state["manifests"]]

    @api_app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
    def _file(bundle_id: str, rel_path: str) -> Response:
        return Response(content=payload, media_type="application/octet-stream")

    @api_app.post("/api/debrief/heartbeat")
    def _hb() -> dict[str, str]:
        return {"status": "ok"}

    @api_app.post("/api/debrief/ack")
    def _ack() -> dict[str, str]:
        return {"status": "ok"}

    debrief = DebriefSyncClient(
        device_id="tab-empty",
        label="Tab Empty",
        cart_url="http://cart",
        archive_root=tablet_root,
        poll_interval=5.0,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        assert await debrief.sync_once(http_client=api) == 1
        assert not stale_part.exists()
        assert not stale_tmp.exists()
        assert len(debrief.store.list_bundles()) == 1
        assert debrief._last_acked_signature is not None

        # Cart returns empty manifest list -> local bundle pruned & ack signature reset
        cart_state["manifests"] = []
        assert await debrief.sync_once(http_client=api) == 0
        assert debrief.store.list_bundles() == []
        assert debrief._last_acked_signature is None
        assert debrief._sha256_cache == {}

    # Verify stop() exits run() promptly and cleans startup .part files
    async def _noop_sync() -> int:
        return 0

    debrief.sync_once = _noop_sync  # type: ignore[method-assign]
    stale_run_part = tablet_root / "2026_Manor" / ".leftover.part"
    stale_run_part.parent.mkdir(parents=True, exist_ok=True)
    stale_run_part.write_bytes(b"leftover")
    run_task = asyncio.create_task(debrief.run())
    await asyncio.sleep(0.05)
    assert not stale_run_part.exists()
    debrief.stop()
    await asyncio.wait_for(run_task, timeout=2.0)


@pytest.mark.asyncio
async def test_debrief_sync_client_isolates_per_file_404(tmp_path: Path) -> None:
    good_bytes = b"GOOD-WPILOG"
    old_bytes = b"OLD-WPILOG"
    tmp_good = tmp_path / "good.wpilog"
    tmp_old = tmp_path / "old.wpilog"
    tmp_good.write_bytes(good_bytes)
    tmp_old.write_bytes(old_bytes)

    q20 = _make_manifest(
        "2026_Manor_Q20",
        match_number=20,
        display_name="Q20",
        match_dir="Q20",
        files=[
            BundleFileEntry(
                relative_path="robot/good.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename="good.wpilog",
                size_bytes=len(good_bytes),
                sha256=compute_file_sha256(tmp_good),
            ),
            BundleFileEntry(
                relative_path="limelight/missing.mp4",
                category="limelight_video",
                source_device="limelight-front",
                original_filename="missing.mp4",
                size_bytes=1234,
                sha256="a" * 64,
            ),
        ],
    )
    q19 = _make_manifest(
        "2026_Manor_Q19",
        match_number=19,
        display_name="Q19",
        match_dir="Q19",
        files=[
            BundleFileEntry(
                relative_path="robot/old.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename="old.wpilog",
                size_bytes=len(old_bytes),
                sha256=compute_file_sha256(tmp_old),
            )
        ],
    )

    acks: list[dict[str, Any]] = []
    heartbeats: list[dict[str, Any]] = []
    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> list[dict[str, Any]]:
        return [q20.model_dump(mode="json"), q19.model_dump(mode="json")]

    @api_app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
    def _file(bundle_id: str, rel_path: str) -> Response:
        if rel_path.endswith("missing.mp4"):
            return Response(status_code=404)
        if bundle_id == "2026_Manor_Q20":
            return Response(content=good_bytes, media_type="application/octet-stream")
        return Response(content=old_bytes, media_type="application/octet-stream")

    @api_app.post("/api/debrief/heartbeat")
    def _hb(payload: dict[str, Any]) -> dict[str, str]:
        heartbeats.append(payload)
        return {"status": "ok"}

    @api_app.post("/api/debrief/ack")
    def _ack(payload: dict[str, Any]) -> dict[str, str]:
        acks.append(payload)
        return {"status": "ok"}

    tablet_root = tmp_path / "tablet"
    debrief = DebriefSyncClient(
        device_id="tab-404",
        label="Tab 404",
        cart_url="http://cart",
        archive_root=tablet_root,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        pulled = await debrief.sync_once(http_client=api)

    assert pulled == 2  # good.wpilog + old.wpilog both pulled despite missing.mp4 404
    assert (tablet_root / "2026_Manor" / "Q20" / "robot" / "good.wpilog").is_file()
    assert (tablet_root / "2026_Manor" / "Q19" / "robot" / "old.wpilog").is_file()
    assert acks == []  # Did NOT falsely ack Q20 while missing.mp4 404'd
    assert any(
        hb["status"] == "syncing" and "partial sync" in hb["detail"] for hb in heartbeats
    )


@pytest.mark.asyncio
async def test_ds_log_pusher_stability_permission_isolation_persistence_and_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir()
    a_log = ds_dir / "a.dslog"
    b_log = ds_dir / "b.dslog"
    growing = ds_dir / "growing.dslog"
    a_log.write_bytes(b"AAA" * 100)
    b_log.write_bytes(b"BBB" * 100)
    growing.write_bytes(b"GROW1")

    uploaded: list[str] = []
    api_app = FastAPI()

    @api_app.get("/api/health")
    async def _health() -> dict[str, str]:
        return {"status": "ok"}

    @api_app.post("/api/ds/upload")
    async def _upload(request: Request) -> dict[str, str]:
        form = await request.form()
        f = form["file"]
        uploaded.append(str(getattr(f, "filename", "unknown")))
        return {"status": "ok"}

    default_state_file = tmp_path / "ds_state" / "ds-pusher-state.json"
    monkeypatch.setattr("tools.ds_log_pusher.default_ds_state_path", lambda: default_state_file)
    pusher = DsLogPusher(cart_url="http://cart", log_dir=ds_dir, max_age_hours=24.0, poll_interval=5.0)
    orig_open = builtins.open
    block_a = [True]

    def gated_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if block_a[0] and Path(file).name == "a.dslog" and "b" in mode:
            raise PermissionError("Simulated DS write lock on a.dslog")
        return orig_open(file, mode, *args, **kwargs)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        # Poll 1: records initial (size, mtime_ns) snapshots, returns 0
        assert await pusher.sync_once(http_client=api) == 0
        assert uploaded == []

        # Grow growing.dslog before Poll 2 so its snapshot changes; inject PermissionError on a.dslog
        growing.write_bytes(b"GROW1_MORE_BYTES")
        st_g = growing.stat()
        os.utime(growing, ns=(st_g.st_atime_ns, st_g.st_mtime_ns + 5_000_000))

        with monkeypatch.context() as mp:
            mp.setattr(builtins, "open", gated_open)
            pushed2 = await pusher.sync_once(http_client=api)
        assert pushed2 == 1
        assert uploaded == ["b.dslog"]  # b.dslog uploaded cleanly despite a.dslog PermissionError

        # Poll 3: a.dslog unlocked & growing.dslog now stable across Poll 2->3 -> both upload!
        block_a[0] = False
        pushed3 = await pusher.sync_once(http_client=api)
        assert pushed3 == 2
        assert set(uploaded) == {"a.dslog", "b.dslog", "growing.dslog"}

    # Restarted pusher with default state_path loads persisted keys outside ds_dir and pushes 0 across 2 polls
    assert not (ds_dir / ".mars_ds_pusher_state.json").exists()
    assert default_state_file.is_file()
    restarted = DsLogPusher(cart_url="http://cart", log_dir=ds_dir, max_age_hours=24.0)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        assert await restarted.sync_once(http_client=api) == 0
        assert await restarted.sync_once(http_client=api) == 0

    # Corrupt explicit state file is tolerated gracefully without crashing
    bad_state = tmp_path / "corrupt_state.json"
    bad_state.write_text("{not valid json", encoding="utf-8")
    tolerant = DsLogPusher(
        cart_url="http://cart", log_dir=ds_dir, state_path=bad_state, poll_interval=5.0
    )
    assert tolerant._pushed_keys == set()

    # stop() terminates run() promptly
    task = asyncio.create_task(tolerant.run())
    await asyncio.sleep(0.05)
    tolerant.stop()
    await asyncio.wait_for(task, timeout=2.0)


@pytest.mark.asyncio
async def test_upload_ds_log_validation_size_cap_dedup_and_to_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
    await ctrl.state.set_manual_match(event_code="Manor", match_type="Q", match_number=42)
    app = create_cart_app(cfg, start_workers=False, controller=ctrl)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("10.1.18.44", 55000)),
            base_url="http://cart",
        ) as api:
            # 1) Non-DS filename -> HTTP 400
            for bad_name in ("notes.txt", "bad.exe"):
                res_bad = await api.post(
                    "/api/ds/upload",
                    files={"file": (bad_name, b"not-a-ds-log", "application/octet-stream")},
                )
                assert res_bad.status_code == 400

            # 2) Oversized body (monkeypatch MAX_DS_LOG_BYTES = 1024, send 2048 bytes) -> HTTP 413 & zero .part left
            with monkeypatch.context() as mp:
                mp.setattr("cart_hub.app.MAX_DS_LOG_BYTES", 1024)
                res_big = await api.post(
                    "/api/ds/upload",
                    files={"file": ("too_big.dslog", b"Z" * 2048, "application/octet-stream")},
                )
                assert res_big.status_code == 413
                assert list(cfg.archive_dir.rglob("*.part")) == []
                assert list(cfg.archive_dir.rglob("too_big.dslog")) == []

                # 3) Forged/oversized Content-Length (> MAX_DS_LOG_BYTES + 65_536) fast-rejected by ASGI middleware
                res_hdr_big = await api.post(
                    "/api/ds/upload",
                    content=b"tiny",
                    headers={
                        "Content-Type": "multipart/form-data; boundary=x",
                        "Content-Length": str(1024 + 65_537),
                    },
                )
                assert res_hdr_big.status_code == 413

            # 4) Valid .dslog -> HTTP 200, file copy runs off event-loop thread, ds_logs_ingested == 1
            main_thread = threading.get_ident()
            copy_threads: list[int] = []
            import cart_hub.app as cart_app_mod

            orig_writer = cart_app_mod.StreamingAtomicWriter

            class SpyWriter(orig_writer):  # type: ignore[misc, valid-type]
                def write(self, data: bytes) -> None:
                    copy_threads.append(threading.get_ident())
                    super().write(data)

            monkeypatch.setattr("cart_hub.app.StreamingAtomicWriter", SpyWriter)
            ds_bytes = b"VALID-DSLOG-BYTES" * 16
            res_ok = await api.post(
                "/api/ds/upload",
                files={"file": ("2026_03_29 14_30_00.dslog", ds_bytes, "application/octet-stream")},
            )
            assert res_ok.status_code == 200
            body_ok = res_ok.json()
            assert body_ok["bundle_id"] == "2026_Manor_Q42"
            assert body_ok["display_name"] == "Q42"
            assert ctrl.state.ds_logs_ingested == 1
            assert copy_threads and all(tid != main_thread for tid in copy_threads)

            # 5) Duplicate re-upload from same client IP -> HTTP 200 deduplicated without re-ingesting
            res_dup = await api.post(
                "/api/ds/upload",
                files={"file": ("2026_03_29 14_30_00.dslog", ds_bytes, "application/octet-stream")},
            )
            assert res_dup.status_code == 200
            body_dup = res_dup.json()
            assert body_dup["status"] == "duplicate"
            assert body_dup["deduplicated"] is True
            assert body_dup["bundle_id"] is None
            assert ctrl.state.ds_logs_ingested == 1
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_debrief_devices_max_16_cap_and_stale_eviction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_now = [10_000.0]
    monkeypatch.setattr("cart_hub.state.time.monotonic", lambda: fake_now[0])

    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        for idx in range(1, 21):
            fake_now[0] += 1.0
            dev_id = f"dev-{idx:02d}"
            ctrl.state.update_debrief_device(
                device_id=dev_id,
                label=f"Debrief {idx}",
                ip=f"10.1.18.{100 + idx}",
                status="idle",
            )

        assert len(ctrl.state.debrief_devices) == 16
        for evicted in ("dev-01", "dev-02", "dev-03", "dev-04"):
            assert evicted not in ctrl.state.debrief_devices
            assert evicted not in ctrl.state.debrief_last_seen_mono
        for kept in range(5, 21):
            assert f"dev-{kept:02d}" in ctrl.state.debrief_devices

        # Age dev-05 beyond 3600s -> next build_live_status() evicts it from both dicts
        ctrl.state.debrief_last_seen_mono["dev-05"] = fake_now[0] - 3605.0
        live = await ctrl.state.build_live_status()
        assert "dev-05" not in ctrl.state.debrief_devices
        assert "dev-05" not in ctrl.state.debrief_last_seen_mono
        assert all(d.device_id != "dev-05" for d in live.debrief_devices)
    finally:
        await ctrl.ledger.close()
