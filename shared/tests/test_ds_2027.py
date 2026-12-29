"""Tests for 2027 DS & Robot `.wpilog` parsing, inspection, and clustering."""

from __future__ import annotations

import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from frc_match_core import (
    StagedFileItem,
    extract_capture_timestamp,
    group_staged_runs,
    inspect_wpilog,
    is_ds_log,
    is_tbd_temp_wpilog,
    is_wpilog_filename,
    is_wpilog_overflow_segment,
    parse_ds_wpilog_filename,
    parse_wpilog_filename,
    wpilog_segment_number,
)
from frc_match_core.wpilog_inspector import (
    _WPILOG_MAGIC,
    _WPILOG_VERSION,
    _pack_start_record,
    _pack_wpilog_record,
)


def _write_wpilog(dest: Path, records: list[bytes]) -> Path:
    raw = b"".join([_WPILOG_MAGIC + struct.pack("<HI", _WPILOG_VERSION, 0), *records])
    dest.write_bytes(raw)
    return dest


def test_parse_ds_2027_standard_and_legacy_formats() -> None:
    # Standard FMS match with replay, fractional seconds, and split segment
    p = parse_ds_wpilog_filename("FIRST_DS_20270320_140215.1234567_FMS_TXHOU_Q_42(1).2.WPILOGXZ")
    assert p is not None
    assert p.is_ds_log is True
    assert p.is_fms is True
    assert p.is_timed is False
    assert p.event_code == "TXHOU"
    assert p.match_type == "Q"
    assert p.match_number == 42
    assert p.match_id == "Q42"
    assert p.replay_number == 1
    assert p.segment_number == 2
    assert p.base_stem == "FIRST_DS_20270320_140215.1234567_FMS_TXHOU_Q_42(1)"
    assert p.started_at_utc == datetime(2027, 3, 20, 14, 2, 15, 123456, tzinfo=timezone.utc)
    assert p.event_dir == "2027_TXHOU"
    assert p.match_dir == "Q42"

    # Standard FMS without replay or fraction
    p_plain = parse_ds_wpilog_filename("FIRST_DS_20270320_140215_FMS_TXHOU_E_3.wpilog")
    assert p_plain is not None
    assert p_plain.is_fms is True
    assert p_plain.match_id == "E3"
    assert p_plain.replay_number == 0
    assert p_plain.segment_number == 1
    assert p_plain.base_stem == "FIRST_DS_20270320_140215_FMS_TXHOU_E_3"

    # Standard bare timestamp + split segment vs millisecond fraction
    p_seg = parse_ds_wpilog_filename("FIRST_DS_20270320_140215.2.wpilog")
    assert p_seg is not None
    assert p_seg.is_fms is False
    assert p_seg.segment_number == 2
    assert p_seg.base_stem == "FIRST_DS_20270320_140215"

    p_ms = parse_ds_wpilog_filename("FIRST_DS_20270320_140215.123.wpilog")
    assert p_ms is not None
    assert p_ms.segment_number == 1
    assert p_ms.started_at_utc.microsecond == 123000
    assert p_ms.base_stem == "FIRST_DS_20270320_140215.123"

    p_ms_seg = parse_ds_wpilog_filename("FIRST_DS_20270320_140215.123.2.wpilog")
    assert p_ms_seg is not None
    assert p_ms_seg.segment_number == 2
    assert p_ms_seg.started_at_utc.microsecond == 123000
    assert p_ms_seg.base_stem == "FIRST_DS_20270320_140215.123"

    # Standard TIMED and non-FMS match types (N, T, match_number == 0)
    p_timed = parse_ds_wpilog_filename("FIRST_DS_20270320_140215_TIMED_Practice Field_P_3.wpilog")
    assert p_timed is not None
    assert p_timed.is_ds_log is True
    assert p_timed.is_timed is True
    assert p_timed.is_fms is False
    assert p_timed.match_id is None
    assert p_timed.event_code == "PRACTICE FIELD"
    assert p_timed.match_number == 3
    assert p_timed.event_dir == "UNMATCHED"
    assert p_timed.match_dir == "20270320_140215"

    for fname in (
        "FIRST_DS_20270320_140215_FMS_TXHOU_N_0.wpilog",
        "FIRST_DS_20270320_140215_FMS_TXHOU_T_1.wpilog",
        "FIRST_DS_20270320_140215_FMS_TXHOU_Q_0.wpilog",
    ):
        non_fms = parse_ds_wpilog_filename(fname)
        assert non_fms is not None
        assert non_fms.is_ds_log is True
        assert non_fms.is_fms is False
        assert non_fms.match_id is None
        assert non_fms.event_dir == "UNMATCHED"

    # Legacy match-first beta format
    p_leg = parse_ds_wpilog_filename("FIRST_DS_FMS_TXHOU_P_6(2)_20270320_140215.500.3.wpilog")
    assert p_leg is not None
    assert p_leg.is_ds_log is True
    assert p_leg.is_fms is True
    assert p_leg.event_code == "TXHOU"
    assert p_leg.match_id == "P6"
    assert p_leg.replay_number == 2
    assert p_leg.segment_number == 3
    assert p_leg.started_at_utc == datetime(2027, 3, 20, 14, 2, 15, 500000, tzinfo=timezone.utc)
    assert p_leg.base_stem == "FIRST_DS_FMS_TXHOU_P_6(2)_20270320_140215.500"

    # Invalid calendar dates return None
    assert parse_ds_wpilog_filename("FIRST_DS_20271301_140215.wpilog") is None
    assert parse_ds_wpilog_filename("FIRST_DS_20270230_140215_FMS_TXHOU_Q_1.wpilog") is None
    assert parse_ds_wpilog_filename("FIRST_DS_20270320_250215.wpilog") is None

    # Robot parser keeps returning None for FIRST_DS_*
    assert parse_wpilog_filename("FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog") is None


def test_ds_helpers_wpilib_prefix_segments_and_timestamps() -> None:
    assert is_ds_log("FIRST_DS_20270320_140215.wpilog") is True
    assert is_ds_log("FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.WPILOGXZ") is True
    assert is_ds_log("2026_03_29 14_30_00.dslog") is True
    assert is_ds_log("2026_03_29 14_30_00.dsevents") is True
    assert is_ds_log("FRC_20270320_140215_TXHOU_Q42.wpilog") is False
    assert is_ds_log("WPILIB_20270320_140215_TXHOU_Q42.wpilog") is False

    assert is_wpilog_filename("WPILIB_20270320_140215_TXHOU_Q42.2.wpilog") is True
    assert is_tbd_temp_wpilog("WPILIB_TBD_9876.wpilog") is True
    assert is_tbd_temp_wpilog("WPILIB_TBD_9876.2.wpilogxz") is True
    assert is_tbd_temp_wpilog("FRC_TBD_9876.wpilogxz") is True

    # Segment helpers
    assert wpilog_segment_number("WPILIB_20270320_140215_TXHOU_Q42.wpilog") == 1
    assert is_wpilog_overflow_segment("WPILIB_20270320_140215_TXHOU_Q42.wpilog") is False
    assert wpilog_segment_number("WPILIB_20270320_140215_TXHOU_Q42.2.wpilog") == 2
    assert is_wpilog_overflow_segment("WPILIB_20270320_140215_TXHOU_Q42.2.wpilog") is True
    assert wpilog_segment_number("FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.3.wpilogxz") == 3
    assert is_wpilog_overflow_segment("FIRST_DS_20270320_140215.123.wpilog") is False
    assert wpilog_segment_number("clip.2.mp4") == 1
    assert is_wpilog_overflow_segment("clip.2.mp4") is False

    # Robot WPILIB_ fractional + split segment shares base_stem
    r1 = parse_wpilog_filename("WPILIB_20270320_140215.250_TXHOU_Q42.wpilog")
    r2 = parse_wpilog_filename("WPILIB_20270320_140215.250_TXHOU_Q42.2.wpilogxz")
    assert r1 is not None and r2 is not None
    assert r1.base_stem == r2.base_stem == "WPILIB_20270320_140215.250_TXHOU_Q42"
    assert r1.started_at_utc.microsecond == 250000
    assert r2.segment_number == 2

    # extract_capture_timestamp prioritizes DS wpilog UTC with ds_wpilog_filename source
    ds_ts, ds_src = extract_capture_timestamp("FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog")
    assert ds_src == "ds_wpilog_filename"
    assert ds_ts == datetime(2027, 3, 20, 14, 2, 15, tzinfo=timezone.utc)

    rob_ts, rob_src = extract_capture_timestamp("WPILIB_20270320_140215_TXHOU_Q42.2.wpilog")
    assert rob_src == "wpilog_filename"
    assert rob_ts == datetime(2027, 3, 20, 14, 2, 15, tzinfo=timezone.utc)


def test_inspect_2027_ds_status_word_robot_state_and_protobuf_fail_open(tmp_path: Path) -> None:
    # 1) Raw integer StatusWord + unknown protobuf ControlData (must fail open & ignore 0x010 brownout)
    log_raw = _write_wpilog(
        tmp_path / "ds_raw_status.wpilog",
        [
            _pack_start_record(1, "DS:/Dscomm/Status/Robot/StatusWord", "uint32"),
            _pack_start_record(2, "DS:/Dscomm/Control/Robot/ControlData", "proto:wpi.dscomm.ControlData"),
            _pack_wpilog_record(2, 0, b"\x08\x96\x01\xff\xfe\xfd"),  # arbitrary protobuf bytes
            _pack_wpilog_record(1, 0, struct.pack("<I", 0x010)),  # brownout bit only -> NOT fms, NOT enabled
            _pack_wpilog_record(1, 1_000_000, struct.pack("<I", 0x004 | 0x001 | 0x010)),  # auto + enabled + brownout
            _pack_wpilog_record(1, 16_000_000, struct.pack("<I", 0x004 | 0x002)),  # teleop + enabled
            _pack_wpilog_record(1, 26_000_000, struct.pack("<I", 0x004 | 0x003)),  # utility/test + enabled
            _pack_wpilog_record(1, 30_000_000, struct.pack("<I", 0x004 | 0x002 | 0x008)),  # estop cuts enabled
            _pack_wpilog_record(1, 40_000_000, struct.pack("<I", 0x000)),
        ],
    )
    info_raw = inspect_wpilog(log_raw)
    assert info_raw.valid_wpilog is True
    assert info_raw.was_enabled is True
    assert info_raw.had_autonomous is True
    assert info_raw.had_teleop is True
    assert info_raw.had_test is True
    assert info_raw.enabled_duration_seconds == 29.0
    assert info_raw.fms_attached is None  # brownout 0x010 must NOT set fms_attached
    assert info_raw.has_disabled_fms is False

    # 2) Dynamic #104 struct:StatusWord with non-zero offset + enum struct:RobotState
    status_schema = b"uint16 seq; uint8 mode:2; bool enabled:1; bool estop:1; bool brownout:1; uint8 pad:3;"
    state_schema = b"enum { kDisabled = 0, kAuto = 1, kTeleop = 2, kUtility = 3 } uint8 state;"
    log_dyn = _write_wpilog(
        tmp_path / "ds_dynamic_structs.wpilog",
        [
            _pack_start_record(1, "/.schema/struct:StatusWord", "structschema"),
            _pack_start_record(2, "/.schema/struct:RobotState", "structschema"),
            _pack_start_record(3, "DS:/Dscomm/Status/Robot/StatusWord", "struct:StatusWord"),
            _pack_start_record(4, "DS:/Dscomm/Status/DriverStation/RobotState", "struct:RobotState"),
            _pack_wpilog_record(1, 0, status_schema),
            _pack_wpilog_record(2, 0, state_schema),
            _pack_wpilog_record(3, 0, struct.pack("<HB", 1, 0x02)),  # disabled with teleop selected
            _pack_wpilog_record(4, 0, struct.pack("<B", 2)),  # kTeleop while StatusWord disabled -> stays disabled
            _pack_wpilog_record(3, 2_000_000, struct.pack("<HB", 2, 0x01 | 0x04)),  # auto enabled
            _pack_wpilog_record(3, 7_000_000, struct.pack("<HB", 3, 0x02 | 0x04)),  # teleop enabled
            _pack_wpilog_record(3, 12_000_000, struct.pack("<HB", 4, 0x00)),  # disabled
        ],
    )
    info_dyn = inspect_wpilog(log_dyn)
    assert info_dyn.valid_wpilog is True
    assert info_dyn.was_enabled is True
    assert info_dyn.had_autonomous is True
    assert info_dyn.had_teleop is True
    assert info_dyn.had_test is False
    assert info_dyn.enabled_duration_seconds == 10.0

    # 3) RobotState-only disabled log with FMSAttached=True -> has_disabled_fms=True
    log_rs_dis = _write_wpilog(
        tmp_path / "rs_only_disabled.wpilog",
        [
            _pack_start_record(1, "DS:/Dscomm/Status/DriverStation/RobotState", "int32"),
            _pack_start_record(2, "DS:/DriverStation/FMSAttached", "boolean"),
            _pack_wpilog_record(2, 0, b"\x01"),
            _pack_wpilog_record(1, 0, struct.pack("<i", 0)),
            _pack_wpilog_record(1, 5_000_000, struct.pack("<i", 0)),
        ],
    )
    info_rs_dis = inspect_wpilog(log_rs_dis)
    assert info_rs_dis.was_enabled is False
    assert info_rs_dis.fms_attached is True
    assert info_rs_dis.has_disabled_fms is True

    # 4) Dynamic compact 1-byte struct:ControlWord + DriverStation/{EventName,MatchType,MatchNumber}
    cw_schema = b"bool enabled:1; uint8 mode:2; bool estop:1; bool fms_attached:1; uint8 pad:3;"
    log_cw_dyn = _write_wpilog(
        tmp_path / "cw_dynamic_compact.wpilog",
        [
            _pack_start_record(1, "/.schema/struct:ControlWord", "structschema"),
            _pack_start_record(2, "NT:/DriverStation/ControlWord", "struct:ControlWord"),
            _pack_start_record(3, "NT:/DriverStation/EventName", "string"),
            _pack_start_record(4, "NT:/DriverStation/MatchType", "string"),
            _pack_start_record(5, "NT:/DriverStation/MatchNumber", "int32"),
            _pack_wpilog_record(1, 0, cw_schema),
            _pack_wpilog_record(3, 0, b"TXHOU"),
            _pack_wpilog_record(4, 0, b"Elimination"),
            _pack_wpilog_record(5, 0, struct.pack("<i", 1)),
            _pack_wpilog_record(2, 1_000_000, struct.pack("<B", 1 | (1 << 1) | (1 << 4))),  # enabled, auto, fms
            _pack_wpilog_record(2, 6_000_000, struct.pack("<B", 1 << 4)),  # disabled, fms
        ],
    )
    info_cw_dyn = inspect_wpilog(log_cw_dyn)
    assert info_cw_dyn.was_enabled is True
    assert info_cw_dyn.had_autonomous is True
    assert info_cw_dyn.fms_attached is True
    assert info_cw_dyn.fms_match_label == "E1"
    assert info_cw_dyn.enabled_duration_seconds == 5.0
    assert info_cw_dyn.has_disabled_fms is False

    # 5) MatchType/MatchNumber suppressed when fms_attached is False
    log_nofms_label = _write_wpilog(
        tmp_path / "nofms_label.wpilog",
        [
            _pack_start_record(1, "NT:/DriverStation/FMSAttached", "boolean"),
            _pack_start_record(2, "NT:/DriverStation/MatchType", "int32"),
            _pack_start_record(3, "NT:/DriverStation/MatchNumber", "int32"),
            _pack_wpilog_record(1, 0, b"\x00"),
            _pack_wpilog_record(2, 0, struct.pack("<i", 1)),
            _pack_wpilog_record(3, 0, struct.pack("<i", 3)),
        ],
    )
    info_nofms = inspect_wpilog(log_nofms_label)
    assert info_nofms.fms_attached is False
    assert info_nofms.fms_match_label is None
    assert info_nofms.has_disabled_fms is False


def test_clustering_ds_fms_replays_skewed_rtc_and_split_segments() -> None:
    now = datetime(2027, 3, 20, 15, 0, 0, tzinfo=timezone.utc)
    t_r0 = now - timedelta(minutes=25)
    t_r1 = now - timedelta(minutes=5)

    files = [
        # DS-only FMS mismatch (Q12)
        StagedFileItem(
            relative_path="ds/FIRST_DS_20270320_141000_FMS_TXHOU_Q_12.wpilog",
            original_filename="FIRST_DS_20270320_141000_FMS_TXHOU_Q_12.wpilog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=50_000,
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=148.0,
            wpilog_had_auto=True,
            wpilog_had_teleop=True,
        ),
        # Q42 Replay 0 DS log + rotated .2.wpilog segment (overlapping enabled seconds must NOT double-count)
        StagedFileItem(
            relative_path="ds/FIRST_DS_20270320_143500_FMS_TXHOU_Q_42.wpilog",
            original_filename="FIRST_DS_20270320_143500_FMS_TXHOU_Q_42.wpilog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=60_000,
            captured_at=t_r0,
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=150.0,
        ),
        StagedFileItem(
            relative_path="ds/FIRST_DS_20270320_143500_FMS_TXHOU_Q_42.2.wpilog",
            original_filename="FIRST_DS_20270320_143500_FMS_TXHOU_Q_42.2.wpilog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=20_000,
            captured_at=t_r0 + timedelta(seconds=120),
            wpilog_was_enabled=False,
            wpilog_enabled_seconds=150.0,
        ),
        # Q42 Replay 1 DS log (must stay separate from Replay 0!)
        StagedFileItem(
            relative_path="ds/FIRST_DS_20270320_145500_FMS_TXHOU_Q_42(1).wpilog",
            original_filename="FIRST_DS_20270320_145500_FMS_TXHOU_Q_42(1).wpilog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=65_000,
            captured_at=t_r1,
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=149.0,
        ),
        # Robot log for Q42 Replay 1 (closest timestamp, plus disabled .2.wpilog cooldown with newer ts)
        StagedFileItem(
            relative_path="robot/WPILIB_20270320_145505_TXHOU_Q42.wpilog",
            original_filename="WPILIB_20270320_145505_TXHOU_Q42.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=100_000,
            captured_at=t_r1 + timedelta(seconds=5),
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=140.0,
        ),
        StagedFileItem(
            relative_path="robot/WPILIB_20270320_145505_TXHOU_Q42.2.wpilog",
            original_filename="WPILIB_20270320_145505_TXHOU_Q42.2.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=15_000,
            captured_at=t_r1 + timedelta(seconds=300),
            wpilog_was_enabled=False,
            wpilog_enabled_seconds=0.0,
        ),
        # Robot log with skewed RTC merges into Q42 Replay 0 by FMS label (closer than Replay 1)
        StagedFileItem(
            relative_path="robot/WPILIB_20260101_000010_TXHOU_Q42.wpilog",
            original_filename="WPILIB_20260101_000010_TXHOU_Q42.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=90_000,
            captured_at=datetime(2026, 1, 1, 0, 0, 10, tzinfo=timezone.utc),
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=120.0,
        ),
        # Non-FMS robot run + disabled .2.wpilog overflow > 240s later must stay together
        StagedFileItem(
            relative_path="robot/WPILIB_20270320_130000.wpilog",
            original_filename="WPILIB_20270320_130000.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=40_000,
            captured_at=now - timedelta(hours=2),
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=35.0,
        ),
        StagedFileItem(
            relative_path="robot/WPILIB_20270320_130000.2.wpilog",
            original_filename="WPILIB_20270320_130000.2.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=10_000,
            captured_at=now - timedelta(hours=2) + timedelta(seconds=600),
            wpilog_was_enabled=False,
            wpilog_enabled_seconds=0.0,
        ),
        # TIMED DS log must NOT seed an fms_match cluster
        StagedFileItem(
            relative_path="ds/FIRST_DS_20270320_120000_TIMED_Practice_P_3.wpilog",
            original_filename="FIRST_DS_20270320_120000_TIMED_Practice_P_3.wpilog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=30_000,
            captured_at=now - timedelta(hours=3),
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=45.0,
        ),
    ]

    groups = group_staged_runs(files, active_match_label="Q42", now=now)

    q12 = next(g for g in groups if g.suggested_match_label == "Q12")
    assert q12.group_kind == "fms_match"
    assert q12.is_mismatch is True
    assert q12.reason == "DS FMS log says Q12, Active Match is Q42"
    assert q12.enabled_seconds == pytest.approx(148.0)

    q42_groups = [g for g in groups if g.suggested_match_label == "Q42"]
    assert len(q42_groups) == 2

    q42_r0 = next(g for g in q42_groups if g.replay_number == 0)
    assert q42_r0.matches_active is True
    assert len(q42_r0.files) == 3  # 2 rotated DS segments + skewed-RTC robot log
    assert q42_r0.enabled_seconds == pytest.approx(150.0)  # max(robot=120, ds=150), NOT 420
    assert q42_r0.timestamp_utc == t_r0 + timedelta(seconds=120)

    q42_r1 = next(g for g in q42_groups if g.replay_number == 1)
    assert q42_r1.matches_active is True
    assert len(q42_r1.files) == 3  # DS replay 1 + robot primary + disabled .2.wpilog cooldown
    assert q42_r1.was_enabled is True
    assert q42_r1.enabled_seconds == pytest.approx(149.0)  # max(robot=140, ds=149), NOT 289

    non_fms = next(g for g in groups if g.group_kind == "non_fms_run")
    assert len(non_fms.files) == 2
    assert non_fms.was_enabled is True
    assert non_fms.enabled_seconds == pytest.approx(35.0)

    timed_group = next(g for g in groups if g.group_kind == "ds_only")
    assert timed_group.suggested_match_label is None
    assert timed_group.enabled_seconds == pytest.approx(45.0)
