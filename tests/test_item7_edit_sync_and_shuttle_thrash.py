"""Regression tests for Item 7: edit blackhole, 500-op cliff, Shuttle thrash & orphaned sync_records."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import (
    BundleEditOp,
    BundleFileEntry,
    BundleStore,
    ShuttleMarker,
    TransferLedger,
)
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig


def _init_shuttle(shuttle_dir: Path) -> None:
    shuttle_dir.mkdir(parents=True, exist_ok=True)
    marker = ShuttleMarker(team_number=118, shuttle_id="item7-shuttle")
    (shuttle_dir / ".frc-shuttle.json").write_text(marker.model_dump_json(), encoding="utf-8")


def _seed_file(
    store: BundleStore,
    bdir: Path,
    rel_path: str,
    payload: bytes,
    *,
    category: str = "robot_log",
    ingested_at: datetime | None = None,
) -> BundleFileEntry:
    dest = bdir / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    entry = BundleFileEntry(
        relative_path=rel_path,
        category=category,  # type: ignore[arg-type]
        source_device="roborio" if category == "robot_log" else "limelight:front",
        original_filename=Path(rel_path).name,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        ingested_at=ingested_at or datetime.now(timezone.utc),
    )
    store.record_file(bdir, entry)
    return entry


@pytest.mark.asyncio
async def test_delete_then_recreate_same_match_not_blackholed_via_http_or_shuttle(
    tmp_path: Path,
) -> None:
    t0 = datetime(2026, 3, 29, 14, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=5)
    t2 = t0 + timedelta(minutes=10)

    shuttle_stale = tmp_path / "shuttle_stale"
    _init_shuttle(shuttle_stale)
    shuttle_fresh = tmp_path / "shuttle_fresh"
    _init_shuttle(shuttle_fresh)

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()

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

    # 1) Create Q42 at T0 on Cart and also snapshot stale copy on shuttle_stale
    q42_dir, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=42, display_name="Q42"
    )
    _seed_file(cart_ctrl.store, q42_dir, "robot/old.wpilog", b"old-q42", ingested_at=t0)
    stale_store = BundleStore(shuttle_stale)
    sq_dir, _ = stale_store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=42, display_name="Q42"
    )
    _seed_file(stale_store, sq_dir, "robot/old.wpilog", b"old-q42", ingested_at=t0)
    # Pin stale manifest updated_at to T0
    sm = stale_store.load_manifest(sq_dir)
    assert sm is not None
    sm.updated_at = t0
    (sq_dir / "manifest.json").write_text(sm.model_dump_json(indent=2), encoding="utf-8")

    # 2) Delete Q42 at T1 on Cart -> Pit receives delete edit
    del_op = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        created_at=t1,
        op_type="delete_bundle",
        src_bundle_id="2026_Manor_Q42",
    )
    await cart_ctrl.state.apply_edit_op(del_op)
    await pit_ctrl.apply_edit_op(del_op)

    # Stale Shuttle copy (updated_at=T0 <= T1) MUST still be blocked from resurrecting!
    assert await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_stale) == 0
    assert pit_ctrl.store.get_bundle("2026_Manor_Q42") is None

    # 3) Recreate Q42 on Cart at T2 > T1 with new data -> Pit MUST pull it (no blackhole!)
    q42_dir2, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=42, display_name="Q42"
    )
    _seed_file(cart_ctrl.store, q42_dir2, "robot/replay.wpilog", b"replayed-q42", ingested_at=t2)
    m2 = cart_ctrl.store.load_manifest(q42_dir2)
    assert m2 is not None
    m2.updated_at = t2
    (q42_dir2 / "manifest.json").write_text(m2.model_dump_json(indent=2), encoding="utf-8")

    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50000)),
        base_url="http://cart-hub",
    ) as cart_api:
        pulled = await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)
    assert pulled == 1
    pit_q42 = pit_ctrl.store.get_bundle("2026_Manor_Q42")
    assert pit_q42 is not None
    assert [f.relative_path for f in pit_q42[1].files] == ["robot/replay.wpilog"]

    # 4) Same check via fresh Shuttle SSD for a recreated Q43 after reassign
    reassign_op = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        created_at=t1,
        op_type="reassign_bundle",
        src_bundle_id="2026_Manor_Q43",
        target_bundle_id="2026_Manor_Q44",
        target_event_code="Manor",
        target_season_year=2026,
        target_match_type="Q",
        target_match_number=44,
        target_display_name="Q44",
        target_event_dir="2026_Manor",
        target_match_dir="Q44",
    )
    await pit_ctrl.ledger.record_edit(reassign_op)
    fresh_store = BundleStore(shuttle_fresh)
    fq43, _ = fresh_store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=43, display_name="Q43"
    )
    _seed_file(fresh_store, fq43, "robot/q43_new.wpilog", b"q43-new", ingested_at=t2)
    fm = fresh_store.load_manifest(fq43)
    assert fm is not None
    fm.updated_at = t2
    (fq43 / "manifest.json").write_text(fm.model_dump_json(indent=2), encoding="utf-8")

    assert await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_fresh) == 1
    assert pit_ctrl.store.get_bundle("2026_Manor_Q43") is not None


@pytest.mark.asyncio
async def test_over_550_edits_replicated_without_truncation_and_pit_pushes_only_pit_origin(
    tmp_path: Path,
) -> None:
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()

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

    # Seed Q99 on Pit so op #560 can delete it during sync
    q99_dir, _ = pit_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=99, display_name="Q99"
    )
    _seed_file(pit_ctrl.store, q99_dir, "robot/q99.wpilog", b"q99")

    base_ts = datetime(2026, 3, 29, 10, 0, 0, tzinfo=timezone.utc)
    for idx in range(559):
        await cart_ctrl.ledger.record_edit(
            BundleEditOp(
                op_id=f"cart-op-{idx:04d}",
                origin="cart",
                created_at=base_ts + timedelta(seconds=idx),
                op_type="delete_bundle",
                src_bundle_id=f"2026_Manor_OLD_{idx}",
            )
        )
    # Op #560 (past the old 500-op cliff!) deletes Q99
    op_560 = BundleEditOp(
        op_id="cart-op-0560",
        origin="cart",
        created_at=base_ts + timedelta(seconds=600),
        op_type="delete_bundle",
        src_bundle_id="2026_Manor_Q99",
    )
    await cart_ctrl.ledger.record_edit(op_560)

    # Verify unbounded list_edits and since/origin filtering
    all_cart_edits = await cart_ctrl.ledger.list_edits()
    assert len(all_cart_edits) == 560
    assert all_cart_edits[-1].op_id == "cart-op-0560"
    newer_only = await cart_ctrl.ledger.list_edits(since=base_ts + timedelta(seconds=558))
    assert [op.op_id for op in newer_only] == ["cart-op-0560"]

    # Seed 1 Pit-originated edit + 1 pre-existing Cart-originated edit on Pit
    pit_op = BundleEditOp(
        op_id="pit-only-op-1",
        origin="pit",
        created_at=base_ts + timedelta(seconds=700),
        op_type="delete_bundle",
        src_bundle_id="2026_Manor_PIT_DEL",
    )
    await pit_ctrl.ledger.record_edit(pit_op)

    # Track POST /api/edits bodies sent by Pit to verify ONLY origin=="pit" ops are pushed
    pushed_batches: list[list[dict[str, object]]] = []
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
    orig_transport = httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50000))

    class SpyTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path == "/api/edits":
                import json

                pushed_batches.append(json.loads(request.content.decode("utf-8")))
            return await orig_transport.handle_async_request(request)

    async with httpx.AsyncClient(transport=SpyTransport(), base_url="http://cart-hub") as cart_api:
        # Verify GET /api/edits returns all 560 ops
        res = await cart_api.get("/api/edits", params={"role": "pit"})
        assert res.status_code == 200
        assert len(res.json()) == 560

        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)

    # Op #560 must have replicated & deleted Q99 on Pit
    assert pit_ctrl.store.get_bundle("2026_Manor_Q99") is None
    # Pit MUST have pushed ONLY origin == "pit" edits (NOT the 560 Cart-originated edits!)
    assert len(pushed_batches) == 1
    assert len(pushed_batches[0]) == 1
    assert pushed_batches[0][0]["op_id"] == "pit-only-op-1"
    assert pushed_batches[0][0]["origin"] == "pit"
    assert await cart_ctrl.ledger.has_edit("pit-only-op-1") is True


@pytest.mark.asyncio
async def test_reassign_bundle_records_cleans_up_orphaned_old_rows_on_pk_conflict(
    tmp_path: Path,
) -> None:
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()

    # Both old and new bundles have a sync_record for the same (relative_path, target) -> PK conflict!
    await ledger.mark_sync_status(
        bundle_id="OLD_B", relative_path="robot/a.wpilog", target="pit_local", sha256="s1", status="complete"
    )
    await ledger.mark_sync_status(
        bundle_id="NEW_B", relative_path="robot/a.wpilog", target="pit_local", sha256="s2", status="complete"
    )
    # Non-conflicting row on OLD_B should move to NEW_B
    await ledger.mark_sync_status(
        bundle_id="OLD_B", relative_path="video/b.mp4", target="pit_local", sha256="s3", status="complete"
    )

    await ledger.reassign_bundle_records("OLD_B", "NEW_B")

    assert await ledger.get_sync_status("OLD_B", "robot/a.wpilog", "pit_local") is None
    assert await ledger.get_sync_status("OLD_B", "video/b.mp4", "pit_local") is None
    assert await ledger.get_sync_status("NEW_B", "robot/a.wpilog", "pit_local") == "complete"
    assert await ledger.get_sync_status("NEW_B", "video/b.mp4", "pit_local") == "complete"

    # Reassigning a bundle to itself must NOT delete its own rows
    await ledger.reassign_bundle_records("NEW_B", "NEW_B")
    assert await ledger.get_sync_status("NEW_B", "robot/a.wpilog", "pit_local") == "complete"


@pytest.mark.asyncio
async def test_shuttle_mirror_no_thrash_on_recreated_bundle_and_cleans_limelight_siblings(
    tmp_path: Path,
) -> None:
    shuttle_dir = tmp_path / "shuttle"
    _init_shuttle(shuttle_dir)
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        shuttle_mount_paths=[str(shuttle_dir)],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()

    # Part A: delete Q42 then recreate Q42 -> mirror_once must NOT delete+recopy on repeat polls
    q42_dir, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=42, display_name="Q42"
    )
    _seed_file(cart_ctrl.store, q42_dir, "robot/v1.wpilog", b"v1")
    assert await cart_ctrl.shuttle_worker.mirror_once() == 1

    await cart_ctrl.state.apply_edit_op(
        BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            op_type="delete_bundle",
            src_bundle_id="2026_Manor_Q42",
        )
    )
    assert await cart_ctrl.shuttle_worker.mirror_once() == 0
    assert not (shuttle_dir / "2026_Manor" / "Q42").exists()

    # Recreate live Q42 with v2.wpilog
    q42_dir2, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=42, display_name="Q42"
    )
    _seed_file(cart_ctrl.store, q42_dir2, "robot/v2.wpilog", b"v2-fresh")
    assert await cart_ctrl.shuttle_worker.mirror_once() == 1

    shuttle_v2 = shuttle_dir / "2026_Manor" / "Q42" / "robot" / "v2.wpilog"
    assert shuttle_v2.is_file()
    stat_before = shuttle_v2.stat()

    # Second poll MUST copy 0 files and MUST NOT recreate/rewrite the live bundle (no SSD thrash!)
    assert await cart_ctrl.shuttle_worker.mirror_once() == 0
    stat_after = shuttle_v2.stat()
    assert stat_after.st_ino == stat_before.st_ino
    assert stat_after.st_mtime_ns == stat_before.st_mtime_ns

    # Part B: moving Limelight clip cleans ALL siblings (.avi, .mp4, _manifest.jsonl, _bootlog.txt.gz)
    q50_dir, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=50, display_name="Q50"
    )
    _seed_file(cart_ctrl.store, q50_dir, "robot/keep.wpilog", b"keep")
    avi_entry = _seed_file(
        cart_ctrl.store, q50_dir, "limelight/front/rec_1.avi", b"avi", category="limelight_video"
    )
    _seed_file(
        cart_ctrl.store, q50_dir, "limelight/front/rec_1.mp4", b"mp4", category="limelight_video"
    )
    _seed_file(
        cart_ctrl.store,
        q50_dir,
        "limelight/front/rec_1_manifest.jsonl",
        b"{}",
        category="limelight_manifest",
    )
    _seed_file(
        cart_ctrl.store,
        q50_dir,
        "limelight/front/rec_1_bootlog.txt.gz",
        b"gz",
        category="limelight_bootlog",
    )
    assert await cart_ctrl.shuttle_worker.mirror_once() == 5

    # Move rec_1.avi (and its siblings) from Q50 -> Q51
    await cart_ctrl.state.apply_edit_op(
        BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            op_type="move_file",
            src_bundle_id="2026_Manor_Q50",
            src_relative_path="limelight/front/rec_1.avi",
            file_sha256=avi_entry.sha256,
            target_bundle_id="2026_Manor_Q51",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=51,
            target_display_name="Q51",
            target_event_dir="2026_Manor",
            target_match_dir="Q51",
            target_bundle_kind="match",
        )
    )
    await cart_ctrl.shuttle_worker.mirror_once()

    q50_shuttle = shuttle_dir / "2026_Manor" / "Q50"
    assert (q50_shuttle / "robot" / "keep.wpilog").is_file()
    assert not (q50_shuttle / "limelight" / "front" / "rec_1.avi").exists()
    assert not (q50_shuttle / "limelight" / "front" / "rec_1.mp4").exists()
    assert not (q50_shuttle / "limelight" / "front" / "rec_1_manifest.jsonl").exists()
    assert not (q50_shuttle / "limelight" / "front" / "rec_1_bootlog.txt.gz").exists()

    q51_shuttle = shuttle_dir / "2026_Manor" / "Q51"
    assert (q51_shuttle / "limelight" / "front" / "rec_1.avi").is_file()
    assert (q51_shuttle / "limelight" / "front" / "rec_1.mp4").is_file()
    assert (q51_shuttle / "limelight" / "front" / "rec_1_manifest.jsonl").is_file()
    assert (q51_shuttle / "limelight" / "front" / "rec_1_bootlog.txt.gz").is_file()


@pytest.mark.asyncio
async def test_staged_assign_undo_reassign_and_undo_move_file_never_blackhole_on_pit(
    tmp_path: Path,
) -> None:
    now = datetime.now(timezone.utc)
    t0 = now - timedelta(minutes=10)
    t1 = now - timedelta(minutes=5)

    # --- 1) Staged file (ingested_at=T0) assigned at T2 into Q42 deleted at T1 (T0 < T1 < T2) ---
    # Must sync via BOTH Cart HTTP and Shuttle SSD while stale T0 Shuttle copy stays blocked!
    shuttle_stale = tmp_path / "shuttle_stale"
    _init_shuttle(shuttle_stale)
    shuttle_live = tmp_path / "shuttle_live"
    _init_shuttle(shuttle_live)

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        shuttle_mount_paths=[str(shuttle_live)],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()
    await cart_ctrl.state.set_active_event("Manor", season_year=2026, source="pit")

    # Wrong Q42 and staged real_q42.wpilog both ingested at T0
    wrong_q42, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=42, display_name="Q42"
    )
    _seed_file(cart_ctrl.store, wrong_q42, "robot/wrong_q42.wpilog", b"wrong", ingested_at=t0)

    staging_dir, _ = cart_ctrl.state.ensure_staging_bundle()
    _seed_file(cart_ctrl.store, staging_dir, "robot/real_q42.wpilog", b"real-q42", ingested_at=t0)

    # Stale Shuttle snapshot of wrong Q42 pinned at T0
    stale_store = BundleStore(shuttle_stale)
    sq42, _ = stale_store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=42, display_name="Q42"
    )
    _seed_file(stale_store, sq42, "robot/wrong_q42.wpilog", b"wrong", ingested_at=t0)
    sm = stale_store.load_manifest(sq42)
    assert sm is not None
    sm.updated_at = t0
    (sq42 / "manifest.json").write_text(sm.model_dump_json(indent=2), encoding="utf-8")

    # Delete wrong Q42 at T1
    del_q42 = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        created_at=t1,
        op_type="delete_bundle",
        src_bundle_id="2026_Manor_Q42",
    )
    await cart_ctrl.state.apply_edit_op(del_q42)

    # Assign staged file (ingested_at=T0) into Q42 at T2 (now > T1)
    assigned = await cart_ctrl.state.assign_staged_files(
        ["robot/real_q42.wpilog"],
        target_mode="match",
        match_label="Q42",
        event_code="Manor",
    )
    assert assigned is not None
    assert assigned.bundle_id == "2026_Manor_Q42"
    assert assigned.files[0].ingested_at > t1

    # Pit A syncs via Cart HTTP
    pit_http_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_http_arch"),
        data_dir=str(tmp_path / "pit_http_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_http = PitAgentController(pit_http_cfg)
    await pit_http.initialize()
    await pit_http.apply_edit_op(del_q42)

    # Stale T0 Shuttle copy MUST stay suppressed
    assert await pit_http.sync_engine.sync_from_shuttle_dir(shuttle_stale) == 0
    assert pit_http.store.get_bundle("2026_Manor_Q42") is None

    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50000)),
        base_url="http://cart-hub",
    ) as cart_api:
        pulled_http = await pit_http.sync_engine.sync_from_cart_http(
            "http://cart-hub", http_client=cart_api
        )
    assert pulled_http == 1
    pit_http_q42 = pit_http.store.get_bundle("2026_Manor_Q42")
    assert pit_http_q42 is not None
    assert [f.relative_path for f in pit_http_q42[1].files] == ["robot/real_q42.wpilog"]

    # Pit B syncs via Shuttle SSD
    assert await cart_ctrl.shuttle_worker.mirror_once() == 1
    pit_shuttle_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_shuttle_arch"),
        data_dir=str(tmp_path / "pit_shuttle_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_shuttle = PitAgentController(pit_shuttle_cfg)
    await pit_shuttle.initialize()
    await pit_shuttle.apply_edit_op(del_q42)
    assert await pit_shuttle.sync_engine.sync_from_shuttle_dir(shuttle_stale) == 0
    assert await pit_shuttle.sync_engine.sync_from_shuttle_dir(shuttle_live) == 1
    pit_shuttle_q42 = pit_shuttle.store.get_bundle("2026_Manor_Q42")
    assert pit_shuttle_q42 is not None
    assert [f.relative_path for f in pit_shuttle_q42[1].files] == ["robot/real_q42.wpilog"]

    # --- 2) Undo reassign: Q42 -> Q43 at T1, then Q43 -> Q42 at T2 ---
    q42_undo_dir, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=45, display_name="Q45"
    )
    _seed_file(cart_ctrl.store, q42_undo_dir, "robot/q45.wpilog", b"q45-bytes", ingested_at=t0)

    await cart_ctrl.state.apply_edit_op(
        BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            created_at=t1,
            op_type="reassign_bundle",
            src_bundle_id="2026_Manor_Q45",
            target_bundle_id="2026_Manor_Q46",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=46,
            target_display_name="Q46",
            target_event_dir="2026_Manor",
            target_match_dir="Q46",
        )
    )
    await cart_ctrl.state.apply_edit_op(
        BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            op_type="reassign_bundle",
            src_bundle_id="2026_Manor_Q46",
            target_bundle_id="2026_Manor_Q45",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=45,
            target_display_name="Q45",
            target_event_dir="2026_Manor",
            target_match_dir="Q45",
        )
    )

    # --- 3) Undo single-file move_file: Q50 -> Q51 at T1, then Q51 -> Q50 at T2 ---
    q50_dir, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=50, display_name="Q50"
    )
    a_entry = _seed_file(cart_ctrl.store, q50_dir, "robot/a.wpilog", b"a-bytes", ingested_at=t0)
    _seed_file(cart_ctrl.store, q50_dir, "robot/keep.wpilog", b"keep-bytes", ingested_at=t0)

    await cart_ctrl.state.apply_edit_op(
        BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            created_at=t1,
            op_type="move_file",
            src_bundle_id="2026_Manor_Q50",
            src_relative_path="robot/a.wpilog",
            file_sha256=a_entry.sha256,
            target_bundle_id="2026_Manor_Q51",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=51,
            target_display_name="Q51",
            target_event_dir="2026_Manor",
            target_match_dir="Q51",
        )
    )
    await cart_ctrl.state.apply_edit_op(
        BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            op_type="move_file",
            src_bundle_id="2026_Manor_Q51",
            src_relative_path="robot/a.wpilog",
            file_sha256=a_entry.sha256,
            target_bundle_id="2026_Manor_Q50",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=50,
            target_display_name="Q50",
            target_event_dir="2026_Manor",
            target_match_dir="Q50",
        )
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50000)),
        base_url="http://cart-hub",
    ) as cart_api:
        pulled_undo = await pit_http.sync_engine.sync_from_cart_http(
            "http://cart-hub", http_client=cart_api
        )
    assert pulled_undo == 3  # q45.wpilog + a.wpilog + keep.wpilog
    pit_q45 = pit_http.store.get_bundle("2026_Manor_Q45")
    assert pit_q45 is not None
    assert [f.relative_path for f in pit_q45[1].files] == ["robot/q45.wpilog"]
    pit_q50 = pit_http.store.get_bundle("2026_Manor_Q50")
    assert pit_q50 is not None
    assert {f.relative_path for f in pit_q50[1].files} == {"robot/a.wpilog", "robot/keep.wpilog"}


@pytest.mark.asyncio
async def test_is_file_moved_or_deleted_legacy_bundle_updated_at_and_list_edits_limits(
    tmp_path: Path,
) -> None:
    ledger = TransferLedger(tmp_path / "ledger.db")
    await ledger.init()

    t0 = datetime(2026, 3, 29, 14, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=2)
    t2 = t0 + timedelta(minutes=5)

    # Record bundle-level delete at T1 for Q70 and file-level move at T1 for Q71
    await ledger.record_edit(
        BundleEditOp(
            op_id="del-q70",
            origin="cart",
            created_at=t1,
            op_type="delete_bundle",
            src_bundle_id="2026_Manor_Q70",
        )
    )
    await ledger.record_edit(
        BundleEditOp(
            op_id="mv-q71-a",
            origin="cart",
            created_at=t1,
            op_type="move_file",
            src_bundle_id="2026_Manor_Q71",
            src_relative_path="robot/a.wpilog",
            file_sha256="sha-a",
            target_bundle_id="2026_Manor_Q72",
            target_event_code="Manor",
            target_season_year=2026,
            target_display_name="Q72",
            target_event_dir="2026_Manor",
            target_match_dir="Q72",
        )
    )

    # Legacy manifest with unrefreshed ingested_at=T0 but bundle_updated_at=T2 > T1:
    # Bundle-level delete MUST NOT blackhole it!
    assert (
        await ledger.is_file_moved_or_deleted(
            "2026_Manor_Q70",
            "robot/legacy.wpilog",
            "sha-legacy",
            ingested_at=t0,
            bundle_updated_at=t2,
        )
        is False
    )
    # Stale snapshot (ingested_at=T0, bundle_updated_at=T0 <= T1) MUST still be blocked
    assert (
        await ledger.is_file_moved_or_deleted(
            "2026_Manor_Q70",
            "robot/legacy.wpilog",
            "sha-legacy",
            ingested_at=t0,
            bundle_updated_at=t0,
        )
        is True
    )
    # File-level move at T1 MUST still block stale ingested_at=T0 even if bundle_updated_at=T2
    assert (
        await ledger.is_file_moved_or_deleted(
            "2026_Manor_Q71",
            "robot/a.wpilog",
            "sha-a",
            ingested_at=t0,
            bundle_updated_at=t2,
        )
        is True
    )
    # File re-added at ingested_at=T2 > T1 MUST be allowed
    assert (
        await ledger.is_file_moved_or_deleted(
            "2026_Manor_Q71",
            "robot/a.wpilog",
            "sha-a",
            ingested_at=t2,
            bundle_updated_at=t2,
        )
        is False
    )

    # list_edits limit semantics: limit=0, limit=-1, and positive limit=5
    for idx in range(10):
        await ledger.record_edit(
            BundleEditOp(
                op_id=f"limit-op-{idx:02d}",
                origin="cart",
                created_at=t2 + timedelta(seconds=idx),
                op_type="delete_bundle",
                src_bundle_id=f"2026_Manor_L{idx}",
            )
        )
    assert await ledger.list_edits(limit=0) == []
    assert await ledger.list_edits(limit=-1) == []
    newest_five = await ledger.list_edits(limit=5)
    assert [op.op_id for op in newest_five] == [
        "limit-op-05",
        "limit-op-06",
        "limit-op-07",
        "limit-op-08",
        "limit-op-09",
    ]

