"""Regression tests for Item 6 (Backend): Robot power-off & Shuttle remove safety signals."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.config import CartConfig
from cart_hub.state import CartRuntimeState
from cart_hub.workers.limelight_worker import LimelightWorker
from frc_match_core import (
    ActiveEventState,
    BundleFileEntry,
    BundleStore,
    EventScheduleSnapshot,
    MatchManifest,
    ShuttleMarker,
    TransferLedger,
    build_synthetic_wpilog,
)
from frc_match_core.config import LimelightConfig
from frc_match_core.models import utc_now
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig

from tools.mock_roborio_sftp import MockRoboRioServer


def _init_shuttle(shuttle_dir: Path) -> None:
    shuttle_dir.mkdir(parents=True, exist_ok=True)
    marker = ShuttleMarker(team_number=118, shuttle_id="item6-shuttle")
    (shuttle_dir / ".frc-shuttle.json").write_text(marker.model_dump_json(), encoding="utf-8")


def _seed_bundle_file(
    store: BundleStore,
    bdir: Path,
    rel_path: str,
    payload: bytes,
) -> BundleFileEntry:
    dest = bdir / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    entry = BundleFileEntry(
        relative_path=rel_path,
        category="robot_log",
        source_device="roborio",
        original_filename=Path(rel_path).name,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        ingested_at=utc_now(),
    )
    store.record_file(bdir, entry)
    return entry


@pytest.mark.asyncio
async def test_unprobed_and_partial_limelights_block_safe_to_power_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ll_front = LimelightConfig(name="limelight-front", host="10.1.18.11", port=5807)
    ll_back = LimelightConfig(name="limelight-back", host="10.1.18.12", port=5807)
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        scan_system_drives=False,
        limelights=[ll_front, ll_back],
    )
    store = BundleStore(cfg.archive_dir)
    ledger = TransferLedger(tmp_path / "cart.db")
    await ledger.init()
    state = CartRuntimeState(cfg, store, ledger)
    worker = LimelightWorker(state)

    # Simulate roboRIO connecting & finishing BEFORE Limelights have been probed
    state.trigger_limelight_probe(bump_connect_gen=True)
    state.roborio_state.connected = True
    state.roborio_state.status = "complete"

    # 1) Neither Limelight probed -> MUST NOT be safe to power off
    live0 = await state.build_live_status()
    assert live0.robot_safe_to_power_off is False
    assert live0.robot_card_status == "transferring"

    # Mock transport: ll-front responds with [], ll-back is unreachable
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == ll_front.host:
            return httpx.Response(200, json=[])
        raise httpx.ConnectError("back camera unplugged", request=request)

    orig_client = httpx.AsyncClient

    def patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("cart_hub.workers.limelight_worker.httpx.AsyncClient", patched_client)

    # 2) Only 1 of 2 enabled Limelights probed & complete -> STILL NOT safe to power off
    await worker.sync_limelight(ll_front)
    assert state.limelight_states[ll_front.name].status == "complete"
    live1 = await state.build_live_status()
    assert live1.robot_safe_to_power_off is False
    assert live1.robot_card_status == "transferring"

    # 3) Second Limelight completes post-connect probe -> NOW safe to power off
    await worker.sync_limelight(ll_back)
    assert state.limelight_states[ll_back.name].status == "idle"
    live2 = await state.build_live_status()
    assert live2.robot_safe_to_power_off is True
    assert live2.robot_card_status == "complete"

    # 4) If auto_pull_limelights is disabled or 0 Limelights configured, roboRIO complete suffices
    cfg.auto_pull_limelights = False
    state.trigger_limelight_probe(bump_connect_gen=True)
    live3 = await state.build_live_status()
    assert live3.robot_safe_to_power_off is True
    assert live3.robot_card_status == "complete"


@pytest.mark.asyncio
async def test_roborio_connect_triggers_immediate_limelight_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    log = rio_logs / "FRC_20260329_143000_TXMAN_Q42.wpilog"
    build_synthetic_wpilog(log, enabled_segments=[(1.0, 20.0, True)], total_duration_s=25.0)
    log.write_bytes(log.read_bytes() + b"\x00" * (60_000 - log.stat().st_size))

    ll_front = LimelightConfig(name="limelight-front", host="10.1.18.11", port=5807)

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[ll_front],
            probe_interval_seconds=30.0,  # long sleep — must wake immediately on roboRIO connect!
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)

        probe_count = 0
        second_probe_done = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal probe_count
            probe_count += 1
            if probe_count >= 2:
                second_probe_done.set()
            return httpx.Response(200, json=[])

        orig_client = httpx.AsyncClient

        def patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
            kwargs["transport"] = httpx.MockTransport(handler)
            return orig_client(*args, **kwargs)

        monkeypatch.setattr("cart_hub.workers.limelight_worker.httpx.AsyncClient", patched_client)

        ll_task = asyncio.create_task(ctrl.limelight_worker.run())
        try:
            # Wait for initial startup probe (gen 0) to complete and enter 30s sleep
            for _ in range(40):
                if probe_count >= 1:
                    break
                await asyncio.sleep(0.02)
            assert probe_count == 1

            # Now roboRIO freshly connects -> MUST wake LimelightWorker immediately without waiting 30s
            await ctrl.robot_worker.sync_once()
            assert ctrl.state.robot_connect_gen == 1
            await asyncio.wait_for(second_probe_done.wait(), timeout=2.0)

            for _ in range(40):
                live = await ctrl.state.build_live_status()
                if live.robot_safe_to_power_off:
                    break
                await asyncio.sleep(0.02)
            live = await ctrl.state.build_live_status()
            assert live.robot_safe_to_power_off is True
        finally:
            ctrl.limelight_worker.stop()
            await ll_task


@pytest.mark.asyncio
async def test_wait_until_flushed_sets_flushing_before_initial_sleep(tmp_path: Path) -> None:
    ll_cfg = LimelightConfig(name="limelight-front", host="10.1.18.11", port=5807)
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        scan_system_drives=False,
        limelights=[ll_cfg],
        limelight_flush_poll_interval=0.05,
        limelight_flush_max_wait=1.0,
    )
    store = BundleStore(cfg.archive_dir)
    ledger = TransferLedger(tmp_path / "cart.db")
    await ledger.init()
    state = CartRuntimeState(cfg, store, ledger)
    worker = LimelightWorker(state)

    # Pre-seed connected & complete from an earlier poll so safe_to_power_off was True
    state.roborio_state.status = "complete"
    state.limelight_states[ll_cfg.name].connected = True
    state.limelight_states[ll_cfg.name].status = "complete"
    state.mark_limelight_probed(ll_cfg.name, 0)
    assert state._compute_robot_card() == ("complete", True)

    observed_during_sleep: list[tuple[str, tuple[str, bool]]] = []
    real_sleep = asyncio.sleep

    async def spy_sleep(delay: float) -> None:
        observed_during_sleep.append(
            (state.limelight_states[ll_cfg.name].status, state._compute_robot_card())
        )
        await real_sleep(0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"video": "clip.avi", "size": 1000}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch("cart_hub.workers.limelight_worker.asyncio.sleep", side_effect=spy_sleep):
            await worker._wait_until_flushed(client, ll_cfg, "clip.avi", 1000)

    assert len(observed_during_sleep) >= 1
    assert observed_during_sleep[0][0] == "flushing"
    assert observed_during_sleep[0][1] == ("attention", False)


@pytest.mark.asyncio
async def test_pit_shuttle_sync_skips_unchanged_json_isolates_errors_resets_syncing_and_updates_metadata(
    tmp_path: Path,
) -> None:
    shuttle_dir = tmp_path / "shuttle"
    _init_shuttle(shuttle_dir)
    shuttle_store = BundleStore(shuttle_dir)
    sbdir, smanifest = shuttle_store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=7,
        display_name="Q7",
        bundle_kind="match",
    )
    _seed_bundle_file(shuttle_store, sbdir, "robot/bad.wpilog", b"corrupt-file-1")
    _seed_bundle_file(shuttle_store, sbdir, "robot/good.wpilog", b"good-file-2")

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=True,
        rclone_enabled=False,
        scan_system_drives=False,
        extra_shuttle_watch_dirs=[str(shuttle_dir)],
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    pit_ctrl.active_event = ActiveEventState(
        event_code="Manor",
        season_year=2026,
        updated_at=datetime(2026, 3, 29, 14, 0, tzinfo=timezone.utc),
        source="pit",
    )
    sched = EventScheduleSnapshot(
        event_code="Manor",
        season_year=2026,
        fetched_at=datetime(2026, 3, 29, 14, 0, tzinfo=timezone.utc),
    )
    pit_ctrl.sync_engine._get_schedule = lambda: sched

    # 1) First sync with per-file error on bad.wpilog -> good.wpilog MUST still sync, shuttle_syncing resets to False
    orig_copy = pit_ctrl.sync_engine._copy_verified_file

    async def fail_bad(src: Path, dest: Path, expected_size: int, expected_sha256: str) -> None:
        if src.name == "bad.wpilog":
            raise OSError("simulated bad sector")
        await orig_copy(src, dest, expected_size, expected_sha256)

    write_calls: list[Path] = []
    from pit_agent import sync_engine as se_mod

    orig_atomic_write = se_mod.atomic_write_json

    def spy_write(path: Path, payload: dict[str, Any]) -> None:
        write_calls.append(path)
        orig_atomic_write(path, payload)

    with (
        patch.object(pit_ctrl.sync_engine, "_copy_verified_file", side_effect=fail_bad),
        patch.object(se_mod, "atomic_write_json", side_effect=spy_write),
    ):
        pulled1 = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
    assert pulled1 == 1
    assert pit_ctrl.status.shuttle_syncing is False
    assert pit_ctrl.status.shuttle_safe_to_remove is False
    local_q7 = pit_ctrl.store.get_bundle("2026_Manor_Q7")
    assert local_q7 is not None
    assert [f.relative_path for f in local_q7[1].files] == ["robot/good.wpilog"]
    assert len(write_calls) == 2  # .frc-event.json + .frc-schedule.json written on first sync

    # 2) Second sync (with bad.wpilog fixed) -> unchanged .frc-event.json / .frc-schedule.json MUST NOT be rewritten
    write_calls.clear()
    with patch.object(se_mod, "atomic_write_json", side_effect=spy_write):
        pulled2 = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
    assert pulled2 == 1
    assert pit_ctrl.status.shuttle_syncing is False
    assert pit_ctrl.status.shuttle_safe_to_remove is True
    assert write_calls == []

    # 3) Propagate updated manifest metadata onto existing local bundle
    updated_sm = shuttle_store.load_manifest(sbdir)
    assert updated_sm is not None
    t_start = datetime(2026, 3, 29, 15, 0, tzinfo=timezone.utc)
    t_end = datetime(2026, 3, 29, 15, 3, tzinfo=timezone.utc)
    updated_sm.bundle_kind = "test"
    updated_sm.match_started_at = t_start
    updated_sm.match_ended_at = t_end
    updated_sm.custom_label = "Auto Re-run"
    updated_sm.drive_approval = "approved"
    shuttle_store.save_manifest(sbdir, updated_sm)

    await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
    local_after = pit_ctrl.store.get_bundle("2026_Manor_Q7")
    assert local_after is not None
    m_after: MatchManifest = local_after[1]
    assert m_after.bundle_kind == "test"
    assert m_after.match_started_at == t_start
    assert m_after.match_ended_at == t_end
    assert m_after.custom_label == "Auto Re-run"
    assert m_after.drive_approval == "approved"

    # 4) Unexpected exception mid-sync resets shuttle_syncing = False via finally
    pit_ctrl.status.shuttle_syncing = True
    with (
        patch.object(BundleStore, "list_bundles", side_effect=RuntimeError("unexpected disk unmount")),
        pytest.raises(RuntimeError, match="unexpected disk unmount"),
    ):
        await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
    assert pit_ctrl.status.shuttle_syncing is False


@pytest.mark.asyncio
async def test_shuttle_watcher_uses_to_thread_and_clears_syncing_on_disconnect(
    tmp_path: Path,
) -> None:
    shuttle_dir = tmp_path / "shuttle"
    _init_shuttle(shuttle_dir)
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        extra_shuttle_watch_dirs=[str(shuttle_dir)],
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    loop_thread_id = threading.get_ident()
    scan_thread_ids: list[int] = []

    def spy_list_roots(*args: Any, **kwargs: Any) -> list[Path]:
        scan_thread_ids.append(threading.get_ident())
        return [shuttle_dir]

    with patch("pit_agent.shuttle_watcher.list_candidate_volume_roots", side_effect=spy_list_roots):
        await pit_ctrl.shuttle_watcher.scan_once()

    assert len(scan_thread_ids) == 1
    assert scan_thread_ids[0] != loop_thread_id
    assert pit_ctrl.status.shuttle_connected is True

    # Simulate abrupt disconnect while shuttle_syncing was True -> must clear shuttle_syncing=False
    pit_ctrl.status.shuttle_syncing = True
    with patch("pit_agent.shuttle_watcher.list_candidate_volume_roots", return_value=[]):
        await pit_ctrl.shuttle_watcher.scan_once()

    assert pit_ctrl.status.shuttle_connected is False
    assert pit_ctrl.status.shuttle_syncing is False
    assert pit_ctrl.status.shuttle_safe_to_remove is False


@pytest.mark.asyncio
async def test_pit_shuttle_per_bundle_copy_errors_never_mark_bundle_complete(
    tmp_path: Path,
) -> None:
    shuttle_dir = tmp_path / "shuttle"
    _init_shuttle(shuttle_dir)
    shuttle_store = BundleStore(shuttle_dir)

    # Q9: total failure (all files fail with OSError)
    q9_dir, _ = shuttle_store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=9, display_name="Q9"
    )
    _seed_bundle_file(shuttle_store, q9_dir, "robot/q9_only_bad.wpilog", b"q9-bad")

    # Q10: partial failure (1 of 2 files fails with OSError)
    q10_dir, _ = shuttle_store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=10, display_name="Q10"
    )
    _seed_bundle_file(shuttle_store, q10_dir, "robot/q10_bad.wpilog", b"q10-bad")
    _seed_bundle_file(shuttle_store, q10_dir, "robot/q10_good.wpilog", b"q10-good")

    # Q11: unaffected bundle (all files succeed)
    q11_dir, _ = shuttle_store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=11, display_name="Q11"
    )
    _seed_bundle_file(shuttle_store, q11_dir, "robot/q11_ok.wpilog", b"q11-ok")

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        extra_shuttle_watch_dirs=[str(shuttle_dir)],
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    orig_copy = pit_ctrl.sync_engine._copy_verified_file

    async def fail_selected(
        src: Path, dest: Path, expected_size: int, expected_sha256: str
    ) -> None:
        if src.name in ("q9_only_bad.wpilog", "q10_bad.wpilog"):
            raise OSError("simulated bad sector")
        await orig_copy(src, dest, expected_size, expected_sha256)

    with patch.object(pit_ctrl.sync_engine, "_copy_verified_file", side_effect=fail_selected):
        pulled = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)

    assert pulled == 2  # q10_good + q11_ok
    assert pit_ctrl.status.shuttle_safe_to_remove is False
    assert pit_ctrl.status.shuttle_syncing is False

    # Q9 (total failure): empty stub must be deleted, NOT left behind marked complete
    assert pit_ctrl.store.get_bundle("2026_Manor_Q9") is None

    # Q10 (partial failure): good file exists, but sync_state MUST NOT be marked complete
    local_q10 = pit_ctrl.store.get_bundle("2026_Manor_Q10")
    assert local_q10 is not None
    assert [f.relative_path for f in local_q10[1].files] == ["robot/q10_good.wpilog"]
    assert local_q10[1].sync_state.shuttle_ssd != "complete"
    assert local_q10[1].sync_state.pit_pc != "complete"

    # Q11 (unaffected): synced cleanly and marked complete
    local_q11 = pit_ctrl.store.get_bundle("2026_Manor_Q11")
    assert local_q11 is not None
    assert [f.relative_path for f in local_q11[1].files] == ["robot/q11_ok.wpilog"]
    assert local_q11[1].sync_state.shuttle_ssd == "complete"
    assert local_q11[1].sync_state.pit_pc == "complete"

    # Subsequent healthy sync recovers Q9 and Q10 and marks all complete
    pulled2 = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
    assert pulled2 == 2
    assert pit_ctrl.status.shuttle_safe_to_remove is True
    for bid in ("2026_Manor_Q9", "2026_Manor_Q10", "2026_Manor_Q11"):
        found = pit_ctrl.store.get_bundle(bid)
        assert found is not None
        assert found[1].sync_state.shuttle_ssd == "complete"
        assert found[1].sync_state.pit_pc == "complete"

