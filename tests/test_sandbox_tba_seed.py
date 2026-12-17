"""Tests for TBA competition sandbox seeding and Pit sync timestamp preservation."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml
from frc_match_core import (
    ActiveEventState,
    BundleStore,
    EventScheduleSnapshot,
    TransferLedger,
    inspect_wpilog,
)
from pit_agent.config import PitConfig
from pit_agent.sync_engine import PitLiveStatus, PitSyncEngine

from tools.sandbox_ctl import init_sandbox, seed_sandbox_from_tba


def _mock_tba_transport() -> httpx.MockTransport:
    base = datetime(2026, 4, 17, 15, 0, tzinfo=timezone.utc)
    events = [
        {
            "key": "2026txman",
            "event_code": "txman",
            "name": "FIT District Manor Event",
            "short_name": "Manor",
            "year": 2026,
            "start_date": "2026-03-27",
            "end_date": "2026-03-29",
        },
        {
            "key": "2026txcmp1",
            "event_code": "txcmp1",
            "name": "FIRST In Texas District Championship - Mercury Division",
            "short_name": "Mercury",
            "year": 2026,
            "start_date": "2026-04-15",
            "end_date": "2026-04-18",
        },
    ]

    manor_matches = [
        {
            "key": "2026txman_qm3",
            "comp_level": "qm",
            "match_number": 3,
            "set_number": 1,
            "time": int((base - timedelta(days=20)).timestamp()),
            "actual_time": int((base - timedelta(days=20)).timestamp()),
            "alliances": {"red": {"team_keys": ["frc118"]}, "blue": {"team_keys": ["frc148"]}},
        }
    ]

    mercury_matches = [
        {
            "key": "2026txcmp1_qm5",
            "comp_level": "qm",
            "match_number": 5,
            "set_number": 1,
            "time": int(base.timestamp()),
            "actual_time": int(base.timestamp()),
            "alliances": {"red": {"team_keys": ["frc118"]}, "blue": {"team_keys": ["frc148"]}},
        },
        {
            "key": "2026txcmp1_qm15",
            "comp_level": "qm",
            "match_number": 15,
            "set_number": 1,
            "time": int((base + timedelta(minutes=30)).timestamp()),
            "actual_time": int((base + timedelta(minutes=30)).timestamp()),
            "alliances": {"red": {"team_keys": ["frc254"]}, "blue": {"team_keys": ["frc118"]}},
        },
        {
            "key": "2026txcmp1_sf7m1",
            "comp_level": "sf",
            "match_number": 1,
            "set_number": 7,
            "time": int((base + timedelta(hours=3)).timestamp()),
            "actual_time": int((base + timedelta(hours=3)).timestamp()),
            "alliances": {"red": {"team_keys": ["frc118"]}, "blue": {"team_keys": ["frc1678"]}},
        },
        {
            # Unplayed future match must be excluded from generated bundles
            "key": "2026txcmp1_f1m1",
            "comp_level": "f",
            "match_number": 1,
            "set_number": 1,
            "time": int((base + timedelta(hours=4)).timestamp()),
            "predicted_time": int((base + timedelta(hours=4)).timestamp()),
            "actual_time": None,
            "alliances": {"red": {"team_keys": ["frc118"]}, "blue": {"team_keys": ["frc254"]}},
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-TBA-Auth-Key") == "fake-test-key"
        path = request.url.path
        if path.endswith("/team/frc118/events/2026/simple"):
            return httpx.Response(200, json=events)
        if path.endswith("/event/2026txman/matches/simple"):
            return httpx.Response(200, json=manor_matches)
        if path.endswith("/event/2026txcmp1/matches/simple"):
            return httpx.Response(200, json=mercury_matches)
        return httpx.Response(404, json={"Error": path})

    return httpx.MockTransport(handler)


def test_seed_sandbox_from_tba_and_init_preservation(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    with httpx.Client(transport=_mock_tba_transport()) as client:
        summary = seed_sandbox_from_tba(
            sandbox,
            tba_api_key="fake-test-key",
            year=2026,
            event_key_or_code="2026txcmp1",
            include_edge_cases=True,
            http_client=client,
        )

    assert summary["active_event_key"] == "2026txcmp1"
    assert summary["matches_seeded"] == 3
    assert summary["edge_cases_seeded"] == 3

    cart_store = BundleStore(sandbox / "cart_data" / "archive")
    pit_store = BundleStore(sandbox / "pit_archive")
    shuttle_store = BundleStore(sandbox / "shuttle")

    cart_bundles = cart_store.list_bundles()
    pit_bundles = pit_store.list_bundles()
    shuttle_bundles = shuttle_store.list_bundles()

    # 3 played matches + 1 Test under 2026_TXCMP1 + 1 _UNSORTED + 1 Cart-only _STAGING_INBOX
    assert len(cart_bundles) == 6
    assert len(pit_bundles) == 5
    assert len(shuttle_bundles) == 5
    assert [b.bundle_id for b in cart_bundles if b.bundle_kind != "staged"] == [
        b.bundle_id for b in pit_bundles
    ]
    assert [b.bundle_id for b in cart_bundles if b.bundle_kind != "staged"] == [
        b.bundle_id for b in shuttle_bundles
    ]

    # Unplayed f1m1 (E14) must not be created as a bundle
    assert all(b.bundle_id != "2026_TXCMP1_E14" for b in cart_bundles)

    match_bundles = [b for b in cart_bundles if b.bundle_kind == "match"]
    assert {b.display_name for b in match_bundles} == {"Q5", "Q15", "E7"}
    assert any(f.relative_path.startswith("driverstation/") for b in match_bundles for f in b.files)

    sample_wpilog = next(
        cart_store.bundle_path(match_bundles[0].event_dir, match_bundles[0].match_dir) / f.relative_path
        for f in match_bundles[0].files
        if f.category == "robot_log"
    )
    inspected = inspect_wpilog(sample_wpilog)
    assert inspected.valid_wpilog is True
    assert inspected.was_enabled is True
    assert inspected.fms_attached is True

    test_b = next(b for b in cart_bundles if b.bundle_kind == "test")
    assert test_b.event_dir == "2026_TXCMP1"
    assert test_b.match_dir.startswith("Test_")
    assert test_b.drive_approval == "local_only"

    unsorted_b = next(b for b in cart_bundles if b.bundle_kind == "unsorted")
    assert unsorted_b.event_dir == "_UNSORTED"
    assert unsorted_b.match_dir.startswith("Run_")
    assert unsorted_b.drive_approval == "local_only"

    staged_b = next(b for b in cart_bundles if b.bundle_kind == "staged")
    assert staged_b.bundle_id == "_STAGING_INBOX"
    assert staged_b.event_dir == "_STAGING"
    assert staged_b.match_dir == "INBOX"

    # Active Event JSON written across Pit, Cart, and Shuttle
    for ev_path in (
        sandbox / "pit_data" / "active_event.json",
        sandbox / "cart_data" / "active_event.json",
        sandbox / "shuttle" / ".frc-event.json",
    ):
        ev_state = ActiveEventState.model_validate_json(ev_path.read_text(encoding="utf-8"))
        assert ev_state.event_code == "TXCMP1"
        assert ev_state.season_year == 2026

    # Schedules written across Pit, Cart, and Shuttle
    for sched_path in (
        sandbox / "pit_data" / "tba_schedule.json",
        sandbox / "cart_data" / "tba_schedule.json",
        sandbox / "shuttle" / ".frc-schedule.json",
    ):
        snap = EventScheduleSnapshot.model_validate_json(sched_path.read_text(encoding="utf-8"))
        assert snap.active_event_code == "TXCMP1"
        assert snap.tba_configured is True
        assert len(snap.events) == 2
        assert len(snap.matches) == 4  # includes unplayed f1m1 in schedule

    # Ledger entries marked complete (excluding Cart-only _STAGING_INBOX)
    async def check_ledgers() -> None:
        cart_ledger = TransferLedger(sandbox / "cart_data" / "cart_state.db")
        await cart_ledger.init()
        try:
            for b in cart_bundles:
                if b.bundle_kind == "staged":
                    for f in b.files:
                        assert not await cart_ledger.is_synced(b.bundle_id, f.relative_path, "shuttle_ssd", f.sha256)
                    continue
                for f in b.files:
                    assert await cart_ledger.is_synced(b.bundle_id, f.relative_path, "shuttle_ssd", f.sha256)
        finally:
            await cart_ledger.close()

        pit_ledger = TransferLedger(sandbox / "pit_data" / "pit_state.db")
        await pit_ledger.init()
        try:
            for b in pit_bundles:
                for f in b.files:
                    assert await pit_ledger.is_synced(b.bundle_id, f.relative_path, "pit_local", f.sha256)
        finally:
            await pit_ledger.close()

    asyncio.run(check_ledgers())

    # tba_seed.json must never contain the API key
    seed_meta = json.loads((sandbox / "tba_seed.json").read_text(encoding="utf-8"))
    assert "fake-test-key" not in json.dumps(seed_meta)

    # Running init_sandbox afterwards preserves TBA config and does not inject dummy files
    init_sandbox(sandbox)
    pit_yaml = yaml.safe_load((sandbox / "sandbox-pit.yaml").read_text(encoding="utf-8"))
    cart_yaml = yaml.safe_load((sandbox / "sandbox-cart.yaml").read_text(encoding="utf-8"))
    assert pit_yaml["tba_api_key"] == "fake-test-key"
    assert pit_yaml["tba_enabled"] is False
    assert pit_yaml["active_event_code"] == "TXCMP1"
    assert pit_yaml["active_event_year"] == 2026
    assert cart_yaml["default_event_code"] == "TXCMP1"
    assert "/media/sda1/logs" in cart_yaml["roborio_log_paths"]
    assert "/U/ctre-logs" in cart_yaml["roborio_log_paths"]
    assert not (sandbox / "ll_front" / "recording_0042.avi").exists()
    assert list((sandbox / "rio_logs").glob("*.wpilog")) == []


def test_pit_sync_preserves_timestamps_for_unchanged_bundles(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    with httpx.Client(transport=_mock_tba_transport()) as client:
        seed_sandbox_from_tba(
            sandbox,
            tba_api_key="fake-test-key",
            year=2026,
            event_key_or_code="2026txcmp1",
            include_edge_cases=False,
            http_client=client,
        )

    from cart_hub.app import create_app as create_cart_app
    from cart_hub.config import load_cart_config

    cart_cfg = load_cart_config(sandbox / "sandbox-cart.yaml")
    cart_app = create_cart_app(cart_cfg, start_workers=False)

    pit_store = BundleStore(sandbox / "pit_archive")
    before_order = [b.bundle_id for b in pit_store.list_bundles()]
    before_times = {b.bundle_id: b.updated_at for b in pit_store.list_bundles()}

    pit_cfg = PitConfig(
        archive_root=str(sandbox / "pit_archive"),
        data_dir=str(sandbox / "pit_data"),
        enable_mdns=False,
        rclone_enabled=False,
        scan_system_drives=False,
        tba_api_key="fake-test-key",
    )

    async def sync_once_with_asgi() -> int:
        pit_ledger = TransferLedger(pit_cfg.ledger_db_path)
        await pit_ledger.init()
        status = PitLiveStatus(team_number=118, archive_root=pit_cfg.archive_root)
        engine = PitSyncEngine(pit_cfg, pit_store, pit_ledger, status)
        try:
            async with cart_app.router.lifespan_context(cart_app):
                transport = httpx.ASGITransport(app=cart_app)
                async with httpx.AsyncClient(transport=transport, base_url="http://cart.local") as client:
                    return await engine.sync_from_cart_http("http://cart.local", http_client=client)
        finally:
            await pit_ledger.close()

    pulled = asyncio.run(sync_once_with_asgi())
    assert pulled == 0
    after_order = [b.bundle_id for b in pit_store.list_bundles()]
    after_times = {b.bundle_id: b.updated_at for b in pit_store.list_bundles()}
    assert after_order == before_order
    assert after_times == before_times


def test_seed_sandbox_defaults_to_all_events_in_pit_and_active_on_cart(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    with httpx.Client(transport=_mock_tba_transport()) as client:
        summary = seed_sandbox_from_tba(
            sandbox,
            tba_api_key="fake-test-key",
            year=2026,
            event_key_or_code=None,
            include_edge_cases=True,
            http_client=client,
        )

    assert summary["active_event_key"] == "2026txcmp1"
    assert summary["matches_seeded"] == 4
    assert summary["seeded_events"] == ["2026txman", "2026txcmp1"]

    pit_bundles = BundleStore(sandbox / "pit_archive").list_bundles()
    cart_bundles = BundleStore(sandbox / "cart_data" / "archive").list_bundles()
    shuttle_bundles = BundleStore(sandbox / "shuttle").list_bundles()

    # Pit has all played events + _UNSORTED (no _STAGING)
    pit_event_dirs = {b.event_dir for b in pit_bundles}
    assert pit_event_dirs == {"2026_TXMAN", "2026_TXCMP1", "_UNSORTED"}
    assert len(pit_bundles) == 6

    # Cart holds active event + _UNSORTED + _STAGING; Shuttle excludes _STAGING
    assert {b.event_dir for b in cart_bundles} == {"2026_TXCMP1", "_UNSORTED", "_STAGING"}
    assert len(cart_bundles) == 6
    assert len(shuttle_bundles) == 5
    assert [b.bundle_id for b in cart_bundles if b.bundle_kind != "staged"] == [
        b.bundle_id for b in shuttle_bundles
    ]
