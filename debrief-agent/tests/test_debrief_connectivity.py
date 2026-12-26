"""Tests for fast Debrief <-> Cart plug/unplug detection, NIC link-up sensing, and keepalives."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from debrief_agent import network
from debrief_agent.config import DebriefConfig
from debrief_agent.sync import DebriefSyncEngine
from frc_match_core import BundleFileEntry, compute_file_sha256
from frc_match_core.models import utc_now


@pytest.mark.asyncio
async def test_debrief_idle_dock_does_not_flicker_to_syncing(tmp_path: Path) -> None:
    """When already up to date, subsequent polls stay docked_ready without flashing docked_syncing."""
    cart_cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cart_cfg)
    app = create_app(cart_cfg, start_workers=False, controller=ctrl)
    await ctrl.initialize()

    _, manifest = await ctrl.state.set_manual_match(event_code="TXHOU", match_type="Q", match_number=12)
    bdir, _ = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=manifest.season_year,
        match_type="Q",
        match_number=12,
        display_name="Q12",
    )
    log_path = bdir / "robot" / "match_q12.wpilog"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(b"WPILOG_DATA_Q12")
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="robot/match_q12.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename="match_q12.wpilog",
            size_bytes=log_path.stat().st_size,
            sha256=compute_file_sha256(log_path),
            ingested_at=utc_now(),
        ),
    )

    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=False,
        auto_open_on_disconnect=False,
    )
    states_seen: list[str] = []
    engine = DebriefSyncEngine(debrief_cfg)
    engine._on_state_changed = lambda: states_seen.append(engine.link_state)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        # First poll downloads the file -> transitions to docked_syncing -> docked_ready.
        pulled = await engine.sync_once(http_client=client)
        assert pulled == 1
        assert engine.link_state == "docked_ready"
        assert "docked_syncing" in states_seen

        # Second poll with no missing files MUST NOT flash back to docked_syncing.
        states_seen.clear()
        pulled_again = await engine.sync_once(http_client=client)
        assert pulled_again == 0
        assert engine.link_state == "docked_ready"
        assert "docked_syncing" not in states_seen


@pytest.mark.asyncio
async def test_debrief_sends_device_id_and_immediate_heartbeat_on_connect(tmp_path: Path) -> None:
    """First connect sends device_id on /api/bundles and /api/edits plus immediate heartbeat."""
    seen_calls: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_calls.append(
            (request.method, request.url.path, request.url.params.get("device_id"))
        )
        if request.url.path == "/api/bundles":
            return httpx.Response(200, json=[], headers={"x-cart-active-event": "2026_TXHOU"})
        if request.url.path == "/api/edits":
            return httpx.Response(200, json=[])
        if request.url.path == "/api/debrief/heartbeat":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        device_id="debrief-3",
        label="Debrief 3",
        auto_configure_usb_nic=False,
        auto_open_on_disconnect=False,
    )
    engine = DebriefSyncEngine(debrief_cfg)
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        await engine.sync_once(http_client=client)

    assert ("GET", "/api/bundles", "debrief-3") in seen_calls
    assert ("GET", "/api/edits", "debrief-3") in seen_calls
    # Initial connect heartbeat happens immediately before /api/edits reconciliation.
    hb_idx = next(i for i, c in enumerate(seen_calls) if c[1] == "/api/debrief/heartbeat")
    edits_idx = next(i for i, c in enumerate(seen_calls) if c[1] == "/api/edits")
    assert hb_idx < edits_idx


@pytest.mark.asyncio
async def test_debrief_keepalive_heartbeat_raises_on_disconnect_and_triggers_nic_flag(
    tmp_path: Path,
) -> None:
    """Keepalive heartbeat errors surface as disconnects and NIC heal sets fast-reconnect flag."""
    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=True,
        auto_open_on_disconnect=False,
    )
    engine = DebriefSyncEngine(debrief_cfg, nic_heal_fn=lambda _ip, _plen: True)

    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cable unplugged", request=request)

    transport = httpx.MockTransport(fail_handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        with pytest.raises(httpx.ConnectError):
            await engine._send_heartbeat(
                client, status="idle", detail="check", raise_on_transport_error=True
            )
        await engine.sync_once(http_client=client)

    assert engine.link_state == "undocked"
    assert engine._nic_just_configured is True


@pytest.mark.asyncio
async def test_debrief_estimate_missing_bytes_sends_periodic_keepalives(tmp_path: Path) -> None:
    """Slow local SHA-256 verification emits keepalives so Cart never marks tablet unplugged."""
    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=False,
    )
    clock = [10.0]

    def _tick_mono() -> float:
        clock[0] += 3.0
        return clock[0]

    engine = DebriefSyncEngine(debrief_cfg, monotonic_fn=_tick_mono)
    bdir, manifest = engine.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=5,
        display_name="Q5",
    )
    entries: list[BundleFileEntry] = []
    for idx in range(3):
        rel = f"video/clip_{idx}.mp4"
        fp = bdir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(f"PAYLOAD_{idx}".encode())
        entries.append(
            BundleFileEntry(
                relative_path=rel,
                category="field_video",
                source_device="field",
                original_filename=f"clip_{idx}.mp4",
                size_bytes=fp.stat().st_size,
                sha256=compute_file_sha256(fp),
                ingested_at=utc_now(),
            )
        )

    keepalives = 0

    async def _hb() -> None:
        nonlocal keepalives
        keepalives += 1

    missing = await engine._estimate_missing_bytes(manifest, entries, heartbeat_cb=_hb)
    assert missing == 0
    assert keepalives >= 2


def test_network_retriggers_ps_when_up_interface_index_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newly linked Ethernet dongle triggers NIC auto-config before IPv4 changes from APIPA."""
    network._reset_nic_cache()
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    monkeypatch.setattr(network, "_current_ipv4_snapshot", lambda: frozenset({"169.254.10.2"}))
    if_state = [frozenset()]
    monkeypatch.setattr(network, "_windows_up_if_indices", lambda: if_state[0])

    calls: list[Any] = []

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="NOCHANGE\n", stderr="")

    monkeypatch.setattr(network.subprocess, "run", _fake_run)

    # Initial probe runs once with no wired interface up.
    assert network.ensure_usb_ethernet_static_ip("10.1.18.245") is False
    assert len(calls) == 1

    # Same IPv4 + same interface set -> cached, skips PowerShell.
    assert network.ensure_usb_ethernet_static_ip("10.1.18.245") is False
    assert len(calls) == 1

    # New USB Ethernet dongle comes Up (index 17) while IPv4 hasn't changed yet -> triggers immediately!
    if_state[0] = frozenset({17})
    assert network.ensure_usb_ethernet_static_ip("10.1.18.245") is False
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_debrief_new_bundle_hash_keepalive_never_reports_ready(tmp_path: Path) -> None:
    """While docked_ready from Q1, slow hashing of a newly arrived Q2 MUST send idle, not ready."""
    import json as _json

    statuses: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/debrief/heartbeat":
            body = _json.loads(request.content.decode())
            statuses.append((body["status"], body.get("synced_bundle_id")))
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    clock = [0.0]

    def _tick_mono() -> float:
        clock[0] += 3.0
        return clock[0]

    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=False,
        auto_open_on_disconnect=False,
    )
    engine = DebriefSyncEngine(debrief_cfg, monotonic_fn=_tick_mono)
    engine.link_state = "docked_ready"
    engine.last_synced_bundle_id = "2026_TXHOU_Q1"

    bdir, manifest_q2 = engine.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=2,
        display_name="Q2",
    )
    fp = bdir / "video" / "field.mp4"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(b"NEW_Q2_VIDEO")
    entry_q2 = BundleFileEntry(
        relative_path="video/field.mp4",
        category="field_video",
        source_device="field",
        original_filename="field.mp4",
        size_bytes=fp.stat().st_size,
        sha256="0" * 64,  # mismatch -> triggers download after hash check
        ingested_at=utc_now(),
    )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        # Stub out space check + stream by invoking _sync_single_bundle with a local-only check:
        # returning missing_bytes > 0 triggers keepalive before download.
        await engine._sync_single_bundle(
            client,
            manifest_q2,
            [entry_q2],
            protected_bundle_ids={manifest_q2.bundle_id},
            cart_active_event="2026_TXHOU",
            is_latest_phase=True,
        )

    assert statuses
    assert all(st != "ready" for st, _ in statuses), f"Unexpected ready heartbeat: {statuses}"
    assert statuses[0] == ("idle", manifest_q2.bundle_id)


@pytest.mark.asyncio
async def test_debrief_disconnect_clears_sticky_error(tmp_path: Path) -> None:
    """Unplugging from Cart Hub clears any sticky error and fires the state-changed callback."""
    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=False,
        auto_open_on_disconnect=False,
    )
    engine = DebriefSyncEngine(debrief_cfg)
    engine.link_state = "error"
    engine.last_error = "Cart HTTP 500: /api/bundles"

    callbacks: list[tuple[str, str | None]] = []
    engine._on_state_changed = lambda: callbacks.append((engine.link_state, engine.last_error))

    await engine._handle_disconnect()

    assert engine.link_state == "undocked"
    assert engine.last_error is None
    assert callbacks == [("undocked", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("exc_cls", [httpx.ConnectError, httpx.ReadError])
async def test_debrief_sync_once_disconnect_clears_http_error(
    tmp_path: Path, exc_cls: type[httpx.TransportError]
) -> None:
    """HTTP 500 sets sticky error; subsequent transport disconnect clears it and emits callback."""
    should_disconnect = False

    def handler(request: httpx.Request) -> httpx.Response:
        if should_disconnect:
            raise exc_cls("connection lost", request=request)
        if request.url.path == "/api/bundles":
            return httpx.Response(500, json={"detail": "boom"})
        return httpx.Response(404)

    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=False,
        auto_open_on_disconnect=False,
    )
    engine = DebriefSyncEngine(debrief_cfg)
    callbacks: list[tuple[str, str | None]] = []
    engine._on_state_changed = lambda: callbacks.append((engine.link_state, engine.last_error))

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        await engine.sync_once(http_client=client)
        assert engine.link_state == "error"
        assert engine.last_error is not None
        assert engine.last_error == "Cart HTTP 500: /api/bundles"
        assert callbacks == [("error", "Cart HTTP 500: /api/bundles")]

        callbacks.clear()
        should_disconnect = True
        await engine.sync_once(http_client=client)

    assert engine.link_state == "undocked"
    assert engine.last_error is None
    assert callbacks == [("undocked", None)]


@pytest.mark.asyncio
async def test_debrief_disconnect_clears_stale_error_when_already_undocked(tmp_path: Path) -> None:
    """A stale last_error is cleared and emits callback even if link_state is already undocked."""
    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=False,
        auto_open_on_disconnect=False,
    )
    engine = DebriefSyncEngine(debrief_cfg)
    engine.link_state = "undocked"
    engine.last_error = "Cart HTTP 500: /api/bundles"

    callbacks: list[tuple[str, str | None]] = []
    engine._on_state_changed = lambda: callbacks.append((engine.link_state, engine.last_error))

    await engine._handle_disconnect()

    assert engine.link_state == "undocked"
    assert engine.last_error is None
    assert callbacks == [("undocked", None)]


@pytest.mark.asyncio
async def test_debrief_all_evicted_redock_sets_last_error_after_disconnect(tmp_path: Path) -> None:
    """Re-docking with all bundles evicted sets a non-None last_error after prior disconnect."""
    import json as _json

    from frc_match_core import BundleStore

    cart_store = BundleStore(tmp_path / "cart_archive")
    _bdir, manifest = cart_store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=9,
        display_name="Q9",
    )

    disconnected = True
    heartbeats: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if disconnected:
            raise httpx.ConnectError("cable unplugged", request=request)
        if request.url.path == "/api/bundles":
            return httpx.Response(
                200,
                json=[manifest.model_dump(mode="json")],
                headers={"x-cart-active-event": manifest.event_dir},
            )
        if request.url.path == "/api/edits":
            return httpx.Response(200, json=[])
        if request.url.path == "/api/debrief/heartbeat":
            heartbeats.append(_json.loads(request.content.decode()))
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    debrief_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_archive"),
        data_dir=str(tmp_path / "debrief_data"),
        cart_url="http://cart.local",
        auto_configure_usb_nic=False,
        auto_open_on_disconnect=False,
    )
    engine = DebriefSyncEngine(debrief_cfg)
    engine.link_state = "error"
    engine.last_error = "Cart HTTP 500: /api/bundles"
    engine._evicted_bundle_ids.add(manifest.bundle_id)
    engine.evicted_count = 1

    callbacks: list[tuple[str, str | None]] = []
    engine._on_state_changed = lambda: callbacks.append((engine.link_state, engine.last_error))

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
        await engine.sync_once(http_client=client)
        assert engine.link_state == "undocked"
        assert engine.last_error is None

        callbacks.clear()
        disconnected = False
        pulled = await engine.sync_once(http_client=client)

    assert pulled == 0
    assert engine.link_state == "error"
    assert engine.last_error == "Low disk space on debrief laptop"
    assert callbacks == [("error", "Low disk space on debrief laptop")]
    assert heartbeats
    assert heartbeats[-1]["status"] == "error"
    assert heartbeats[-1]["detail"] == "Low disk space on debrief laptop"
    assert heartbeats[-1]["synced_bundle_id"] == manifest.bundle_id
