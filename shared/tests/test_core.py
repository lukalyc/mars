"""Tests for frc_match_core: WPILib filename parser, atomic writer, BundleStore, and TransferLedger."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    StreamingAtomicWriter,
    TransferLedger,
    cleanup_part_files,
    compute_file_sha256,
    is_boot_stub,
    parse_manual_match_label,
    parse_wpilog_filename,
)

_REAL_LOG_DIR_ENV = os.environ.get("MARS_REAL_LOG_DIR", "").strip()
REAL_LOG_DIR = Path(_REAL_LOG_DIR_ENV) if _REAL_LOG_DIR_ENV else None

REAL_COMPETITION_FILENAMES = [
    ("FRC_20260308_154742_TXCLE_Q2.wpilog", True, "TXCLE", "Q", 2),
    ("FRC_20260308_235459.wpilog", False, None, None, None),
    ("FRC_20260309_000716_TXCLE_Q48.wpilog", True, "TXCLE", "Q", 48),
    ("FRC_20260317_040214.wpilog", False, None, None, None),
    ("FRC_20260320_140215.wpilog", False, None, None, None),
    ("FRC_20260320_155713_TXHOU_Q3.wpilog", True, "TXHOU", "Q", 3),
    ("FRC_20260320_182423_TXHOU_Q12.wpilog", True, "TXHOU", "Q", 12),
    ("FRC_20260320_190150_TXHOU_Q16.wpilog", True, "TXHOU", "Q", 16),
    ("FRC_20260320_195007_TXHOU_Q21.wpilog", True, "TXHOU", "Q", 21),
    ("FRC_20260321_195500_TXHOU_E11.wpilog", True, "TXHOU", "E", 11),
    ("FRC_20260329_143001_TXMAN_Q42.wpilog", True, "TXMAN", "Q", 42),
    ("FRC_20260329_164813_TXMAN_Q53.wpilog", True, "TXMAN", "Q", 53),
    ("FRC_20260404_152930_TXCL2_Q65.wpilog", True, "TXCL2", "Q", 65),
    ("FRC_20260404_175724_TXCL2_E1.wpilog", True, "TXCL2", "E", 1),
    ("FRC_20260409_190741_CODE_P6.wpilog", True, "CODE", "P", 6),
    ("FRC_20260409_205939_CODE_P16.wpilog", True, "CODE", "P", 16),
    ("FRC_20260626_213946_TXHOU1_Q23.wpilog", True, "TXHOU1", "Q", 23),
    ("FRC_20260626_214023_TXHOU1_Q23.wpilog", True, "TXHOU1", "Q", 23),
]


@pytest.mark.parametrize(
    ("filename", "expected_fms", "expected_event", "expected_type", "expected_num"),
    REAL_COMPETITION_FILENAMES,
)
def test_parse_real_wpilib_filenames(
    filename: str,
    expected_fms: bool,
    expected_event: str | None,
    expected_type: str | None,
    expected_num: int | None,
) -> None:
    parsed = parse_wpilog_filename(filename)
    assert parsed is not None
    assert parsed.is_fms is expected_fms
    assert parsed.event_code == expected_event
    assert parsed.match_type == expected_type
    assert parsed.match_number == expected_num
    assert parsed.started_at_utc.tzinfo == timezone.utc
    assert parsed.season_year == 2026


def test_parse_real_log_directory_readonly() -> None:
    if REAL_LOG_DIR is None or not REAL_LOG_DIR.is_dir():
        pytest.skip("Set MARS_REAL_LOG_DIR to run against a local competition match-logs directory")

    wpilogs = sorted(p.name for p in REAL_LOG_DIR.glob("*.wpilog"))
    assert len(wpilogs) >= 18
    for name in wpilogs:
        parsed = parse_wpilog_filename(name)
        assert parsed is not None, f"Failed to parse real competition filename: {name}"

    assert parse_wpilog_filename("REV_20260309_191733.revlog") is None
    assert parse_wpilog_filename("field_fault.txt") is None


def test_match_sorting_and_helpers() -> None:
    q2 = parse_wpilog_filename("FRC_20260308_154742_TXCLE_Q2.wpilog")
    q48 = parse_wpilog_filename("FRC_20260309_000716_TXCLE_Q48.wpilog")
    p6 = parse_wpilog_filename("FRC_20260409_190741_CODE_P6.wpilog")
    e1 = parse_wpilog_filename("FRC_20260404_175724_TXCL2_E1.wpilog")
    assert q2 and q48 and p6 and e1
    assert q2.match_id == "Q2"
    assert q2.event_dir == "2026_TXCLE"
    assert q2.match_dir == "Q2"
    assert q2.sort_key() < q48.sort_key()

    nofms = parse_wpilog_filename("FRC_20260320_140215.wpilog")
    assert nofms is not None
    assert nofms.event_dir == "UNMATCHED"
    assert nofms.match_dir == "20260320_140215"

    assert is_boot_stub(12_000) is True
    assert is_boot_stub(60_000) is False
    assert parse_manual_match_label("q42") == ("Q", 42)
    assert parse_manual_match_label(" E11 ") == ("E", 11)
    assert parse_manual_match_label("X99") is None

    w1 = parse_wpilog_filename("WPILIB_20270320_140215_TXHOU_Q42.wpilog")
    w2 = parse_wpilog_filename("WPILIB_20270320_140215_TXHOU_Q42.2.wpilog")
    assert w1 is not None and w2 is not None
    assert w1.is_fms is True and w1.match_id == "Q42" and w1.segment_number == 1
    assert w2.is_fms is True and w2.match_id == "Q42" and w2.segment_number == 2
    assert w1.base_stem == w2.base_stem == "WPILIB_20270320_140215_TXHOU_Q42"

    entry = BundleFileEntry(
        relative_path="robot/WPILIB_20270320_140215_TXHOU_Q42.wpilog",
        category="robot_log",
        source_device="roborio",
        original_filename="WPILIB_20270320_140215_TXHOU_Q42.wpilog",
        size_bytes=123,
        sha256="deadbeef",
    )
    assert entry.fms_replay_number is None
    assert entry.wpilog_segment is None
    assert entry.has_disabled_fms is None
    assert entry.wpilog_duration_seconds is None


def test_streaming_atomic_writer_commit_and_abort(tmp_path: Path) -> None:
    dest = tmp_path / "nested" / "sample.wpilog"
    payload = b"WPILOG_DATA_" * 1000
    with StreamingAtomicWriter(dest, expected_size=len(payload)) as writer:
        writer.write(payload[:4000])
        assert writer.part_path.exists()
        assert not dest.exists()
        writer.write(payload[4000:])

    assert dest.is_file()
    assert not writer.part_path.exists()
    assert writer.sha256 == compute_file_sha256(dest)

    # Size mismatch aborts cleanly
    bad_dest = tmp_path / "nested" / "bad.wpilog"
    with pytest.raises(ValueError, match="Size mismatch"):
        with StreamingAtomicWriter(bad_dest, expected_size=99999) as bad_writer:
            bad_writer.write(b"short")
    assert not bad_dest.exists()
    assert not bad_writer.part_path.exists()

    # Cleanup orphaned .part files
    orphan = tmp_path / "nested" / ".orphan.part"
    orphan.write_bytes(b"123")
    assert cleanup_part_files(tmp_path) == 1
    assert not orphan.exists()


def test_bundle_store_multi_log_and_provisional_merge(tmp_path: Path) -> None:
    store = BundleStore(tmp_path / "archive")

    # Duplicate match logs (reboot pair TXHOU1_Q23) must BOTH be preserved
    bdir, _ = store.ensure_bundle(
        event_code="TXHOU1",
        season_year=2026,
        match_type="Q",
        match_number=23,
        display_name="Q23",
    )
    for fname in (
        "FRC_20260626_213946_TXHOU1_Q23.wpilog",
        "FRC_20260626_214023_TXHOU1_Q23.wpilog",
    ):
        fpath = bdir / "robot" / fname
        with StreamingAtomicWriter(fpath) as w:
            w.write(fname.encode("utf-8") * 100)
        manifest = store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=f"robot/{fname}",
                category="robot_log",
                source_device="roborio-10.1.18.2",
                original_filename=fname,
                size_bytes=fpath.stat().st_size,
                sha256=w.sha256,
                ingested_at=datetime.now(timezone.utc),
            ),
        )

    assert len(manifest.files) == 2
    assert {f.original_filename for f in manifest.files} == {
        "FRC_20260626_213946_TXHOU1_Q23.wpilog",
        "FRC_20260626_214023_TXHOU1_Q23.wpilog",
    }

    # Provisional video-first session merges cleanly into TXMAN_Q42 when FMS log arrives
    prov_dir, prov_manifest = store.ensure_bundle(
        event_code="UNMATCHED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="PROVISIONAL",
        event_dir="UNMATCHED",
        match_dir="PROV_01",
    )
    vpath = prov_dir / "video" / "field_clip.mp4"
    with StreamingAtomicWriter(vpath) as vw:
        vw.write(b"VIDEO_BYTES" * 50)
    store.record_file(
        prov_dir,
        BundleFileEntry(
            relative_path="video/field_clip.mp4",
            category="field_video",
            source_device="android-adb",
            original_filename="VID_001.mp4",
            size_bytes=vpath.stat().st_size,
            sha256=vw.sha256,
        ),
    )

    merged_dir, merged = store.merge_bundle(
        prov_manifest.bundle_id,
        target_event_code="TXMAN",
        target_season_year=2026,
        target_match_type="Q",
        target_match_number=42,
        target_display_name="Q42",
    )
    assert not prov_dir.exists()
    assert (merged_dir / "video" / "field_clip.mp4").is_file()
    assert len(merged.files) == 1
    assert merged.bundle_id == "2026_TXMAN_Q42"


@pytest.mark.asyncio
async def test_transfer_ledger_idempotency(tmp_path: Path) -> None:
    ledger = TransferLedger(tmp_path / "state.db")
    await ledger.init()

    assert not await ledger.is_ingested("roborio", "FRC_20260329_143001_TXMAN_Q42.wpilog", 1024)
    await ledger.mark_ingested(
        source_id="roborio",
        original_name="FRC_20260329_143001_TXMAN_Q42.wpilog",
        size_bytes=1024,
        mtime_epoch=1700000000.0,
        sha256="abc123",
        bundle_id="2026_TXMAN_Q42",
        relative_path="robot/FRC_20260329_143001_TXMAN_Q42.wpilog",
    )
    assert await ledger.is_ingested("roborio", "FRC_20260329_143001_TXMAN_Q42.wpilog", 1024)

    await ledger.mark_sync_status(
        bundle_id="2026_TXMAN_Q42",
        relative_path="robot/FRC_20260329_143001_TXMAN_Q42.wpilog",
        target="google_drive",
        sha256="abc123",
        status="complete",
        increment_attempts=True,
    )
    assert await ledger.is_synced(
        "2026_TXMAN_Q42",
        "robot/FRC_20260329_143001_TXMAN_Q42.wpilog",
        "google_drive",
        "abc123",
    )
    assert not await ledger.is_synced(
        "2026_TXMAN_Q42",
        "robot/FRC_20260329_143001_TXMAN_Q42.wpilog",
        "google_drive",
        "different_hash",
    )


def _make_entry(bdir: Path, rel: str, payload: bytes, *, sort_confidence: str = "verified") -> BundleFileEntry:
    fpath = bdir / rel
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_bytes(payload)
    return BundleFileEntry(
        relative_path=rel,
        category="robot_log",
        source_device="roborio",
        original_filename=Path(rel).name,
        size_bytes=len(payload),
        sha256=compute_file_sha256(fpath),
        sort_confidence=sort_confidence,  # type: ignore[arg-type]
    )


def test_bundle_store_preserves_local_only_and_pending_review(tmp_path: Path) -> None:
    store = BundleStore(tmp_path / "archive")

    # 1) record_file preserves local_only by default on match bundles
    bdir, _ = store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=5,
        display_name="Q5",
        bundle_kind="match",
        drive_approval="local_only",
    )
    m1 = store.record_file(bdir, _make_entry(bdir, "robot/f1.wpilog", b"f1"))
    assert m1.drive_approval == "local_only"

    # Explicit preserve_local_only=False recomputes auto
    m2 = store.record_file(bdir, _make_entry(bdir, "robot/f2.wpilog", b"f2"), preserve_local_only=False)
    assert m2.drive_approval == "auto"

    # Reset back to local_only for move_file/delete_file checks
    m2.drive_approval = "local_only"
    store.save_manifest(bdir, m2)

    # 2) record_file with preserve_approval=True preserves pending_review on match bundles
    pend_dir, _ = store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=6,
        display_name="Q6",
        bundle_kind="match",
        drive_approval="pending_review",
    )
    mp1 = store.record_file(pend_dir, _make_entry(pend_dir, "robot/p1.wpilog", b"p1"), preserve_approval=True)
    assert mp1.drive_approval == "pending_review"
    mp2 = store.record_file(pend_dir, _make_entry(pend_dir, "robot/p2.wpilog", b"p2"), preserve_approval=False)
    assert mp2.drive_approval == "auto"

    # 3) _STAGING always computes pending_review regardless of preserve flags
    stg_dir, stg_m = store.ensure_bundle(
        event_code="_STAGING",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="Staged",
        event_dir="_STAGING",
        match_dir="INBOX",
        bundle_kind="staged",
    )
    stg_m.drive_approval = "local_only"
    store.save_manifest(stg_dir, stg_m)
    stg_after = store.record_file(stg_dir, _make_entry(stg_dir, "robot/s1.wpilog", b"s1"), preserve_local_only=True)
    assert stg_after.drive_approval == "pending_review"

    # 4) move_file preserves local_only on both match source (with remaining files) and match target
    tgt_dir, _ = store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=7,
        display_name="Q7",
        bundle_kind="match",
        drive_approval="local_only",
    )
    store.record_file(tgt_dir, _make_entry(tgt_dir, "robot/existing.wpilog", b"ex"))
    _, moved_tgt_m, pairs = store.move_file(
        "2026_TXMAN_Q5",
        "robot/f1.wpilog",
        target_event_code="TXMAN",
        target_season_year=2026,
        target_match_type="Q",
        target_match_number=7,
        target_display_name="Q7",
        target_bundle_kind="match",
    )
    assert len(pairs) == 1
    assert moved_tgt_m.drive_approval == "local_only"
    src_after_move = store.load_manifest(bdir)
    assert src_after_move is not None
    assert src_after_move.drive_approval == "local_only"

    # 5) delete_file preserves local_only when bundle retains >= 1 file
    assert store.delete_file("2026_TXMAN_Q7", "robot/existing.wpilog") is True
    tgt_after_del = store.load_manifest(tgt_dir)
    assert tgt_after_del is not None
    assert tgt_after_del.drive_approval == "local_only"

    # 6) merge_bundle preserves local_only when target bundle_kind is unchanged, and upgrades test->match to auto
    prov_dir, prov_m = store.ensure_bundle(
        event_code="UNMATCHED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="PROV_02",
        event_dir="UNMATCHED",
        match_dir="PROV_02",
    )
    store.record_file(prov_dir, _make_entry(prov_dir, "robot/p_merge.wpilog", b"pm"))
    _, merged_keep = store.merge_bundle(
        prov_m.bundle_id,
        target_event_code="TXMAN",
        target_season_year=2026,
        target_match_type="Q",
        target_match_number=7,
        target_display_name="Q7",
        target_bundle_kind="match",
    )
    assert merged_keep.drive_approval == "local_only"

    test_dir, test_m = store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="Test 03-29 10:00",
        match_dir="Test_20260329_100000",
        bundle_kind="test",
        drive_approval="local_only",
    )
    store.record_file(test_dir, _make_entry(test_dir, "robot/t_merge.wpilog", b"tm"))
    prov2_dir, prov2_m = store.ensure_bundle(
        event_code="UNMATCHED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="PROV_03",
        event_dir="UNMATCHED",
        match_dir="PROV_03",
    )
    store.record_file(prov2_dir, _make_entry(prov2_dir, "robot/p3.wpilog", b"p3"))
    _, merged_upgrade = store.merge_bundle(
        prov2_m.bundle_id,
        target_event_code="TXMAN",
        target_season_year=2026,
        target_match_type=None,
        target_match_number=None,
        target_display_name="Test 03-29 10:00",
        target_match_dir="Test_20260329_100000",
        target_bundle_kind="match",
    )
    assert merged_upgrade.drive_approval == "auto"



@pytest.mark.asyncio
async def test_transfer_ledger_delete_file_records(tmp_path: Path) -> None:
    ledger = TransferLedger(tmp_path / "state.db")
    await ledger.init()
    try:
        bid = "2026_TXMAN_Q42"
        await ledger.mark_ingested(
            source_id="roborio",
            original_name="a.wpilog",
            size_bytes=10,
            mtime_epoch=1.0,
            sha256="sha-a",
            bundle_id=bid,
            relative_path="robot/a.wpilog",
        )
        for rel, sha in [("robot/a.wpilog", "sha-a"), ("robot/b.wpilog", "sha-b"), ("manifest.json", "sha-m")]:
            for target in ("google_drive", "pit_local"):
                await ledger.mark_sync_status(
                    bundle_id=bid,
                    relative_path=rel,
                    target=target,
                    sha256=sha,
                    status="complete",
                )

        # Target-scoped delete with Windows separator normalization
        await ledger.delete_file_records(bid, r"robot\a.wpilog", target="google_drive")
        assert await ledger.get_sync_status(bid, "robot/a.wpilog", "google_drive") is None
        assert await ledger.get_sync_status(bid, "robot/a.wpilog", "pit_local") == "complete"
        assert await ledger.get_sync_status(bid, "robot/b.wpilog", "google_drive") == "complete"
        assert await ledger.get_sync_status(bid, "manifest.json", "google_drive") == "complete"
        assert await ledger.is_ingested("roborio", "a.wpilog", 10) is True

        # Unscoped delete removes remaining targets for that file while keeping siblings & ingested_files
        await ledger.delete_file_records(bid, "robot/a.wpilog")
        assert await ledger.get_sync_status(bid, "robot/a.wpilog", "pit_local") is None
        assert await ledger.get_sync_status(bid, "robot/b.wpilog", "pit_local") == "complete"
        assert await ledger.get_sync_status(bid, "manifest.json", "pit_local") == "complete"
        assert await ledger.is_ingested("roborio", "a.wpilog", 10) is True
    finally:
        await ledger.close()

