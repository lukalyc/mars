"""Tests for DebriefSyncEngine: match-only filtering, two-phase sync, retention, eviction, and disconnect auto-open."""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from debrief_agent.config import DebriefConfig
from debrief_agent.launcher import open_video_browser
from debrief_agent.sync import DebriefSyncEngine
from fastapi import FastAPI, Request, Response
from frc_match_core import BundleFileEntry, MatchManifest, compute_file_sha256

LOOPBACK_CLIENT = ("127.0.0.1", 51111)


def _seed_bundle_file(
    store_dir: Path,
    store: Any,
    *,
    event_code: str,
    match_type: str | None,
    match_number: int | None,
    display_name: str,
    bundle_kind: str,
    rel_path: str,
    category: str,
    payload: bytes,
    created_at: datetime,
    match_dir: str | None = None,
    bundle_id: str | None = None,
) -> tuple[MatchManifest, Path]:
    bdir, _ = store.ensure_bundle(
        event_code=event_code,
        season_year=2026,
        match_type=match_type,
        match_number=match_number,
        display_name=display_name,
        match_dir=match_dir,
        bundle_id=bundle_id,
        bundle_kind=bundle_kind,
        drive_approval="local_only" if bundle_kind != "match" else "auto",
    )
    fp = bdir / rel_path
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(payload)
    manifest = store.record_file(
        bdir,
        BundleFileEntry(
            relative_path=rel_path,
            category=category,  # type: ignore[arg-type]
            source_device="test",
            original_filename=Path(rel_path).name,
            size_bytes=len(payload),
            sha256=compute_file_sha256(fp),
            captured_at=created_at,
            ingested_at=created_at,
        ),
        reset_downstream_sync=False,
    )
    manifest.created_at = created_at
    store.save_manifest(bdir, manifest)
    return manifest, fp


@pytest.mark.asyncio
async def test_cart_and_debrief_only_sync_real_matches_never_test_or_unsorted(tmp_path: Path) -> None:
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

    t0 = datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc)
    _seed_bundle_file(
        tmp_path,
        cart_ctrl.store,
        event_code="Manor",
        match_type="Q",
        match_number=42,
        display_name="Q42",
        bundle_kind="match",
        rel_path="video/q42.mp4",
        category="field_video",
        payload=b"REAL_MATCH_VIDEO" * 64,
        created_at=t0,
    )
    _seed_bundle_file(
        tmp_path,
        cart_ctrl.store,
        event_code="Manor",
        match_type=None,
        match_number=None,
        display_name="Test_20260401_141000",
        match_dir="Test_20260401_141000",
        bundle_id="2026_Manor_Test_20260401_141000",
        bundle_kind="test",
        rel_path="robot/test.wpilog",
        category="robot_log",
        payload=b"TEST_RUN_LOG" * 32,
        created_at=t0 + timedelta(minutes=10),
    )

    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_data"),
        data_dir=str(tmp_path / "debrief_state"),
        cart_url="http://cart",
        auto_configure_usb_nic=False,
    )
    engine = DebriefSyncEngine(debrief_cfg)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT),
            base_url="http://cart",
        ) as api:
            r = await api.get("/api/bundles", params={"role": "debrief"})
            assert r.status_code == 200
            assert r.headers.get("x-cart-active-event") == "2026_Manor"
            assert [b["bundle_id"] for b in r.json()] == ["2026_Manor_Q42"]

            pulled = await engine.sync_once(http_client=api)
            assert pulled == 1
            local_ids = [b.bundle_id for b in engine.store.list_bundles()]
            assert local_ids == ["2026_Manor_Q42"]
            # Cart LiveStatus should reflect reported disk metrics & agent version cleanly.
            dev = cart_ctrl.state.debrief_devices.get("debrief-1")
            assert dev is not None
            assert dev.status == "ready"
            assert dev.disk_free_bytes is not None and dev.disk_free_bytes > 0
            assert dev.agent_version is not None
    finally:
        await cart_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_two_phase_sync_acks_newest_before_backfilling_older_and_preserves_prior_events(
    tmp_path: Path,
) -> None:
    event_log: list[str] = []
    files: dict[str, bytes] = {
        "q10": b"OLDER_MATCH_BYTES" * 16,
        "q42": b"NEWEST_MATCH_BYTES" * 16,
    }
    now = datetime(2026, 4, 2, 16, 0, tzinfo=timezone.utc)

    def _entry(name: str, data: bytes) -> BundleFileEntry:
        return BundleFileEntry(
            relative_path=f"video/{name}.mp4",
            category="field_video",
            source_device="camera",
            original_filename=f"{name}.mp4",
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )

    m_old = MatchManifest(
        bundle_id="2026_Manor_Q10",
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=10,
        display_name="Q10",
        event_dir="2026_Manor",
        match_dir="Q10",
        created_at=now - timedelta(hours=1),
        updated_at=now - timedelta(hours=1),
        files=[_entry("q10", files["q10"])],
    )
    m_new = MatchManifest(
        bundle_id="2026_Manor_Q42",
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=42,
        display_name="Q42",
        event_dir="2026_Manor",
        match_dir="Q42",
        created_at=now,
        updated_at=now,
        files=[_entry("q42", files["q42"])],
    )
    cart_state: dict[str, Any] = {"active_event": "2026_Manor", "manifests": [m_old, m_new]}

    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> Response:
        import json

        return Response(
            content=json.dumps([m.model_dump(mode="json") for m in cart_state["manifests"]]),
            media_type="application/json",
            headers={"X-Cart-Active-Event": cart_state["active_event"]},
        )

    @api_app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
    def _file(bundle_id: str, rel_path: str) -> Response:
        event_log.append(f"get:{bundle_id}")
        key = "q42" if "Q42" in bundle_id else "q10"
        return Response(content=files[key], media_type="video/mp4")

    @api_app.post("/api/debrief/heartbeat")
    def _hb() -> dict[str, str]:
        return {"status": "ok"}

    @api_app.post("/api/debrief/ack")
    async def _ack(req: Request) -> dict[str, str]:
        body = await req.json()
        event_log.append(f"ack:{body['bundle_id']}")
        return {"status": "ok"}

    cfg = DebriefConfig(
        archive_root=str(tmp_path / "archive"),
        data_dir=str(tmp_path / "state"),
        cart_url="http://cart",
        auto_configure_usb_nic=False,
    )
    engine = DebriefSyncEngine(cfg)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        assert await engine.sync_once(http_client=api) == 2
        # Newest match Q42 MUST be downloaded AND acked BEFORE Q10 backfill begins!
        assert event_log == ["get:2026_Manor_Q42", "ack:2026_Manor_Q42", "get:2026_Manor_Q10"]

        # Switch Cart to Event 2 (`2026_TXHOU`) with empty list -> prior event `2026_Manor` MUST stay intact!
        cart_state["active_event"] = "2026_TXHOU"
        cart_state["manifests"] = []
        assert await engine.sync_once(http_client=api) == 0
        assert {b.bundle_id for b in engine.store.list_bundles()} == {
            "2026_Manor_Q10",
            "2026_Manor_Q42",
        }


@pytest.mark.asyncio
async def test_disk_budget_evicts_oldest_prior_event_first_and_skips_locked_files(
    tmp_path: Path,
) -> None:
    archive_root = tmp_path / "archive"
    cfg = DebriefConfig(
        archive_root=str(archive_root),
        data_dir=str(tmp_path / "state"),
        cart_url="http://cart",
        min_free_gb=20.0,
        auto_configure_usb_nic=False,
    )

    # Track virtual free space on a 256 GB drive cleanly
    gib = 1024**3
    disk_state = {"total": 256 * gib, "free": 21 * gib}

    def _disk_usage(_path: Path) -> tuple[int, int, int]:
        return disk_state["total"], disk_state["total"] - disk_state["free"], disk_state["free"]

    engine = DebriefSyncEngine(cfg, disk_usage_fn=_disk_usage)

    # Check floor calculation: 256 GB -> 20 GB floor; 128 GB -> 15 GB floor
    assert engine._effective_min_free_bytes(256 * gib) == 20 * gib
    assert engine._effective_min_free_bytes(119 * gib) == 15 * gib

    t0 = datetime(2026, 3, 15, 10, 0, tzinfo=timezone.utc)
    # Seed 2 bundles in prior event (`2026_Event1`): Q1 (locked in AdvantageScope) and Q2 (unlocked),
    # plus 1 bundle in active event (`2026_Event2`): Q5 (unlocked).
    _seed_bundle_file(
        tmp_path,
        engine.store,
        event_code="Event1",
        match_type="Q",
        match_number=1,
        display_name="Q1",
        bundle_kind="match",
        rel_path="robot/q1.wpilog",
        category="robot_log",
        payload=b"Q1_LOG" * 100,
        created_at=t0,
    )
    _seed_bundle_file(
        tmp_path,
        engine.store,
        event_code="Event1",
        match_type="Q",
        match_number=2,
        display_name="Q2",
        bundle_kind="match",
        rel_path="video/q2.mp4",
        category="field_video",
        payload=b"Q2_VIDEO" * 100,
        created_at=t0 + timedelta(minutes=15),
    )
    _seed_bundle_file(
        tmp_path,
        engine.store,
        event_code="Event2",
        match_type="Q",
        match_number=5,
        display_name="Q5",
        bundle_kind="match",
        rel_path="video/q5.mp4",
        category="field_video",
        payload=b"Q5_VIDEO" * 100,
        created_at=t0 + timedelta(days=14),
    )

    # Simulate incoming 2 GiB match Q10 on Cart (requires 20 + 2 = 22 GiB free; currently 21 GiB free).
    incoming_payload = b"INCOMING_Q10_VIDEO" * 64
    q10_manifest = MatchManifest(
        bundle_id="2026_Event2_Q10",
        event_code="Event2",
        season_year=2026,
        match_type="Q",
        match_number=10,
        display_name="Q10",
        event_dir="2026_Event2",
        match_dir="Q10",
        created_at=t0 + timedelta(days=14, hours=1),
        updated_at=t0 + timedelta(days=14, hours=1),
        files=[
            BundleFileEntry(
                relative_path="video/q10.mp4",
                category="field_video",
                source_device="cam",
                original_filename="q10.mp4",
                size_bytes=len(incoming_payload),
                sha256=hashlib.sha256(incoming_payload).hexdigest(),
            )
        ],
    )
    # Also simulate Cart still advertising Q2 from prior cycle so we prove evicted_bundle_ids prevents re-pull thrash.
    q2_manifest = engine.store.get_bundle("2026_Event1_Q2")[1]

    heartbeats: list[dict[str, Any]] = []
    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> Response:
        import json

        return Response(
            content=json.dumps([q10_manifest.model_dump(mode="json"), q2_manifest.model_dump(mode="json")]),
            media_type="application/json",
            headers={"X-Cart-Active-Event": "2026_Event2"},
        )

    @api_app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
    def _file(bundle_id: str, rel_path: str) -> Response:
        if bundle_id == "2026_Event1_Q2":
            raise AssertionError("Evicted bundle Q2 must NOT be re-downloaded!")
        return Response(content=incoming_payload, media_type="video/mp4")

    @api_app.post("/api/debrief/heartbeat")
    async def _hb(req: Request) -> dict[str, str]:
        heartbeats.append(await req.json())
        return {"status": "ok"}

    @api_app.post("/api/debrief/ack")
    def _ack() -> dict[str, str]:
        return {"status": "ok"}

    # Lock q1.wpilog inside Path.unlink and recover 2 GiB when an unlocked bundle is evicted.
    real_unlink = Path.unlink
    locked_name = "q1.wpilog"

    def _guarded_unlink(self_path: Path, missing_ok: bool = False) -> None:
        if self_path.name == locked_name:
            raise PermissionError("Locked by AdvantageScope")
        real_unlink(self_path, missing_ok=missing_ok)

    real_remove = engine._remove_bundle_strict

    def _counting_remove(bdir: Path, bid: str) -> bool:
        ok = real_remove(bdir, bid)
        if ok:
            disk_state["free"] += 2 * gib
        return ok

    orig_unlink = Path.unlink
    try:
        Path.unlink = _guarded_unlink  # type: ignore[method-assign]
        engine._remove_bundle_strict = _counting_remove  # type: ignore[method-assign]

        # Need 2 GiB free headroom -> must skip locked Q1, evict unlocked Q2 from prior Event1 (NOT Q5 from Event2!)
        ok, _f, _t = await engine._ensure_space_for_bytes(
            2 * gib,
            protected_bundle_ids={"2026_Event2_Q10"},
            cart_active_event="2026_Event2",
        )
        assert ok is True
        remaining_ids = {b.bundle_id for b in engine.store.list_bundles()}
        assert remaining_ids == {"2026_Event1_Q1", "2026_Event2_Q5"}
        assert "2026_Event1_Q2" in engine._evicted_bundle_ids
        assert engine.evicted_count == 1

        # Next sync pulls Q10 cleanly without re-pulling evicted Q2
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
        ) as api:
            assert await engine.sync_once(http_client=api) == 1
            assert engine.store.get_bundle("2026_Event2_Q10") is not None

        # Finally verify low-disk error when no evictable bundles remain
        disk_state["free"] = 5 * gib
        q11_manifest = q10_manifest.model_copy(
            update={
                "bundle_id": "2026_Event2_Q11",
                "match_number": 11,
                "display_name": "Q11",
                "match_dir": "Q11",
                "created_at": t0 + timedelta(days=14, hours=2),
                "updated_at": t0 + timedelta(days=14, hours=2),
            }
        )
        for b in list(engine.store.list_bundles()):
            if b.bundle_id != "2026_Event1_Q1":
                engine.store.delete_bundle(b.bundle_id)
        ok2, _f2, _t2 = await engine._ensure_space_for_bytes(
            2 * gib,
            protected_bundle_ids={"2026_Event2_Q11"},
            cart_active_event="2026_Event2",
        )
        assert ok2 is False

        @api_app.get("/api/bundles")
        def _bundles_low() -> Response:
            import json

            return Response(
                content=json.dumps([q11_manifest.model_dump(mode="json")]),
                media_type="application/json",
                headers={"X-Cart-Active-Event": "2026_Event2"},
            )

        # Mount fresh low-space route in second client
        low_app = FastAPI()
        low_app.add_api_route("/api/bundles", _bundles_low, methods=["GET"])
        low_app.add_api_route("/api/debrief/heartbeat", _hb, methods=["POST"])
        heartbeats.clear()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=low_app), base_url="http://cart"
        ) as low_api:
            assert await engine.sync_once(http_client=low_api) == 0
        assert engine.link_state == "error"
        assert heartbeats and heartbeats[-1]["status"] == "error"
        assert "Low disk space" in heartbeats[-1]["detail"]
    finally:
        Path.unlink = orig_unlink  # type: ignore[method-assign]


@pytest.mark.asyncio
async def test_disconnect_auto_open_state_machine_and_root_url_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": 100.0}
    opened_urls: list[str] = []
    nic_heals: list[tuple[str, int]] = []
    cart_online = {"up": False}

    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> Response:
        if not cart_online["up"]:
            raise httpx.ConnectError("Cart unplugged")
        return Response(content="[]", media_type="application/json", headers={"X-Cart-Active-Event": "2026_Manor"})

    @api_app.post("/api/debrief/heartbeat")
    def _hb() -> dict[str, str]:
        return {"status": "ok"}

    cfg = DebriefConfig(
        archive_root=str(tmp_path / "archive"),
        data_dir=str(tmp_path / "state"),
        cart_url="http://cart",
        player_host="127.0.0.1",
        player_port=8095,
        auto_open_on_disconnect=True,
        min_dock_seconds_for_auto_open=3.0,
        disconnect_probe_threshold=2,
        auto_open_cooldown_seconds=15.0,
        auto_configure_usb_nic=True,
    )
    engine = DebriefSyncEngine(
        cfg,
        open_browser_fn=lambda url: opened_urls.append(url) or True,
        nic_heal_fn=lambda ip, pfx: nic_heals.append((ip, pfx)) or False,
        monotonic_fn=lambda: clock["now"],
    )

    class _SwitchTransport(httpx.AsyncBaseTransport):
        def __init__(self, inner: httpx.ASGITransport) -> None:
            self.inner = inner

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if not cart_online["up"]:
                raise httpx.ConnectError("Unplugged", request=request)
            return await self.inner.handle_async_request(request)

    async with httpx.AsyncClient(
        transport=_SwitchTransport(httpx.ASGITransport(app=api_app)), base_url="http://cart"
    ) as api:
        # 1. Cold boot offline: 5 unreachable polls MUST NEVER open the browser
        for step in range(5):
            clock["now"] += 6.0
            await engine.sync_once(http_client=api)
        assert opened_urls == []
        assert len(nic_heals) == 5

        # 2. Brief flaky connection (< 3s dock) -> unplug MUST NOT trigger auto-open
        cart_online["up"] = True
        clock["now"] += 2.0
        await engine.sync_once(http_client=api)
        cart_online["up"] = False
        clock["now"] += 1.0  # docked for only 1s (< 3s min)
        await engine.sync_once(http_client=api)
        await engine.sync_once(http_client=api)
        assert opened_urls == []

        # 3. Genuine dock (>= 3s) then unplug (2 consecutive probes) -> auto-opens root `/` URL ONLY
        cart_online["up"] = True
        clock["now"] += 2.0
        await engine.sync_once(http_client=api)
        clock["now"] += 5.0
        await engine.sync_once(http_client=api)

        cart_online["up"] = False
        await engine.sync_once(http_client=api)  # probe 1: no trigger yet
        assert opened_urls == []
        await engine.sync_once(http_client=api)  # probe 2: triggers root browser open
        assert opened_urls == ["http://127.0.0.1:8095/"]

    # Verify Session 0 / Windows launcher strips any query/path down to `/` app mode and uses user-data-dir.
    fake_exe = tmp_path / "msedge.exe"
    fake_exe.write_bytes(b"MZ")
    launched_cmds: list[tuple[Path, list[str], Path | None]] = []
    monkeypatch.setattr(
        "debrief_agent.launcher.launch_detached_gui",
        lambda exe, args, cwd=None: launched_cmds.append((exe, args, cwd)) or True,
    )
    ok = open_video_browser(
        "http://127.0.0.1:8095/match/Q42?auto=1",
        configured_exe=str(fake_exe),
        user_data_dir=tmp_path / "profile",
    )
    assert ok is True
    assert len(launched_cmds) == 1
    _exe, args, _cwd = launched_cmds[0]
    assert "--app=http://127.0.0.1:8095/" in args
    assert any(a.startswith("--user-data-dir=") for a in args)
    assert os.fspath(tmp_path / "profile") in " ".join(args)


@pytest.mark.asyncio
async def test_cart_edits_debrief_role_and_include_test_runs_from_non_loopback_ip(
    tmp_path: Path,
) -> None:
    from cart_hub.app import CartHubController
    from cart_hub.app import create_app as create_cart_app
    from cart_hub.config import CartConfig
    from frc_match_core import BundleEditOp

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        log_dir=str(tmp_path / "cart_logs"),
        enable_mdns=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()
    try:
        cart_app = create_cart_app(cart_cfg, controller=cart_ctrl, start_workers=False)

        # Seed a real match, a test run, a staging op, an unsorted op, and a match edit op
        _seed_bundle_file(
            tmp_path,
            cart_ctrl.store,
            event_code="Manor",
            match_type="Q",
            match_number=10,
            display_name="Q10",
            bundle_kind="match",
            rel_path="video/q10.mp4",
            category="field_video",
            payload=b"Q10_VIDEO" * 32,
            created_at=datetime(2026, 4, 2, 12, 0, tzinfo=timezone.utc),
        )
        _seed_bundle_file(
            tmp_path,
            cart_ctrl.store,
            event_code="Manor",
            match_type=None,
            match_number=None,
            display_name="Test_120000",
            bundle_kind="test",
            rel_path="robot/test.wpilog",
            category="robot_log",
            payload=b"TEST_LOG" * 32,
            created_at=datetime(2026, 4, 2, 12, 5, tzinfo=timezone.utc),
        )
        await cart_ctrl.ledger.record_edit(
            BundleEditOp(
                op_id="op-match-del",
                origin="cart",
                op_type="delete_bundle",
                src_bundle_id="2026_Manor_Q9",
            )
        )
        await cart_ctrl.ledger.record_edit(
            BundleEditOp(
                op_id="op-staging",
                origin="cart",
                op_type="move_file",
                src_bundle_id="_STAGING_INBOX",
                src_relative_path="robot/a.wpilog",
                target_bundle_id="2026_Manor_Q10",
            )
        )
        await cart_ctrl.ledger.record_edit(
            BundleEditOp(
                op_id="op-unsorted",
                origin="cart",
                op_type="delete_bundle",
                src_bundle_id="_UNSORTED_2026_Manor",
            )
        )

        # Simulate real ThinkPad X12 client IP (10.1.18.245) — NOT loopback!
        remote_transport = httpx.ASGITransport(app=cart_app, client=("10.1.18.245", 52000))
        async with httpx.AsyncClient(transport=remote_transport, base_url="http://cart") as api:
            # No-role GET /api/edits MUST remain 403 for non-loopback clients
            assert (await api.get("/api/edits")).status_code == 403

            # role=debrief GET /api/edits returns 200 and excludes staging/unsorted ops
            debrief_edits = await api.get("/api/edits", params={"role": "debrief", "limit": 500})
            assert debrief_edits.status_code == 200
            op_ids = [item["op_id"] for item in debrief_edits.json()]
            assert op_ids == ["op-match-del"]

            # Default role=debrief excludes test runs
            b_default = await api.get("/api/bundles", params={"role": "debrief"})
            assert b_default.status_code == 200
            assert {b["bundle_id"] for b in b_default.json()} == {"2026_Manor_Q10"}

            # Opt-in include_test_runs=1 exposes test runs (still excludes staged/unsorted)
            b_with_test = await api.get(
                "/api/bundles", params={"role": "debrief", "include_test_runs": "1"}
            )
            assert b_with_test.status_code == 200
            kinds = {b["bundle_kind"] for b in b_with_test.json()}
            assert kinds == {"match", "test"}

            # touch_debrief_seen refreshes keepalive during active stream without clobbering status
            cart_ctrl.state.update_debrief_device(
                device_id="debrief-1",
                label="Debrief 1",
                ip="10.1.18.245",
                status="syncing",
                detail="Pulling Q10",
            )
            cart_ctrl.state.debrief_last_seen_mono["debrief-1"] -= 10.0
            prev_seen = cart_ctrl.state.debrief_last_seen_mono["debrief-1"]
            dl = await api.get(
                "/api/bundles/2026_Manor_Q10/files/video/q10.mp4",
                params={"role": "debrief", "device_id": "debrief-1"},
            )
            assert dl.status_code == 200
            assert cart_ctrl.state.debrief_last_seen_mono["debrief-1"] > prev_seen
            assert cart_ctrl.state.debrief_devices["debrief-1"].status == "syncing"
    finally:
        await cart_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_applied_edits_persisted_empty_cart_prune_guard_and_streaming_heartbeats(
    tmp_path: Path,
) -> None:
    import json

    archive_root = tmp_path / "archive"
    data_dir = tmp_path / "state"
    cfg = DebriefConfig(
        archive_root=str(archive_root),
        data_dir=str(data_dir),
        cart_url="http://cart",
        auto_configure_usb_nic=False,
    )

    payload = b"VIDEO_CHUNK_DATA_" * 1024
    digest = hashlib.sha256(payload).hexdigest()
    now = datetime(2026, 4, 2, 16, 0, tzinfo=timezone.utc)
    m_q1 = MatchManifest(
        bundle_id="2026_Manor_Q1",
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_Manor",
        match_dir="Q1",
        created_at=now,
        updated_at=now,
        files=[
            BundleFileEntry(
                relative_path="video/q1.mp4",
                category="field_video",
                source_device="camera",
                original_filename="q1.mp4",
                size_bytes=len(payload),
                sha256=digest,
            )
        ],
    )

    clock = {"now": 100.0}
    heartbeats: list[dict[str, Any]] = []
    state: dict[str, Any] = {
        "manifests": [m_q1],
        "edits": [
            {
                "op_id": "old-del-q1",
                "origin": "cart",
                "op_type": "delete_bundle",
                "src_bundle_id": "2026_Manor_Q1",
            }
        ],
        "ack_status": 500,
    }

    class _SlowChunkStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            mid = len(payload) // 2
            yield payload[:mid]
            clock["now"] += 5.0  # Exceeds 4s heartbeat cadence
            yield payload[mid:]

    api_app = FastAPI()

    @api_app.get("/api/bundles")
    def _bundles() -> Response:
        return Response(
            content=json.dumps([m.model_dump(mode="json") for m in state["manifests"]]),
            media_type="application/json",
            headers={"X-Cart-Active-Event": "2026_Manor"},
        )

    @api_app.get("/api/edits")
    def _edits(role: str | None = None) -> list[dict[str, Any]]:
        assert role == "debrief"
        return state["edits"]

    @api_app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
    def _file(bundle_id: str, rel_path: str, device_id: str | None = None) -> Response:
        from fastapi.responses import StreamingResponse

        assert device_id == "debrief-1"
        return StreamingResponse(_SlowChunkStream(), media_type="video/mp4")

    @api_app.post("/api/debrief/heartbeat")
    async def _hb(req: Request) -> dict[str, str]:
        heartbeats.append(await req.json())
        return {"status": "ok"}

    @api_app.post("/api/debrief/ack")
    async def _ack() -> Response:
        return Response(status_code=state["ack_status"], content=b"{}", media_type="application/json")

    engine1 = DebriefSyncEngine(cfg, monotonic_fn=lambda: clock["now"])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://cart"
    ) as api:
        # First sync records old-del-q1 to applied_edits.json, pulls Q1, sends mid-stream heartbeat,
        # and fails cleanly when /api/debrief/ack returns 500 (does NOT advance _last_acked_signature).
        pulled = await engine1.sync_once(http_client=api)
        assert pulled == 1
        assert cfg.edits_state_path.is_file()
        assert engine1._last_acked_signature is None
        assert engine1.link_state == "error"
        assert len([h for h in heartbeats if h["status"] == "syncing"]) >= 2

        # Re-seed Q1 locally and instantiate a brand new engine (simulating service restart).
        # Because old-del-q1 was persisted in applied_edits.json, restart MUST NOT delete Q1!
        engine2 = DebriefSyncEngine(cfg, monotonic_fn=lambda: clock["now"])
        assert "old-del-q1" in engine2._applied_edit_ids
        state["ack_status"] = 200
        await engine2.sync_once(http_client=api)
        assert engine2.store.get_bundle("2026_Manor_Q1") is not None
        assert engine2._last_acked_signature is not None

        # Empty Cart response for the same active event MUST NOT wipe local matches
        state["manifests"] = []
        await engine2.sync_once(http_client=api)
        assert engine2.store.get_bundle("2026_Manor_Q1") is not None


@pytest.mark.asyncio
async def test_remove_bundle_strict_reconciles_manifest_on_partial_lock_and_handles_readerror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = DebriefConfig(
        archive_root=str(tmp_path / "archive"),
        data_dir=str(tmp_path / "state"),
        cart_url="http://cart",
        auto_configure_usb_nic=False,
    )
    engine = DebriefSyncEngine(cfg)
    _, bdir = _seed_bundle_file(
        tmp_path,
        engine.store,
        event_code="Manor",
        match_type="Q",
        match_number=5,
        display_name="Q5",
        bundle_kind="match",
        rel_path="robot/q5.wpilog",
        category="robot_log",
        payload=b"LOG_BYTES",
        created_at=datetime(2026, 4, 2, 16, 0, tzinfo=timezone.utc),
    )
    bdir = engine.store.bundle_path("2026_Manor", "Q5")
    vid_entry = BundleFileEntry(
        relative_path="video/q5.mp4",
        category="field_video",
        source_device="camera",
        original_filename="q5.mp4",
        size_bytes=9,
        sha256=hashlib.sha256(b"VID_BYTES").hexdigest(),
    )
    vid_path = bdir / "video" / "q5.mp4"
    vid_path.parent.mkdir(parents=True, exist_ok=True)
    vid_path.write_bytes(b"VID_BYTES")
    engine.store.record_file(bdir, vid_entry)

    orig_unlink = Path.unlink

    def _fail_on_video(self: Path, missing_ok: bool = False) -> None:
        if self.name == "q5.mp4":
            raise PermissionError("locked by player")
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _fail_on_video)
    assert engine._remove_bundle_strict(bdir, "2026_Manor_Q5") is False
    loaded = engine.store.load_manifest(bdir)
    assert loaded is not None
    # Deleted log must be removed from manifest.json while locked video remains listed
    assert [f.relative_path for f in loaded.files] == ["video/q5.mp4"]

    # ReadError during sync_once must route through _handle_disconnect
    disconnects = 0
    orig_disc = engine._handle_disconnect

    async def _count_disc() -> None:
        nonlocal disconnects
        disconnects += 1
        await orig_disc()

    engine._handle_disconnect = _count_disc  # type: ignore[method-assign]

    class _ReadErrorTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ReadError("ethernet yanked")

    async with httpx.AsyncClient(transport=_ReadErrorTransport(), base_url="http://cart") as api:
        await engine.sync_once(http_client=api)
    assert disconnects == 1
    assert engine.link_state == "undocked"

