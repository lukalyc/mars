"""Regression tests for Item 2: Test Run and _UNSORTED bundle reassign/move safety."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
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
    UnsafePathError,
    resolve_edit_op_target_dirs,
)
from frc_match_core.models import utc_now
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig


def _seed_file(
    store: BundleStore,
    bdir: Path,
    rel_path: str,
    payload: bytes,
    *,
    category: str = "robot_log",
) -> BundleFileEntry:
    dest = bdir / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    entry = BundleFileEntry(
        relative_path=rel_path,
        category=category,  # type: ignore[arg-type]
        source_device="roborio",
        original_filename=Path(rel_path).name,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        ingested_at=utc_now(),
    )
    store.record_file(bdir, entry)
    return entry


@pytest.mark.asyncio
async def test_cart_reassign_and_move_to_test_run_and_existing_unsorted(tmp_path: Path) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")

    # Seed a Q10 bundle with 4 files, plus an existing Test Run and an existing _UNSORTED bundle
    q10_dir, _ = ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=10,
        display_name="Q10",
    )
    _seed_file(ctrl.store, q10_dir, "robot/f1.wpilog", b"f1")
    _seed_file(ctrl.store, q10_dir, "robot/f2.wpilog", b"f2")
    _seed_file(ctrl.store, q10_dir, "robot/f3.wpilog", b"f3")
    _seed_file(ctrl.store, q10_dir, "robot/f4.wpilog", b"f4")

    existing_test_dir, existing_test = ctrl.state.ensure_test_run_bundle()
    _seed_file(ctrl.store, existing_test_dir, "robot/existing_test.wpilog", b"et")

    existing_unsorted_dir, existing_unsorted = ctrl.state.ensure_unsorted_bundle()
    _seed_file(ctrl.store, existing_unsorted_dir, "robot/existing_unsorted.wpilog", b"eu")

    q11_dir, _ = ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=11,
        display_name="Q11",
    )
    _seed_file(ctrl.store, q11_dir, "robot/q11.wpilog", b"q11")

    app = create_cart_app(cfg, start_workers=False, controller=ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:8080",
    ) as api:
        # 1) Reassign Q11 to a NEW Test Run -> must route under 2026_Manor/Test_*, NOT UNMATCHED
        resp = await api.post("/api/bundles/2026_Manor_Q11/reassign", json={"bundle_kind": "test"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["event_code"] == "Manor"
        assert body["event_dir"] == "2026_Manor"
        assert body["match_dir"].startswith("Test_")
        assert ":" not in body["match_dir"]
        assert body["display_name"].startswith("Test ")
        assert body["bundle_kind"] == "test"
        assert body["drive_approval"] == "local_only"
        assert any(f["relative_path"] == "robot/q11.wpilog" for f in body["files"])

        # 2) Move single file from Q10 to a NEW Test Run
        resp2 = await api.post(
            "/api/bundles/2026_Manor_Q10/move-file",
            json={"relative_path": "robot/f1.wpilog", "bundle_kind": "test"},
        )
        assert resp2.status_code == 200, resp2.text
        new_test = resp2.json()
        assert new_test["event_dir"] == "2026_Manor"
        assert new_test["match_dir"].startswith("Test_")
        assert ":" not in new_test["match_dir"]
        assert new_test["bundle_id"] != existing_test.bundle_id

        # 3) Move single file from Q10 into EXISTING Test Run (display_name contains ':')
        resp3 = await api.post(
            "/api/bundles/2026_Manor_Q10/move-file",
            json={"relative_path": "robot/f2.wpilog", "target_bundle_id": existing_test.bundle_id},
        )
        assert resp3.status_code == 200, resp3.text
        moved_test = resp3.json()
        assert moved_test["bundle_id"] == existing_test.bundle_id
        assert moved_test["event_dir"] == existing_test.event_dir
        assert moved_test["match_dir"] == existing_test.match_dir
        assert any(f["relative_path"] == "robot/f2.wpilog" for f in moved_test["files"])

        # 4) Batch-move remaining files from Q10 into EXISTING _UNSORTED bundle (never 2026__UNSORTED)
        resp4 = await api.post(
            "/api/bundles/2026_Manor_Q10/move-files",
            json={
                "relative_paths": ["robot/f3.wpilog", "robot/f4.wpilog"],
                "target_bundle_id": existing_unsorted.bundle_id,
            },
        )
        assert resp4.status_code == 200, resp4.text
        moved_unsorted = resp4.json()
        assert moved_unsorted["bundle_id"] == existing_unsorted.bundle_id
        assert moved_unsorted["event_dir"] == "_UNSORTED"
        assert moved_unsorted["match_dir"] == existing_unsorted.match_dir
        rels = {f["relative_path"] for f in moved_unsorted["files"]}
        assert {"robot/f3.wpilog", "robot/f4.wpilog"}.issubset(rels)
        assert not (ctrl.store.root / "2026__UNSORTED").exists()

    # Verify all recorded edit ops populate target_event_dir and target_match_dir
    edits = await ctrl.ledger.list_edits()
    assert len(edits) >= 4
    for op in edits:
        assert op.target_event_dir is not None
        assert op.target_match_dir is not None
        assert ":" not in op.target_match_dir


@pytest.mark.asyncio
async def test_pit_reassign_move_and_unsafe_path_returns_400(tmp_path: Path) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    ctrl = PitAgentController(cfg)
    await ctrl.initialize()
    await ctrl.set_active_event("Manor", season_year=2026)

    q20_dir, _ = ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=20,
        display_name="Q20",
    )
    _seed_file(ctrl.store, q20_dir, "robot/a.wpilog", b"a")
    _seed_file(ctrl.store, q20_dir, "robot/b.wpilog", b"b")
    _seed_file(ctrl.store, q20_dir, "robot/c.wpilog", b"c")

    q21_dir, _ = ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=21,
        display_name="Q21",
    )
    _seed_file(ctrl.store, q21_dir, "robot/q21.wpilog", b"q21")

    existing_test_dir, existing_test = ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="Test 03-29 14:30",
        event_dir="2026_Manor",
        match_dir="Test_20260329_143000",
        bundle_id="2026_Manor_Test_20260329_143000",
        bundle_kind="test",
        drive_approval="local_only",
    )
    _seed_file(ctrl.store, existing_test_dir, "robot/orig.wpilog", b"orig")

    existing_unsorted_dir, existing_unsorted = ctrl.store.ensure_bundle(
        event_code="_UNSORTED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="Unsorted 03-29 14:00",
        event_dir="_UNSORTED",
        match_dir="Run_20260329_140000",
        bundle_id="_UNSORTED_Run_20260329_140000",
        bundle_kind="unsorted",
        drive_approval="local_only",
    )
    _seed_file(ctrl.store, existing_unsorted_dir, "robot/u0.wpilog", b"u0")

    app = create_pit_app(cfg, start_workers=False, controller=ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:8090",
    ) as api:
        # 1) Reassign Q21 to NEW Test Run -> under 2026_Manor/Test_*
        r1 = await api.post("/api/matches/2026_Manor_Q21/reassign", json={"bundle_kind": "test"})
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["event_dir"] == "2026_Manor"
        assert b1["match_dir"].startswith("Test_")
        assert ":" not in b1["match_dir"]
        assert b1["bundle_kind"] == "test"

        # 2) Move file to EXISTING Test Run
        r2 = await api.post(
            "/api/matches/2026_Manor_Q20/move-file",
            json={"relative_path": "robot/a.wpilog", "target_bundle_id": existing_test.bundle_id},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["bundle_id"] == existing_test.bundle_id
        assert any(f["relative_path"] == "robot/a.wpilog" for f in r2.json()["files"])

        # 3) Batch-move files to EXISTING _UNSORTED bundle
        r3 = await api.post(
            "/api/matches/2026_Manor_Q20/move-files",
            json={
                "relative_paths": ["robot/b.wpilog", "robot/c.wpilog"],
                "target_bundle_id": existing_unsorted.bundle_id,
            },
        )
        assert r3.status_code == 200, r3.text
        assert r3.json()["event_dir"] == "_UNSORTED"
        assert not (ctrl.store.root / "2026__UNSORTED").exists()

        # 4) UnsafePathError on Pit API must return HTTP 400 (NOT 500)
        bad_cfg = await api.put("/api/config", json={"active_event_code": "../../evil"})
        assert bad_cfg.status_code == 400
        bad_reassign = await api.post(
            f"/api/matches/{existing_test.bundle_id}/reassign",
            json={"match_label": "Q50", "event_code": "../../evil"},
        )
        assert bad_reassign.status_code == 400


@pytest.mark.asyncio
async def test_legacy_edit_op_backward_compat_and_traversal_rejection(tmp_path: Path) -> None:
    store = BundleStore(tmp_path / "archive")
    # 1) Legacy _UNSORTED op omitting target_event_dir/target_match_dir
    op_unsorted = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        op_type="move_file",
        src_bundle_id="2026_Manor_Q1",
        src_relative_path="robot/x.wpilog",
        target_bundle_id="_UNSORTED_Run_20260329_143000",
        target_event_code="_UNSORTED",
        target_season_year=2026,
        target_display_name="Unsorted 03-29 14:30",
        target_bundle_kind="unsorted",
    )
    yr, ev_dir, m_dir, t_kind = resolve_edit_op_target_dirs(
        op_unsorted, fallback_season_year=2026, store=store
    )
    assert (yr, ev_dir, m_dir, t_kind) == (2026, "_UNSORTED", "Run_20260329_143000", "unsorted")

    # 2) Legacy UNMATCHED op with colon in display_name and colon in target_bundle_id
    op_legacy_test = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        op_type="reassign_bundle",
        src_bundle_id="2026_Manor_Q1",
        target_bundle_id="UNMATCHED_Test 03-29 14:30",
        target_event_code="UNMATCHED",
        target_season_year=2026,
        target_display_name="Test 03-29 14:30",
        target_bundle_kind="test",
    )
    yr2, ev_dir2, m_dir2, t_kind2 = resolve_edit_op_target_dirs(
        op_legacy_test, fallback_season_year=2026, store=store
    )
    assert (yr2, ev_dir2, t_kind2) == (2026, "UNMATCHED", "test")
    assert ":" not in m_dir2
    assert m_dir2 == "Test_03-29_14-30"

    # 3) Legacy _STAGING op
    op_staging = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        op_type="move_file",
        src_bundle_id="2026_Manor_Q1",
        src_relative_path="robot/x.wpilog",
        target_bundle_id="_STAGING_INBOX",
        target_event_code="_STAGING",
        target_season_year=2026,
        target_display_name="Staging Inbox",
    )
    yr3, ev_dir3, m_dir3, t_kind3 = resolve_edit_op_target_dirs(
        op_staging, fallback_season_year=2026, store=store
    )
    assert (yr3, ev_dir3, m_dir3, t_kind3) == (2026, "_STAGING", "INBOX", "staged")

    # 4) Path traversal in legacy display_name MUST still raise UnsafePathError
    op_traversal = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        op_type="reassign_bundle",
        src_bundle_id="2026_Manor_Q1",
        target_event_code="UNMATCHED",
        target_season_year=2026,
        target_display_name="../../escape",
        target_bundle_kind="test",
    )
    with pytest.raises(UnsafePathError):
        resolve_edit_op_target_dirs(op_traversal, fallback_season_year=2026, store=store)

    # 5) End-to-end replay of legacy ops (omitting target_event_dir/target_match_dir) on Cart & Pit
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "legacy_cart"),
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()
    c_q1, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=1, display_name="Q1"
    )
    _seed_file(cart_ctrl.store, c_q1, "robot/x.wpilog", b"x")
    assert await cart_ctrl.state.apply_edit_op(op_unsorted) is True
    assert cart_ctrl.store.get_bundle("_UNSORTED_Run_20260329_143000") is not None
    assert not (cart_ctrl.store.root / "2026__UNSORTED").exists()

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "legacy_pit_arch"),
        data_dir=str(tmp_path / "legacy_pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    p_q1, _ = pit_ctrl.store.ensure_bundle(
        event_code="Manor", season_year=2026, match_type="Q", match_number=1, display_name="Q1"
    )
    _seed_file(pit_ctrl.store, p_q1, "robot/x.wpilog", b"x")
    assert await pit_ctrl.apply_edit_op(op_legacy_test) is True
    assert pit_ctrl.store.get_bundle("UNMATCHED_Test_03-29_14-30") is not None


@pytest.mark.asyncio
async def test_assign_staged_files_rescued_op_has_sha_and_dirs_and_replays_on_pit(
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
    await cart_ctrl.state.set_active_event("Manor", season_year=2026, source="pit")

    # Seed staged file + a recent file in Q5 that will be rescued into a Test Run
    staging_dir, _ = cart_ctrl.state.ensure_staging_bundle()
    _seed_file(cart_ctrl.store, staging_dir, "robot/staged.wpilog", b"staged-bytes")

    q5_dir, _ = cart_ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=5,
        display_name="Q5",
    )
    rescued_entry = _seed_file(cart_ctrl.store, q5_dir, "video/clip.mp4", b"clip-bytes", category="field_video")

    # Pit already synced Q5 earlier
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
    pit_q5_dir, _ = pit_ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=5,
        display_name="Q5",
    )
    _seed_file(pit_ctrl.store, pit_q5_dir, "video/clip.mp4", b"clip-bytes", category="field_video")

    # Assign staged + rescue video/clip.mp4 into a Test Run on Cart
    target_manifest = await cart_ctrl.state.assign_staged_files(
        ["robot/staged.wpilog"],
        target_mode="test",
        also_move_recent_from_bundle_id="2026_Manor_Q5",
        also_move_recent_paths=["video/clip.mp4"],
    )
    assert target_manifest is not None
    assert target_manifest.event_dir == "2026_Manor"
    assert target_manifest.match_dir.startswith("Test_")

    edits = await cart_ctrl.ledger.list_edits()
    assert len(edits) == 1
    op = edits[0]
    assert op.file_sha256 == rescued_entry.sha256
    assert op.target_event_dir == target_manifest.event_dir
    assert op.target_match_dir == target_manifest.match_dir
    assert ":" not in (op.target_match_dir or "")

    # Replay the exact edit op on Pit -> must succeed without UnsafePathError
    applied = await pit_ctrl.apply_edit_op(op)
    assert applied is True
    pit_target = pit_ctrl.store.get_bundle(target_manifest.bundle_id)
    assert pit_target is not None
    assert any(f.relative_path == "video/clip.mp4" for f in pit_target[1].files)
    assert pit_ctrl.store.get_bundle("2026_Manor_Q5") is None


@pytest.mark.asyncio
async def test_pit_apply_edit_op_is_serialized_with_lock(tmp_path: Path) -> None:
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

    q1_dir, _ = pit_ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
    )
    entry = _seed_file(pit_ctrl.store, q1_dir, "robot/log.wpilog", b"log")

    op = BundleEditOp(
        op_id=uuid.uuid4().hex,
        origin="cart",
        op_type="move_file",
        src_bundle_id="2026_Manor_Q1",
        src_relative_path="robot/log.wpilog",
        file_sha256=entry.sha256,
        target_bundle_id="2026_Manor_Q2",
        target_event_code="Manor",
        target_season_year=2026,
        target_match_type="Q",
        target_match_number=2,
        target_display_name="Q2",
        target_event_dir="2026_Manor",
        target_match_dir="Q2",
        target_bundle_kind="match",
    )

    # Fire two concurrent apply_edit_op calls with the same op_id:
    # _edit_lock ensures exactly one applies and the second sees has_edit == True.
    res1, res2 = await asyncio.gather(
        pit_ctrl.apply_edit_op(op),
        pit_ctrl.apply_edit_op(op),
    )
    assert sorted([res1, res2]) == [False, True]
    assert pit_ctrl.store.get_bundle("2026_Manor_Q2") is not None


@pytest.mark.asyncio
async def test_resolve_edit_op_target_dirs_rejects_malicious_targets_and_missing_src_edits_blocked(
    tmp_path: Path,
) -> None:
    bad_segments = ("../evil", "a/b", "a\\b", "CON", "NUL", "bad\x00name")
    for bad in bad_segments:
        with pytest.raises(UnsafePathError):
            resolve_edit_op_target_dirs(
                BundleEditOp(
                    op_id=uuid.uuid4().hex,
                    origin="cart",
                    op_type="reassign_bundle",
                    src_bundle_id="2026_Manor_Q1",
                    target_event_code="Manor",
                    target_season_year=2026,
                    target_display_name="Q1",
                    target_event_dir=bad,
                    target_match_dir="Q1",
                ),
                fallback_season_year=2026,
            )
        with pytest.raises(UnsafePathError):
            resolve_edit_op_target_dirs(
                BundleEditOp(
                    op_id=uuid.uuid4().hex,
                    origin="cart",
                    op_type="reassign_bundle",
                    src_bundle_id="2026_Manor_Q1",
                    target_event_code="Manor",
                    target_season_year=2026,
                    target_display_name="Q1",
                    target_event_dir="2026_Manor",
                    target_match_dir=bad,
                ),
                fallback_season_year=2026,
            )

    for bad_code in ("../evil", "a/b", "a\\b", "bad\x00name"):
        with pytest.raises(UnsafePathError):
            resolve_edit_op_target_dirs(
                BundleEditOp(
                    op_id=uuid.uuid4().hex,
                    origin="cart",
                    op_type="reassign_bundle",
                    src_bundle_id="2026_Manor_Q1",
                    target_event_code=bad_code,
                    target_season_year=2026,
                    target_match_type="Q",
                    target_match_number=1,
                    target_display_name="Q1",
                ),
                fallback_season_year=2026,
            )

    # Cart POST /api/edits must reject malicious op with HTTP 400 and NEVER persist it,
    # even when src_bundle_id does not exist on Cart!
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)

    poisoned_op_id = uuid.uuid4().hex
    poisoned_payload = [
        BundleEditOp(
            op_id=poisoned_op_id,
            origin="pit",
            op_type="reassign_bundle",
            src_bundle_id="2026_Manor_Q999_MISSING",
            target_event_code="Manor",
            target_season_year=2026,
            target_display_name="Q1",
            target_event_dir="../evil",
            target_match_dir="Q1",
        ).model_dump(mode="json")
    ]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50000)),
        base_url="http://cart",
    ) as api:
        resp = await api.post("/api/edits", json=poisoned_payload)
    assert resp.status_code == 400
    assert await cart_ctrl.ledger.has_edit(poisoned_op_id) is False
    assert await cart_ctrl.ledger.list_edits() == []

    # Pit apply_edit_op must also reject malicious op before recording even when src is missing
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_arch"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    pit_poison_id = uuid.uuid4().hex
    with pytest.raises(UnsafePathError):
        await pit_ctrl.apply_edit_op(
            BundleEditOp(
                op_id=pit_poison_id,
                origin="cart",
                op_type="move_file",
                src_bundle_id="2026_Manor_Q999_MISSING",
                src_relative_path="robot/a.wpilog",
                target_event_code="Manor",
                target_season_year=2026,
                target_display_name="Q1",
                target_event_dir="2026_Manor",
                target_match_dir="../evil",
            )
        )
    assert await pit_ctrl.ledger.has_edit(pit_poison_id) is False


@pytest.mark.asyncio
async def test_special_pseudo_event_codes_never_create_year_prefixed_special_dirs(
    tmp_path: Path,
) -> None:
    forbidden_dirs = ("2026__UNSORTED", "2026__STAGING", "2026_UNMATCHED")

    # Cart reassign, move-file, and assign_staged_files
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()
    await cart_ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50000)),
        base_url="http://cart",
    ) as api:
        for idx, special_ev in enumerate(("_UNSORTED", "_STAGING", "UNMATCHED"), start=1):
            bdir, _ = cart_ctrl.store.ensure_bundle(
                event_code="Manor",
                season_year=2026,
                match_type="Q",
                match_number=idx,
                display_name=f"Q{idx}",
            )
            _seed_file(cart_ctrl.store, bdir, "robot/a.wpilog", f"a-{idx}".encode())
            _seed_file(cart_ctrl.store, bdir, "robot/b.wpilog", f"b-{idx}".encode())

            mv = await api.post(
                f"/api/bundles/2026_Manor_Q{idx}/move-file",
                json={
                    "relative_path": "robot/a.wpilog",
                    "match_label": f"Q{50 + idx}",
                    "event_code": special_ev,
                },
            )
            assert mv.status_code == 200, mv.text
            assert mv.json()["event_dir"] == "2026_Manor"

            rs = await api.post(
                f"/api/bundles/2026_Manor_Q{idx}/reassign",
                json={"bundle_kind": "test", "event_code": special_ev},
            )
            assert rs.status_code == 200, rs.text
            assert rs.json()["event_dir"] == "2026_Manor"
            assert rs.json()["match_dir"].startswith("Test_")

        # assign_staged_files with special event_code must not create 2026__UNSORTED etc.
        staging_dir, _ = cart_ctrl.state.ensure_staging_bundle()
        _seed_file(cart_ctrl.store, staging_dir, "robot/s1.wpilog", b"s1")
        staged_res = await cart_ctrl.state.assign_staged_files(
            ["robot/s1.wpilog"],
            target_mode="match",
            match_label="Q70",
            event_code="_UNSORTED",
        )
        assert staged_res is not None
        assert staged_res.event_dir == "2026_Manor"

        # bundle_kind="unsorted" still routes cleanly to top-level _UNSORTED (no year prefix)
        u_src, _ = cart_ctrl.store.ensure_bundle(
            event_code="Manor", season_year=2026, match_type="Q", match_number=80, display_name="Q80"
        )
        _seed_file(cart_ctrl.store, u_src, "robot/u.wpilog", b"u")
        rs_u = await api.post(
            "/api/bundles/2026_Manor_Q80/reassign",
            json={"bundle_kind": "unsorted"},
        )
        assert rs_u.status_code == 200
        assert rs_u.json()["event_dir"] == "_UNSORTED"

    for bad_dir in forbidden_dirs:
        assert not (cart_ctrl.store.root / bad_dir).exists()

    # Pit reassign and move-file
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_arch"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    await pit_ctrl.set_active_event("Manor", season_year=2026)
    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pit_app, client=("127.0.0.1", 50000)),
        base_url="http://pit",
    ) as api:
        for idx, special_ev in enumerate(("_UNSORTED", "_STAGING", "UNMATCHED"), start=1):
            bdir, _ = pit_ctrl.store.ensure_bundle(
                event_code="Manor",
                season_year=2026,
                match_type="Q",
                match_number=idx,
                display_name=f"Q{idx}",
            )
            _seed_file(pit_ctrl.store, bdir, "robot/a.wpilog", f"pa-{idx}".encode())
            _seed_file(pit_ctrl.store, bdir, "robot/b.wpilog", f"pb-{idx}".encode())

            mv = await api.post(
                f"/api/matches/2026_Manor_Q{idx}/move-file",
                json={
                    "relative_path": "robot/a.wpilog",
                    "match_label": f"Q{60 + idx}",
                    "event_code": special_ev,
                },
            )
            assert mv.status_code == 200, mv.text
            assert mv.json()["event_dir"] == "2026_Manor"

            rs = await api.post(
                f"/api/matches/2026_Manor_Q{idx}/reassign",
                json={"bundle_kind": "test", "event_code": special_ev},
            )
            assert rs.status_code == 200, rs.text
            assert rs.json()["event_dir"] == "2026_Manor"
            assert rs.json()["match_dir"].startswith("Test_")

    for bad_dir in forbidden_dirs:
        assert not (pit_ctrl.store.root / bad_dir).exists()


@pytest.mark.asyncio
async def test_pit_self_reassign_preserves_drive_copy_and_ledger_records(tmp_path: Path) -> None:
    deleted_remotes: list[tuple[str, bool]] = []

    async def spy_delete(remote_dest: str, is_dir: bool) -> None:
        deleted_remotes.append((remote_dest, is_dir))

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_arch"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        tba_enabled=False,
        rclone_enabled=True,
        rclone_remote="team118-gdrive:",
        rclone_root_folder="FRC_MatchData",
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg, delete_executor=spy_delete)
    await pit_ctrl.initialize()

    q1_dir, _ = pit_ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
    )
    entry = _seed_file(pit_ctrl.store, q1_dir, "robot/a.wpilog", b"live-match-data")
    await pit_ctrl.ledger.mark_sync_status(
        bundle_id="2026_Manor_Q1",
        relative_path="robot/a.wpilog",
        target="google_drive",
        sha256=entry.sha256,
        status="complete",
    )
    await pit_ctrl.ledger.mark_sync_status(
        bundle_id="2026_Manor_Q1",
        relative_path="robot/a.wpilog",
        target="pit_local",
        sha256=entry.sha256,
        status="complete",
    )

    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pit_app, client=("127.0.0.1", 50000)),
        base_url="http://pit",
    ) as api:
        r1 = await api.post(
            "/api/matches/2026_Manor_Q1/reassign",
            json={"target_bundle_id": "2026_Manor_Q1"},
        )
        assert r1.status_code == 200, r1.text
        r2 = await api.post(
            "/api/matches/2026_Manor_Q1/reassign",
            json={"match_label": "Q1", "event_code": "Manor"},
        )
        assert r2.status_code == 200, r2.text

    assert deleted_remotes == []
    assert (
        await pit_ctrl.ledger.is_synced(
            "2026_Manor_Q1", "robot/a.wpilog", "google_drive", entry.sha256
        )
        is True
    )
    assert (
        await pit_ctrl.ledger.is_synced(
            "2026_Manor_Q1", "robot/a.wpilog", "pit_local", entry.sha256
        )
        is True
    )
    assert pit_ctrl.store.get_bundle("2026_Manor_Q1") is not None

