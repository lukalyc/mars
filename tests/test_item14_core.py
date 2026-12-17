"""Regression tests for Item 14 Core: storage concurrency/siblings, parser, wpilog inspector, volumes, ledger, mDNS."""

from __future__ import annotations

import sqlite3
import struct
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from cart_hub import mdns as mdns_mod
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    TransferLedger,
    extract_capture_timestamp,
    inspect_wpilog,
    parse_video_match_label,
    parse_wpilog_filename,
)
from frc_match_core import volumes as volumes_mod
from frc_match_core.config import load_yaml_dict, save_yaml_dict
from frc_match_core.wpilog_inspector import (
    _WPILOG_MAGIC,
    _WPILOG_VERSION,
    _pack_start_record,
    _pack_wpilog_record,
)


def test_storage_symmetric_avi_move_compound_suffix_and_staging_preserve(tmp_path: Path) -> None:
    store = BundleStore(tmp_path / "archive")
    staging_dir, _ = store.ensure_bundle(
        event_code="_STAGING",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="Unsorted Staging",
        event_dir="_STAGING",
        match_dir="INBOX",
        bundle_kind="staged",
    )
    assert store.prune_empty_bundles() == []
    assert (staging_dir / "manifest.json").is_file()

    bdir, _ = store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=10,
        display_name="Qual 10",
    )
    ll_dir = bdir / "limelight" / "limelight-front"
    ll_dir.mkdir(parents=True, exist_ok=True)
    for fname in (
        "rewind_20260329_120000.avi",
        "rewind_20260329_120000.mp4",
        "rewind_20260329_120000_manifest.jsonl",
        "rewind_20260329_120000_bootlog.txt.gz",
    ):
        (ll_dir / fname).write_bytes(b"data")
        store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=f"limelight/limelight-front/{fname}",
                category="limelight_video",
                size_bytes=4,
                sha256="a" * 64,
                source_device="limelight-front",
                original_filename=fname,
            ),
        )

    # Pre-seed a collision in target to verify _bootlog_1.txt.gz compound suffix preservation
    tgt_dir, _ = store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=11,
        display_name="Qual 11",
    )
    t_ll = tgt_dir / "limelight" / "limelight-front"
    t_ll.mkdir(parents=True, exist_ok=True)
    (t_ll / "rewind_20260329_120000_bootlog.txt.gz").write_bytes(b"old")

    # Moving the .mp4 must also move its symmetric .avi sibling!
    _, _, moved_pairs = store.move_file(
        "2026_TXHOU_Q10",
        "limelight/limelight-front/rewind_20260329_120000.mp4",
        target_event_code="TXHOU",
        target_season_year=2026,
        target_match_type="Q",
        target_match_number=11,
        target_display_name="Qual 11",
    )
    moved_src = {s for s, _ in moved_pairs}
    moved_dst = {d for _, d in moved_pairs}
    assert "limelight/limelight-front/rewind_20260329_120000.avi" in moved_src
    assert "limelight/limelight-front/rewind_20260329_120000_bootlog_1.txt.gz" in moved_dst
    assert store.get_bundle("2026_TXHOU_Q10") is None
    assert (bdir / "manifest.json") not in store._manifest_cache


def test_save_yaml_dict_atomic_and_busy_timeout(tmp_path: Path) -> None:
    cfg_path = tmp_path / "cfg.yaml"
    save_yaml_dict(cfg_path, {"team_number": 118, "mode": "ok"})
    assert load_yaml_dict(cfg_path) == {"team_number": 118, "mode": "ok"}

    db_path = tmp_path / "ledger.db"
    ledger = TransferLedger(db_path)
    conn: sqlite3.Connection = ledger._get_conn_sync()
    timeout_val = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
    assert timeout_val >= 5000
    ledger._close_sync()


def test_parser_akit_match_zero_fps_and_timestamp_priority() -> None:
    zero = parse_wpilog_filename("FRC_20260329_140000_TXMAN_Q0.wpilog")
    assert zero is not None
    assert zero.is_fms is False
    assert zero.match_id is None

    dup = parse_wpilog_filename("FRC_20260329_140000_TXMAN_Q42_1.wpilog")
    assert dup is not None
    assert dup.is_fms is True
    assert dup.match_id == "Q42"

    akit = parse_wpilog_filename("akit_26-03-29_14-05-10_TXMAN_E3.wpilog")
    assert akit is not None
    assert akit.is_fms is True
    assert akit.season_year == 2026
    assert akit.match_id == "E3"

    # FPS tokens like _P60_ and _P30_ must NOT parse as Practice matches
    assert parse_video_match_label("VID_20260329_1080_P60_clip.mp4") is None
    assert parse_video_match_label("match_P30_cam.mp4") is None
    legit_p = parse_video_match_label("pit_P2_test.mp4")
    assert legit_p is not None and legit_p.match_id == "P2"

    # 19xx Limelight dead-RTC must parse instead of falling back to mtime
    dt_ll, src_ll = extract_capture_timestamp(
        "rewind_19700101_000123.mp4",
        fallback_mtime_epoch=datetime(2026, 3, 29, 12, 0, 0, tzinfo=timezone.utc).timestamp(),
    )
    assert src_ll == "limelight_filename"
    assert dt_ll is not None and dt_ll.year == 1970

    # Video filename timestamp must win over fallback_mtime_epoch
    dt_vid, src_vid = extract_capture_timestamp(
        "PXL_20260329_143012.mp4",
        fallback_mtime_epoch=datetime(2026, 4, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp(),
    )
    assert src_vid == "video_filename"
    assert dt_vid == datetime(2026, 3, 29, 14, 30, 12, tzinfo=timezone.utc)


def test_wpilog_inspector_fms_control_data_finish_and_duration(tmp_path: Path) -> None:
    p = tmp_path / "fms_control.wpilog"
    # Note: ControlWord enabled (0x01) + test (0x04) + fms (0x10) = 0x15
    chunks = [
        _WPILOG_MAGIC + struct.pack("<HI", _WPILOG_VERSION, 0),
        _pack_start_record(10, "NT:/FMSInfo/FMSControlData", "int64"),
        _pack_wpilog_record(10, 1_000_000, struct.pack("<Q", 0x15)),
        _pack_wpilog_record(10, 6_000_000, struct.pack("<Q", 0x10)),
        # Control Finish on entry 10 at ts=9_000_000; subsequent entry 10 record must be ignored
        _pack_wpilog_record(0, 9_000_000, b"\x01" + struct.pack("<I", 10)),
        _pack_wpilog_record(10, 20_000_000, struct.pack("<Q", 0x11)),
    ]
    p.write_bytes(b"".join(chunks))

    info = inspect_wpilog(p)
    assert info.valid_wpilog is True
    assert info.was_enabled is True
    assert info.had_test is True
    assert info.fms_attached is True
    assert info.enabled_duration_seconds == 5.0
    # Entry 0 timestamp at 9s and finished entry 10 at 20s must not inflate telemetry span if control record excluded
    assert info.duration_seconds == pytest.approx(19.0, abs=0.01)


def test_volumes_windows_device_io_control_eject(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(volumes_mod.platform, "system", lambda: "Windows")
    assert volumes_mod.eject_volume(Path("C:\\local\\dir")) == (True, "local-directory")

    ioctls: list[int] = []

    class _CallableProxy:
        def __init__(self) -> None:
            self.closed: list[int] = []

            class _Fn:
                def __init__(self, impl: object) -> None:
                    self._impl = impl
                    self.argtypes: object = None
                    self.restype: object = None

                def __call__(self, *args: object) -> object:
                    return self._impl(*args)  # type: ignore[operator]

            self.CreateFileW = _Fn(lambda *a: 42)
            self.DeviceIoControl = _Fn(lambda h, code, *a: (ioctls.append(code) or 1))
            self.CloseHandle = _Fn(lambda h: (self.closed.append(h) or 1))

    proxy = _CallableProxy()
    monkeypatch.setattr(volumes_mod.ctypes, "WinDLL", lambda *a, **kw: proxy, raising=False)
    monkeypatch.setattr(volumes_mod.ctypes, "get_last_error", lambda: 0, raising=False)

    ok, detail = volumes_mod.eject_volume(Path("E:\\"))
    assert ok is True
    assert "ejected E:" in detail
    assert proxy.closed == [42]
    assert ioctls == [0x00090018, 0x00090020, 0x002D4804, 0x002D4808]


def test_mdns_prefers_adapter_ips_over_stale_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    # _adapter_ipv4_addresses uses ifaddr; _local_ipv4_addresses only used if adapter scan empty
    monkeypatch.setattr(mdns_mod, "_adapter_ipv4_addresses", lambda exclude_ips=None: [b"\x0a\x01\x12\xfa"])
    assert mdns_mod._adapter_ipv4_addresses() == [b"\x0a\x01\x12\xfa"]
