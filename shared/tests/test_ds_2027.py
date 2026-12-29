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
    assert q42_r0.timestamp_utc == t_r0  # Disabled overflow segment does not shift match anchor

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


def test_review_fixes_parser_and_inspector(tmp_path: Path) -> None:
    # P3: event_code rejects path separators
    assert parse_ds_wpilog_filename("FIRST_DS_20270320_140215_FMS_TX/HOU_Q_42.wpilog") is None
    assert parse_ds_wpilog_filename("FIRST_DS_FMS_TX\\HOU_Q_42_20270320_140215.wpilog") is None

    # P1: dynamic struct estop:1 before enum mode:2 preserves estop=True
    estop_schema = b"bool enabled:1; bool estop:1; enum { kDisabled = 0, kAuto = 1, kTeleop = 2 } uint8 mode:2; uint8 pad:4;"
    log_estop = _write_wpilog(
        tmp_path / "dyn_estop.wpilog",
        [
            _pack_start_record(1, "/.schema/struct:StatusWord", "structschema"),
            _pack_start_record(2, "DS:/Dscomm/Status/Robot/StatusWord", "struct:StatusWord"),
            _pack_wpilog_record(1, 0, estop_schema),
            # enabled=1, estop=1, mode=2 (kTeleop): must stay disabled (e-stopped)
            _pack_wpilog_record(2, 1_000_000, struct.pack("<B", 0x01 | 0x02 | (2 << 2))),
            _pack_wpilog_record(2, 5_000_000, struct.pack("<B", 0x00)),
        ],
    )
    info_estop = inspect_wpilog(log_estop)
    assert info_estop.was_enabled is False
    assert info_estop.enabled_duration_seconds == 0.0

    # P1/P2: proto StatusWord does NOT suppress int32 RobotState enabled detection
    log_proto_sw = _write_wpilog(
        tmp_path / "proto_sw_with_rs.wpilog",
        [
            _pack_start_record(1, "DS:/Dscomm/Status/Robot/StatusWord", "proto:wpi.StatusWord"),
            _pack_start_record(2, "DS:/Dscomm/Status/DriverStation/RobotState", "int32"),
            _pack_start_record(3, "DS:/DriverStation/FMSAttached", "boolean"),
            _pack_wpilog_record(3, 0, b"\x01"),
            _pack_wpilog_record(1, 0, b"\x08\x01\x10\x02"),
            _pack_wpilog_record(2, 1_000_000, struct.pack("<i", 2)),  # teleop enabled
            _pack_wpilog_record(2, 6_000_000, struct.pack("<i", 0)),  # disabled
        ],
    )
    info_proto_sw = inspect_wpilog(log_proto_sw)
    assert info_proto_sw.valid_wpilog is True
    assert info_proto_sw.was_enabled is True
    assert info_proto_sw.had_teleop is True
    assert info_proto_sw.enabled_duration_seconds == 5.0
    assert info_proto_sw.has_disabled_fms is False

    # P1/P2: RobotState 0..3 does NOT clear cur_estop=True set by StatusWord
    log_rs_estop = _write_wpilog(
        tmp_path / "rs_no_clear_estop.wpilog",
        [
            _pack_start_record(1, "DS:/Dscomm/Status/Robot/StatusWord", "uint32"),
            _pack_start_record(2, "DS:/Dscomm/Status/DriverStation/RobotState", "int32"),
            _pack_wpilog_record(1, 0, struct.pack("<I", 0x004 | 0x008)),  # estop latched
            _pack_wpilog_record(2, 1_000_000, struct.pack("<i", 2)),  # must NOT clear estop
            _pack_wpilog_record(1, 5_000_000, struct.pack("<I", 0x004 | 0x008 | 0x002)),
        ],
    )
    info_rs_estop = inspect_wpilog(log_rs_estop)
    assert info_rs_estop.was_enabled is False

    # P2: schema-less struct StatusWord/RobotState and proto control_ids/systemcore fail open
    log_fail_open = _write_wpilog(
        tmp_path / "fail_open.wpilog",
        [
            _pack_start_record(1, "DS:/Dscomm/Status/Robot/StatusWord", "struct:StatusWord"),
            _pack_start_record(2, "DS:/Dscomm/Status/DriverStation/RobotState", "struct:RobotState"),
            _pack_start_record(3, "NT:/DriverStation/ControlWord", "proto:wpi.ControlWord"),
            _pack_start_record(4, "/Systemcore/Netcomm/Control/ControlData", "proto:wpi.ControlData"),
            _pack_wpilog_record(1, 1_000_000, b"\x04\x00\x00\x00"),
            _pack_wpilog_record(2, 2_000_000, b"\x01\x00\x00\x00"),
            _pack_wpilog_record(3, 3_000_000, b"\x08\x01\x10\x01"),
            _pack_wpilog_record(4, 4_000_000, b"\x08\x02\x10\x01"),
        ],
    )
    info_fo = inspect_wpilog(log_fail_open)
    assert info_fo.valid_wpilog is True
    assert info_fo.was_enabled is None
    assert info_fo.fms_attached is None

    # P2: NT:/enabled, /enabled, NT:/test, NT:/fms must NOT collide with legacy DS:* entries
    log_nt_collision = _write_wpilog(
        tmp_path / "nt_collision.wpilog",
        [
            _pack_start_record(1, "NT:/enabled", "boolean"),
            _pack_start_record(2, "/enabled", "boolean"),
            _pack_start_record(3, "NT:/test", "boolean"),
            _pack_start_record(4, "NT:/fms", "boolean"),
            _pack_wpilog_record(1, 1_000_000, b"\x01"),
            _pack_wpilog_record(2, 2_000_000, b"\x01"),
            _pack_wpilog_record(3, 3_000_000, b"\x01"),
            _pack_wpilog_record(4, 4_000_000, b"\x01"),
        ],
    )
    info_coll = inspect_wpilog(log_nt_collision)
    assert info_coll.valid_wpilog is True
    assert info_coll.was_enabled is None
    assert info_coll.had_test is False
    assert info_coll.fms_attached is None

    # P1: fms_match_label requires fms_attached is True (None must suppress)
    log_unknown_fms = _write_wpilog(
        tmp_path / "unknown_fms.wpilog",
        [
            _pack_start_record(1, "NT:/DriverStation/MatchType", "string"),
            _pack_start_record(2, "NT:/DriverStation/MatchNumber", "int32"),
            _pack_wpilog_record(1, 0, b"Practice"),
            _pack_wpilog_record(2, 0, struct.pack("<i", 3)),
        ],
    )
    info_unk = inspect_wpilog(log_unknown_fms)
    assert info_unk.fms_attached is None
    assert info_unk.fms_match_label is None

    # P3: non-matching words like "prelim" / "equal" must NOT produce match labels, and float bitfields fail open
    log_bad_tok_float = _write_wpilog(
        tmp_path / "bad_tok_float.wpilog",
        [
            _pack_start_record(1, "/.schema/struct:StatusWord", "structschema"),
            _pack_start_record(2, "DS:/Dscomm/Status/Robot/StatusWord", "struct:StatusWord"),
            _pack_start_record(3, "DS:/DriverStation/FMSAttached", "boolean"),
            _pack_start_record(4, "NT:/DriverStation/MatchType", "string"),
            _pack_start_record(5, "NT:/DriverStation/MatchNumber", "int32"),
            _pack_wpilog_record(1, 0, b"float x:4; bool enabled:1;"),
            _pack_wpilog_record(2, 1_000_000, b"\x1f"),
            _pack_wpilog_record(3, 0, b"\x01"),
            _pack_wpilog_record(4, 0, b"prelim"),
            _pack_wpilog_record(5, 0, struct.pack("<i", 5)),
        ],
    )
    info_btf = inspect_wpilog(log_bad_tok_float)
    assert info_btf.was_enabled is None
    assert info_btf.fms_match_label is None


def test_review_fixes_clustering() -> None:
    now = datetime(2027, 3, 20, 15, 0, 0, tzinfo=timezone.utc)
    t0 = now - timedelta(minutes=20)

    # 1) .2.wpilog cooldown (+600s) must NOT shift anchor, keeping field video, .hoot, DS attached
    #    and implausible future c.ts (2030) must be replaced by plausible earlier cand_ts (t0)
    files_anchor = [
        StagedFileItem(
            relative_path="robot/WPILIB_20270320_144000_TXHOU_Q10.wpilog",
            original_filename="WPILIB_20270320_144000_TXHOU_Q10.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=50_000,
            captured_at=t0,
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=145.0,
        ),
        StagedFileItem(
            relative_path="robot/WPILIB_20270320_144000_TXHOU_Q10.2.wpilog",
            original_filename="WPILIB_20270320_144000_TXHOU_Q10.2.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=10_000,
            captured_at=t0 + timedelta(seconds=600),
            wpilog_was_enabled=False,
            wpilog_enabled_seconds=0.0,
        ),
        StagedFileItem(
            relative_path="robot/future_q10.wpilog",
            original_filename="WPILIB_20300101_000000_TXHOU_Q10.wpilog",
            category="robot_log",
            source_device="roborio",
            size_bytes=40_000,
            captured_at=datetime(2030, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=5.0,
        ),
        StagedFileItem(
            relative_path="video/q10_field.mp4",
            original_filename="q10_field.mp4",
            category="field_video",
            source_device="android-adb",
            size_bytes=100_000,
            captured_at=t0 + timedelta(seconds=10),
        ),
        StagedFileItem(
            relative_path="robot/q10.hoot",
            original_filename="q10.hoot",
            category="hoot_log",
            source_device="roborio",
            size_bytes=20_000,
            captured_at=t0 + timedelta(seconds=5),
        ),
        StagedFileItem(
            relative_path="ds/2027_03_20 14_40_00.dslog",
            original_filename="2027_03_20 14_40_00.dslog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=15_000,
            captured_at=t0 + timedelta(seconds=2),
        ),
    ]
    g_anchor = group_staged_runs(files_anchor, active_match_label="Q10", now=now)
    assert len(g_anchor) == 1
    assert g_anchor[0].timestamp_utc == t0
    assert len(g_anchor[0].files) == 6

    # 2) TIMED DS run 4 min after dead Q42 stays out of Q42 (even with stray fms_match_label)
    #    and dead Q42 surfaces "(0s enabled)" even with generic sort_reason
    files_timed = [
        StagedFileItem(
            relative_path="ds/FIRST_DS_20270320_144000_FMS_TXHOU_Q_42.wpilog",
            original_filename="FIRST_DS_20270320_144000_FMS_TXHOU_Q_42.wpilog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=20_000,
            captured_at=t0,
            wpilog_was_enabled=False,
            wpilog_enabled_seconds=0.0,
            has_disabled_fms=True,
            sort_reason="Staging for routing",
        ),
        StagedFileItem(
            relative_path="ds/FIRST_DS_20270320_144400_TIMED_Pit_P_1.wpilog",
            original_filename="FIRST_DS_20270320_144400_TIMED_Pit_P_1.wpilog",
            category="ds_log",
            source_device="driver-station",
            size_bytes=20_000,
            captured_at=t0 + timedelta(minutes=4),
            fms_match_label="Q42",  # stray label must be overridden by TIMED filename
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=30.0,
        ),
    ]
    g_timed = group_staged_runs(files_timed, active_match_label="Q42", now=now)
    assert len(g_timed) == 2
    dead_q42 = next(g for g in g_timed if g.group_kind == "fms_match")
    assert dead_q42.was_enabled is False
    assert "0s enabled" in dead_q42.reason
    timed_only = next(g for g in g_timed if g.group_kind == "ds_only")
    assert timed_only.suggested_match_label is None

    # 3) has_disabled_fms without fms_match_label stays fms_match; whitespace label ignored
    g_dis_fms = group_staged_runs(
        [
            StagedFileItem(
                relative_path="robot/WPILIB_20270320_144000.wpilog",
                original_filename="WPILIB_20270320_144000.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=20_000,
                captured_at=t0,
                fms_match_label="   ",
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
                has_disabled_fms=True,
            )
        ],
        active_match_label="Q42",
        now=now,
    )
    assert len(g_dis_fms) == 1
    assert g_dis_fms[0].group_kind == "fms_match"
    assert g_dis_fms[0].suggested_match_label is None
    assert "FMS Match" in g_dis_fms[0].title
    assert g_dis_fms[0].title != "Unstamped Limelight Clips"

    g_dis_fms_ds = group_staged_runs(
        [
            StagedFileItem(
                relative_path="ds/FIRST_DS_20270320_144000.wpilog",
                original_filename="FIRST_DS_20270320_144000.wpilog",
                category="ds_log",
                source_device="driver-station",
                size_bytes=20_000,
                captured_at=t0,
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
                has_disabled_fms=True,
            )
        ],
        active_match_label="Q42",
        now=now,
    )
    assert len(g_dis_fms_ds) == 1
    assert g_dis_fms_ds[0].group_kind == "fms_match"
    assert g_dis_fms_ds[0].suggested_match_label is None
    assert "FMS Match" in g_dis_fms_ds[0].title
    assert g_dis_fms_ds[0].title != "Unstamped Limelight Clips"

    # 4) Bare rotated DS (replay=None) merges into Q42 (replay=0)
    # 5) Newer disabled FMS robot log does NOT steal enabled DS FMS cluster from enabled robot log
    g_ds_steal = group_staged_runs(
        [
            StagedFileItem(
                relative_path="ds/FIRST_DS_20270320_144000_FMS_TXHOU_Q_42.wpilog",
                original_filename="FIRST_DS_20270320_144000_FMS_TXHOU_Q_42.wpilog",
                category="ds_log",
                source_device="driver-station",
                size_bytes=20_000,
                captured_at=t0,
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=150.0,
            ),
            StagedFileItem(
                relative_path="ds/FIRST_DS_20270320_144200.2.wpilog",
                original_filename="FIRST_DS_20270320_144200.2.wpilog",
                category="ds_log",
                source_device="driver-station",
                size_bytes=10_000,
                captured_at=t0 + timedelta(seconds=120),
                fms_match_label="Q42",
                fms_replay_number=None,
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
            ),
            StagedFileItem(
                relative_path="robot/WPILIB_20270320_144005_TXHOU_Q42.wpilog",
                original_filename="WPILIB_20270320_144005_TXHOU_Q42.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=50_000,
                captured_at=t0 + timedelta(seconds=5),
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=145.0,
            ),
            StagedFileItem(
                relative_path="robot/WPILIB_20270320_144300_TXHOU_Q42.wpilog",
                original_filename="WPILIB_20270320_144300_TXHOU_Q42.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=10_000,
                captured_at=t0 + timedelta(seconds=180),
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
            ),
        ],
        active_match_label="Q42",
        now=now,
    )
    assert len(g_ds_steal) == 2
    enabled_card = next(g for g in g_ds_steal if g.was_enabled is True)
    disabled_card = next(g for g in g_ds_steal if g.was_enabled is False)
    assert len(enabled_card.files) == 3  # DS primary + bare rotated DS + enabled robot log
    assert enabled_card.replay_number == 0
    assert len(disabled_card.files) == 1  # newer disabled robot log did not steal DS

    # 6) base_stem merge promotes non_fms_run (.2.wpilog seen first) to fms_match (primary labeled via inspection)
    g_promote = group_staged_runs(
        [
            StagedFileItem(
                relative_path="robot/WPILIB_20270320_144000.2.wpilog",
                original_filename="WPILIB_20270320_144000.2.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=10_000,
                captured_at=t0 + timedelta(seconds=600),
                wpilog_was_enabled=None,
                wpilog_enabled_seconds=0.0,
            ),
            StagedFileItem(
                relative_path="robot/WPILIB_20270320_144000.wpilog",
                original_filename="WPILIB_20270320_144000.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=50_000,
                captured_at=t0,
                fms_match_label="Q42",
                fms_replay_number=1,
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=140.0,
            ),
        ],
        active_match_label="Q42",
        now=now,
    )
    assert len(g_promote) == 1
    assert g_promote[0].group_kind == "fms_match"
    assert g_promote[0].suggested_match_label == "Q42"
    assert g_promote[0].replay_number == 1

    # 7) TIMED DS run attaches to non_fms_run (not dead Q42), and its .2.wpilog >360s later follows via base_stem
    g_timed_nonfms = group_staged_runs(
        [
            StagedFileItem(
                relative_path="ds/FIRST_DS_20270320_144000_FMS_TXHOU_Q_42.wpilog",
                original_filename="FIRST_DS_20270320_144000_FMS_TXHOU_Q_42.wpilog",
                category="ds_log",
                source_device="driver-station",
                size_bytes=20_000,
                captured_at=t0,
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
                has_disabled_fms=True,
            ),
            StagedFileItem(
                relative_path="robot/WPILIB_20270320_144400.wpilog",
                original_filename="WPILIB_20270320_144400.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=30_000,
                captured_at=t0 + timedelta(minutes=4),
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=25.0,
            ),
            StagedFileItem(
                relative_path="ds/FIRST_DS_20270320_144405_TIMED_Pit_P_2.wpilog",
                original_filename="FIRST_DS_20270320_144405_TIMED_Pit_P_2.wpilog",
                category="ds_log",
                source_device="driver-station",
                size_bytes=20_000,
                captured_at=t0 + timedelta(minutes=4, seconds=5),
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=25.0,
            ),
            StagedFileItem(
                relative_path="ds/FIRST_DS_20270320_144405_TIMED_Pit_P_2.2.wpilog",
                original_filename="FIRST_DS_20270320_144405_TIMED_Pit_P_2.2.wpilog",
                category="ds_log",
                source_device="driver-station",
                size_bytes=10_000,
                captured_at=t0 + timedelta(minutes=15),
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
            ),
        ],
        active_match_label="Q42",
        now=now,
    )
    assert len(g_timed_nonfms) == 2
    dead = next(g for g in g_timed_nonfms if g.group_kind == "fms_match")
    assert dead.was_enabled is False
    assert len(dead.files) == 1
    nonfms = next(g for g in g_timed_nonfms if g.group_kind == "non_fms_run")
    assert len(nonfms.files) == 3  # robot + TIMED primary + TIMED .2.wpilog >360s later

    # 8) TIMED DS file with stray has_disabled_fms=True stays in non_fms_run (not fms_match)
    g_timed_stray = group_staged_runs(
        [
            StagedFileItem(
                relative_path="robot/WPILIB_20270320_144400.wpilog",
                original_filename="WPILIB_20270320_144400.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=30_000,
                captured_at=t0,
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=25.0,
            ),
            StagedFileItem(
                relative_path="ds/FIRST_DS_20270320_144405_TIMED_Pit_P_3.wpilog",
                original_filename="FIRST_DS_20270320_144405_TIMED_Pit_P_3.wpilog",
                category="ds_log",
                source_device="driver-station",
                size_bytes=20_000,
                captured_at=t0 + timedelta(seconds=5),
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
                has_disabled_fms=True,
            ),
        ],
        active_match_label="Q42",
        now=now,
    )
    assert len(g_timed_stray) == 1
    assert g_timed_stray[0].group_kind == "non_fms_run"
    assert len(g_timed_stray[0].files) == 2

