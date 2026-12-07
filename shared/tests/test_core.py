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


def test_streaming_atomic_writer_commit_and_abort(tmp_path: Path) -> None:
    dest = tmp_path / "nested" / "sample.wpilog"
    payload = b"WPILOG_DATA_" * 1000
    with StreamingAtomicWriter(dest, expected_size=len(payload)) as writer:
        writer.write(payload[:4000])
        assert (dest.parent / f".{dest.name}.part").exists()
        assert not dest.exists()
        writer.write(payload[4000:])

    assert dest.is_file()
    assert not (dest.parent / f".{dest.name}.part").exists()
    assert writer.sha256 == compute_file_sha256(dest)

    # Size mismatch aborts cleanly
    bad_dest = tmp_path / "nested" / "bad.wpilog"
    with pytest.raises(ValueError, match="Size mismatch"):
        with StreamingAtomicWriter(bad_dest, expected_size=99999) as writer:
            writer.write(b"short")
    assert not bad_dest.exists()
    assert not (bad_dest.parent / f".{bad_dest.name}.part").exists()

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
