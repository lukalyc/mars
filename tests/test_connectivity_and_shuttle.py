"""Tests for Cart-Pit connectivity, manual recheck, fast disconnect detection, and shuttle idle stability."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from fastapi.testclient import TestClient
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    ShuttleMarker,
    TransferLedger,
    compute_file_sha256,
)
from frc_match_core.models import utc_now
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.cart_discovery import CartDiscoveryWatcher
from pit_agent.config import PitConfig
from pit_agent.sync_engine import PitLiveStatus, PitSyncEngine
from zeroconf import ServiceStateChange


@pytest.mark.asyncio
async def test_cart_pit_recheck_and_reconnect_force_notify(tmp_path: Path) -> None:
    cfg = CartConfig(
        archive_dir=tmp_path / "archive",
        db_path=tmp_path / "cart.db",
        enable_mdns=True,
        ffmpeg_enabled=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    start_calls = 0
    stop_calls = 0

    async def fake_start() -> None:
        nonlocal start_calls
        start_calls += 1
        ctrl.mdns.registered = True

    async def fake_stop() -> None:
        nonlocal stop_calls
        stop_calls += 1
        ctrl.mdns.registered = False

    ctrl.mdns.start = fake_start  # type: ignore[method-assign]
    ctrl.mdns.stop = fake_stop  # type: ignore[method-assign]

    notify_forces: list[bool] = []
    orig_notify = ctrl.state.notify

    async def spy_notify(*, force: bool = False) -> None:
        notify_forces.append(force)
        await orig_notify(force=force)

    ctrl.state.notify = spy_notify  # type: ignore[method-assign]

    app = create_app(controller=ctrl, start_workers=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # First Pit poll: was_connected=False -> force=True
        resp = client.get("/api/bundles", params={"role": "pit"})
        assert resp.status_code == 200
        assert notify_forces[-1] is True

        # Immediate second Pit poll: was_connected=True -> force=False
        resp2 = client.get("/api/bundles", params={"role": "pit"})
        assert resp2.status_code == 200
        assert notify_forces[-1] is False

        # Manual recheck from kiosk restarts/starts mDNS and forces broadcast
        recheck_resp = client.post("/api/pit/recheck")
        assert recheck_resp.status_code == 200
        body = recheck_resp.json()
        assert body["pit_connected"] is True
        assert start_calls == 1
        assert notify_forces[-1] is True

        # Second recheck when already registered stops then starts mDNS cleanly
        recheck_resp2 = client.post("/api/pit/recheck")
        assert recheck_resp2.status_code == 200
        assert stop_calls == 1
        assert start_calls == 2


@pytest.mark.asyncio
async def test_cart_status_expiry_loop_notifies_on_pit_disconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = CartConfig(
        archive_dir=tmp_path / "archive",
        db_path=tmp_path / "cart.db",
        enable_mdns=False,
        ffmpeg_enabled=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    fake_now = 100.0
    monkeypatch.setattr("cart_hub.app.time.monotonic", lambda: fake_now)
    ctrl.state.pit_last_seen_mono = 95.0  # within 20s TTL -> initially connected

    notify_forces: list[bool] = []

    async def spy_notify(*, force: bool = False) -> None:
        notify_forces.append(force)

    ctrl.state.notify = spy_notify  # type: ignore[method-assign]

    sleep_calls = 0

    async def fake_sleep(_seconds: float) -> None:
        nonlocal sleep_calls, fake_now
        sleep_calls += 1
        if sleep_calls == 1:
            fake_now = 120.0  # >20s after 95.0 -> expires
            return
        raise asyncio.CancelledError

    monkeypatch.setattr("cart_hub.app.asyncio.sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await ctrl._status_expiry_loop()

    assert notify_forces == [True]


@pytest.mark.asyncio
async def test_cart_download_refreshes_pit_seen_during_large_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = CartConfig(
        archive_dir=tmp_path / "archive",
        db_path=tmp_path / "cart.db",
        enable_mdns=False,
        ffmpeg_enabled=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    bdir, _ = ctrl.store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXMAN",
        match_dir="Q1",
    )
    payload_bytes = b"a" * (2 * 1024 * 1024 + 10)
    payload_file = bdir / "big.bin"
    payload_file.write_bytes(payload_bytes)
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="big.bin",
            category="robot_log",
            source_device="roborio",
            original_filename="big.bin",
            size_bytes=len(payload_bytes),
            sha256=compute_file_sha256(payload_file),
            ingested_at=utc_now(),
        ),
    )

    mono_val = 100.0

    def fake_monotonic() -> float:
        nonlocal mono_val
        mono_val += 6.0
        return mono_val

    monkeypatch.setattr("cart_hub.app.time.monotonic", fake_monotonic)

    seen_calls = 0
    orig_mark = ctrl.state.mark_pit_seen

    def spy_mark(*, sync_completed: bool = False) -> None:
        nonlocal seen_calls
        seen_calls += 1
        orig_mark(sync_completed=sync_completed)

    ctrl.state.mark_pit_seen = spy_mark  # type: ignore[method-assign]

    app = create_app(controller=ctrl, start_workers=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        resp = client.get(
            f"/api/bundles/{ctrl.store.list_bundles()[0].bundle_id}/files/big.bin",
            params={"role": "pit"},
        )
        assert resp.status_code == 200
        assert len(resp.content) == 2 * 1024 * 1024 + 10
        assert seen_calls >= 2


@pytest.mark.asyncio
async def test_pit_sync_locks_are_independent(tmp_path: Path) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
    )
    store = BundleStore(cfg.archive_path)
    ledger = TransferLedger(tmp_path / "pit.db")
    await ledger.init()
    engine = PitSyncEngine(cfg, store, ledger, PitLiveStatus())
    assert engine._cart_sync_lock is not engine._shuttle_sync_lock


@pytest.mark.asyncio
async def test_cart_discovery_removal_eviction_and_disconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        team_number=118,
    )
    store = BundleStore(cfg.archive_path)
    ledger = TransferLedger(tmp_path / "pit.db")
    await ledger.init()
    engine = PitSyncEngine(cfg, store, ledger, PitLiveStatus())

    disconnected_cb = AsyncMock()
    watcher = CartDiscoveryWatcher(cfg, engine, on_cart_disconnected=disconnected_cb)

    # ServiceStateChange.Removed removes URLs associated with that service
    watcher._service_urls["Team118-CartHub._frc-carthub._tcp.local."] = ["http://10.1.18.251:8080"]
    watcher._discovered_urls.add("http://10.1.18.251:8080")
    await watcher._handle_change(
        None,  # type: ignore[arg-type]
        "_frc-carthub._tcp.local.",
        "Team118-CartHub._frc-carthub._tcp.local.",
        ServiceStateChange.Removed,
    )
    assert "http://10.1.18.251:8080" not in watcher._discovered_urls

    # Dead discovered URL is evicted after 3 failures and disconnect clears cart_url
    dead_url = "http://10.1.18.252:8080"
    watcher._discovered_urls.add(dead_url)
    engine.status.cart_connected = True
    engine.status.cart_url = "http://10.1.18.250:8080"

    async def always_unreachable(_client: httpx.AsyncClient, _url: str) -> bool:
        return False

    monkeypatch.setattr(watcher, "_probe_url", always_unreachable)

    for _ in range(3):
        await watcher.poll_once()

    assert dead_url not in watcher._discovered_urls
    assert engine.status.cart_connected is False
    assert engine.status.cart_url is None
    assert engine.status.cart_detail == "Waiting for Cart Ethernet"
    assert disconnected_cb.await_count == 1


@pytest.mark.asyncio
async def test_pit_manual_sync_endpoint_uses_discovery_and_handles_explicit_error(
    tmp_path: Path,
) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        cart_hub_url="http://127.0.0.1:59999",
    )
    ctrl = PitAgentController(cfg)
    await ctrl.initialize()

    poll_mock = AsyncMock(return_value=2)
    ctrl.cart_discovery.poll_once = poll_mock  # type: ignore[method-assign]

    async def fail_sync(_url: str, **_kwargs: object) -> int:
        raise httpx.ConnectError("connection refused")

    ctrl.sync_engine.sync_from_cart_http = fail_sync  # type: ignore[method-assign]
    ctrl.status.cart_connected = True
    ctrl.status.cart_url = "http://127.0.0.1:59999"

    app = create_pit_app(controller=ctrl, start_workers=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # Without explicit cart_url, always calls poll_once()
        r1 = client.post("/api/sync/cart", json={"cart_url": None})
        assert r1.status_code == 200
        assert r1.json() == {"pulled": 2}
        assert poll_mock.await_count == 1

        # With explicit unreachable cart_url, returns 503 and clears connected state
        r2 = client.post("/api/sync/cart", json={"cart_url": "http://127.0.0.1:59998"})
        assert r2.status_code == 503
        assert "Could not reach Cart Hub" in r2.json()["detail"]
        assert ctrl.status.cart_connected is False
        assert ctrl.status.cart_url is None


@pytest.mark.asyncio
async def test_shuttle_idle_rescan_does_not_flash_or_broadcast(tmp_path: Path) -> None:
    pit_archive = tmp_path / "pit_archive"
    shuttle_root = tmp_path / "shuttle"
    shuttle_root.mkdir(parents=True)
    marker = ShuttleMarker(label="FRC_SHUTTLE", team_number=118, shuttle_id="shuttle-1")
    (shuttle_root / ".frc-shuttle.json").write_text(marker.model_dump_json(), encoding="utf-8")

    # Populate shuttle with one bundle and one file
    s_store = BundleStore(shuttle_root)
    s_bdir, _ = s_store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXMAN",
        match_dir="Q1",
    )
    src_file = s_bdir / "log.wpilog"
    src_file.write_bytes(b"wpilog-data")
    from frc_match_core import BundleFileEntry

    entry = BundleFileEntry(
        relative_path="log.wpilog",
        original_filename="log.wpilog",
        category="robot_log",
        source_device="roborio",
        size_bytes=src_file.stat().st_size,
        sha256=compute_file_sha256(src_file),
    )
    s_store.record_file(s_bdir, entry)
    s_store.update_sync_state("2026_TXMAN__Q1", shuttle_ssd="complete")

    cfg = PitConfig(
        archive_root=str(pit_archive),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
    )
    store = BundleStore(cfg.archive_path)
    ledger = TransferLedger(tmp_path / "pit.db")
    await ledger.init()

    status_events: list[tuple[bool, bool]] = []

    async def on_status() -> None:
        status_events.append((engine.status.shuttle_syncing, engine.status.shuttle_safe_to_remove))

    engine = PitSyncEngine(cfg, store, ledger, PitLiveStatus(), on_status_change=on_status)

    # First scan copies the file
    pulled1 = await engine.sync_from_shuttle_dir(shuttle_root)
    assert pulled1 == 1
    assert engine.status.shuttle_connected is True
    assert engine.status.shuttle_safe_to_remove is True
    assert engine.status.shuttle_syncing is False
    assert len(status_events) >= 2

    # Second scan with no new files: zero broadcasts, no syncing/unsafe transitions
    status_events.clear()
    pulled2 = await engine.sync_from_shuttle_dir(shuttle_root)
    assert pulled2 == 0
    assert status_events == []
    assert engine.status.shuttle_syncing is False
    assert engine.status.shuttle_safe_to_remove is True
