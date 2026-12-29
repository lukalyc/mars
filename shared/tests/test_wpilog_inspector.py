"""Unit tests for 2027 WPILib ControlWord, SystemCore ControlData, AdvantageKit DS, and .wpilogxz."""

from __future__ import annotations

import lzma
import struct
from pathlib import Path

from frc_match_core import (
    extract_capture_timestamp,
    inspect_wpilog,
    is_tbd_temp_wpilog,
    is_wpilog_filename,
    parse_wpilog_filename,
)
from frc_match_core.wpilog_inspector import (
    _WPILOG_MAGIC,
    _WPILOG_VERSION,
    _pack_start_record,
    _pack_wpilog_record,
    build_synthetic_wpilog,
)


def _write_wpilog(dest: Path, records: list[bytes], *, compress_xz: bool = False) -> Path:
    raw = b"".join([_WPILOG_MAGIC + struct.pack("<HI", _WPILOG_VERSION, 0), *records])
    if compress_xz:
        raw = lzma.compress(raw, format=lzma.FORMAT_XZ)
    dest.write_bytes(raw)
    return dest


def test_wpilogxz_parser_and_tbd_helpers() -> None:
    assert is_wpilog_filename("FRC_20270314_120000_TXHOU_Q12.wpilog") is True
    assert is_wpilog_filename("FRC_20270314_120000_TXHOU_Q12.WPILOGXZ") is True
    assert is_wpilog_filename("rio.hoot") is False

    assert is_tbd_temp_wpilog("FRC_TBD_123456.wpilog") is True
    assert is_tbd_temp_wpilog("frc_tbd_deadbeef.wpilogxz") is True
    assert is_tbd_temp_wpilog("FRC_20270314_120000.wpilogxz") is False

    parsed = parse_wpilog_filename("FRC_20270314_143001_TXHOU_Q42.wpilogxz")
    assert parsed is not None
    assert parsed.is_fms is True
    assert parsed.season_year == 2027
    assert parsed.event_code == "TXHOU"
    assert parsed.match_id == "Q42"

    akit = parse_wpilog_filename("akit_27-03-14_14-30-01_TXHOU_E14.wpilogxz")
    assert akit is not None
    assert akit.is_fms is True
    assert akit.match_id == "E14"

    ts, source = extract_capture_timestamp("FRC_20270314_143001_TXHOU_Q42.wpilogxz")
    assert ts is not None and source == "wpilog_filename"


def test_inspect_legacy_ds_and_control_word_with_estop(tmp_path: Path) -> None:
    # Legacy DS booleans + explicit EmergencyStop forces disabled
    log_ds = _write_wpilog(
        tmp_path / "legacy_ds.wpilog",
        [
            _pack_start_record(1, "DS:enabled", "boolean"),
            _pack_start_record(2, "DS:autonomous", "boolean"),
            _pack_start_record(3, "DS:estop", "boolean"),
            _pack_start_record(4, "DS:fms", "boolean"),
            _pack_wpilog_record(4, 0, b"\x01"),
            _pack_wpilog_record(2, 1_000_000, b"\x01"),
            _pack_wpilog_record(1, 1_000_000, b"\x01"),
            _pack_wpilog_record(3, 6_000_000, b"\x01"),  # e-stop cuts enabled at 6s
            _pack_wpilog_record(1, 15_000_000, b"\x00"),
        ],
    )
    info = inspect_wpilog(log_ds)
    assert info.valid_wpilog is True
    assert info.was_enabled is True
    assert info.had_autonomous is True
    assert info.fms_attached is True
    assert info.enabled_duration_seconds == 5.0

    # Legacy 32-bit ControlWord: auto + enabled, then eStop overrides enabled bit
    log_cw = _write_wpilog(
        tmp_path / "legacy_cw.wpilog",
        [
            _pack_start_record(1, "NT:/FMSInfo/FMSControlData", "int64"),
            _pack_wpilog_record(1, 0, struct.pack("<I", 0x00)),
            _pack_wpilog_record(1, 2_000_000, struct.pack("<I", 0x01 | 0x02 | 0x10)),
            _pack_wpilog_record(1, 7_000_000, struct.pack("<I", 0x01 | 0x08 | 0x10)),  # estop set
            _pack_wpilog_record(1, 10_000_000, struct.pack("<I", 0x00)),
        ],
    )
    info_cw = inspect_wpilog(log_cw)
    assert info_cw.was_enabled is True
    assert info_cw.had_autonomous is True
    assert info_cw.fms_attached is True
    assert info_cw.enabled_duration_seconds == 5.0


def test_inspect_advantagekit_and_robot_mode_strings(tmp_path: Path) -> None:
    log_akit = _write_wpilog(
        tmp_path / "akit.wpilog",
        [
            _pack_start_record(1, "/AdvantageKit/DriverStation/Enabled", "boolean"),
            _pack_start_record(2, "/AdvantageKit/DriverStation/Autonomous", "boolean"),
            _pack_start_record(3, "/AdvantageKit/DriverStation/Test", "boolean"),
            _pack_start_record(4, "/AdvantageKit/DriverStation/FMSAttached", "boolean"),
            _pack_wpilog_record(4, 0, b"\x01"),
            _pack_wpilog_record(2, 1_000_000, b"\x01"),
            _pack_wpilog_record(1, 1_000_000, b"\x01"),
            _pack_wpilog_record(2, 16_000_000, b"\x00"),
            _pack_wpilog_record(3, 20_000_000, b"\x01"),
            _pack_wpilog_record(1, 25_000_000, b"\x00"),
        ],
    )
    info_akit = inspect_wpilog(log_akit)
    assert info_akit.was_enabled is True
    assert info_akit.had_autonomous is True
    assert info_akit.had_teleop is True
    assert info_akit.had_test is True
    assert info_akit.fms_attached is True
    assert info_akit.enabled_duration_seconds == 24.0

    # RobotMode-only log (no explicit enabled boolean)
    log_mode = _write_wpilog(
        tmp_path / "mode_only.wpilog",
        [
            _pack_start_record(1, "/AdvantageKit/DriverStation/RobotMode", "string"),
            _pack_wpilog_record(1, 0, b"disabled"),
            _pack_wpilog_record(1, 1_000_000, b"autonomous"),
            _pack_wpilog_record(1, 16_000_000, b"teleoperated"),
            _pack_wpilog_record(1, 30_000_000, b"utility"),
            _pack_wpilog_record(1, 35_000_000, b"disabled"),
        ],
    )
    info_mode = inspect_wpilog(log_mode)
    assert info_mode.was_enabled is True
    assert info_mode.had_autonomous is True
    assert info_mode.had_teleop is True
    assert info_mode.had_test is True
    assert info_mode.enabled_duration_seconds == 34.0


def test_inspect_2027_struct_control_word(tmp_path: Path) -> None:
    def _cw64(mode: int, *, enabled: bool, estop: bool = False, fms: bool = True) -> bytes:
        val = (mode & 0x03) << 56
        if enabled:
            val |= 1 << 58
        if estop:
            val |= 1 << 59
        if fms:
            val |= 1 << 60
        return struct.pack("<Q", val)

    log_2027 = _write_wpilog(
        tmp_path / "cw2027.wpilog",
        [
            _pack_start_record(1, "NT:/DriverStation/ControlWord", "struct:ControlWord"),
            _pack_wpilog_record(1, 0, _cw64(0, enabled=False)),
            _pack_wpilog_record(1, 1_000_000, _cw64(1, enabled=True)),  # auto
            _pack_wpilog_record(1, 16_000_000, _cw64(2, enabled=True)),  # teleop
            _pack_wpilog_record(1, 26_000_000, _cw64(3, enabled=True)),  # utility/test
            _pack_wpilog_record(1, 30_000_000, _cw64(2, enabled=True, estop=True)),  # estop cuts off
            _pack_wpilog_record(1, 40_000_000, _cw64(0, enabled=False)),
        ],
    )
    info = inspect_wpilog(log_2027)
    assert info.valid_wpilog is True
    assert info.was_enabled is True
    assert info.had_autonomous is True
    assert info.had_teleop is True
    assert info.had_test is True
    assert info.fms_attached is True
    assert info.enabled_duration_seconds == 29.0


def test_inspect_systemcore_control_data_with_and_without_schema(tmp_path: Path) -> None:
    # With structschema placing control_word at non-zero byte offset 4
    schema = b"uint32 header; uint64 control_word;"
    log_schema = _write_wpilog(
        tmp_path / "sc_schema.wpilog",
        [
            _pack_start_record(1, "/.schema/struct:ControlData", "structschema"),
            _pack_start_record(2, "/Systemcore/Netcomm/Control/ControlData", "struct:ControlData"),
            _pack_wpilog_record(1, 0, schema),
            _pack_wpilog_record(2, 0, struct.pack("<IQ", 0xDEADBEEF, 0)),
            # bit0=enabled, bits1..2=mode (1=auto, 2=teleop, 3=test), bit3=estop
            _pack_wpilog_record(2, 1_000_000, struct.pack("<IQ", 0, 1 | (1 << 1))),
            _pack_wpilog_record(2, 6_000_000, struct.pack("<IQ", 0, 1 | (2 << 1))),
            _pack_wpilog_record(2, 11_000_000, struct.pack("<IQ", 0, 1 | (3 << 1))),
            _pack_wpilog_record(2, 14_000_000, struct.pack("<IQ", 0, 1 | (2 << 1) | 0x08)),
            _pack_wpilog_record(2, 20_000_000, struct.pack("<IQ", 0, 0)),
        ],
    )
    info_s = inspect_wpilog(log_schema)
    assert info_s.was_enabled is True
    assert info_s.had_autonomous is True
    assert info_s.had_teleop is True
    assert info_s.had_test is True
    assert info_s.enabled_duration_seconds == 13.0

    # Without structschema: defaults to offset 0
    log_noschema = _write_wpilog(
        tmp_path / "sc_noschema.wpilog",
        [
            _pack_start_record(1, "Systemcore/Netcomm/Control/ControlData", "struct:ControlData"),
            _pack_wpilog_record(1, 1_000_000, struct.pack("<Q", 1 | (2 << 1))),
            _pack_wpilog_record(1, 5_000_000, struct.pack("<Q", 0)),
        ],
    )
    info_ns = inspect_wpilog(log_noschema)
    assert info_ns.was_enabled is True
    assert info_ns.had_teleop is True
    assert info_ns.enabled_duration_seconds == 4.0


def test_inspect_vendor_fallbacks_and_wpilogxz(tmp_path: Path) -> None:
    log_vendor = _write_wpilog(
        tmp_path / "vendor.wpilog",
        [
            _pack_start_record(1, "RealOutputs/DS/Enabled", "boolean"),
            _pack_start_record(2, "RobotEnable", "boolean"),
            _pack_wpilog_record(1, 1_000_000, b"\x01"),
            _pack_wpilog_record(1, 4_000_000, b"\x00"),
            _pack_wpilog_record(2, 10_000_000, b"\x01"),
            _pack_wpilog_record(2, 12_000_000, b"\x00"),
        ],
    )
    info_v = inspect_wpilog(log_vendor)
    assert info_v.was_enabled is True
    assert info_v.had_teleop is True
    assert info_v.enabled_duration_seconds == 5.0

    # Valid enabled .wpilogxz with ignored large payload record (exercises chunked skip)
    xz_enabled = tmp_path / "FRC_20270314_120000_TXHOU_Q1.wpilogxz"
    build_synthetic_wpilog(
        xz_enabled,
        enabled_segments=[(2.0, 17.0, True), (17.0, 42.0, False)],
        total_duration_s=50.0,
        fms_attached=True,
        compress_xz=True,
    )
    info_xz = inspect_wpilog(xz_enabled)
    assert info_xz.valid_wpilog is True
    assert info_xz.was_enabled is True
    assert info_xz.had_autonomous is True
    assert info_xz.had_teleop is True
    assert info_xz.enabled_duration_seconds == 40.0
    assert info_xz.fms_attached is True

    # Disabled-only .wpilogxz
    xz_disabled = tmp_path / "FRC_20270314_120000.wpilogxz"
    build_synthetic_wpilog(
        xz_disabled,
        enabled_segments=[],
        total_duration_s=10.0,
        fms_attached=False,
        compress_xz=True,
    )
    info_dis = inspect_wpilog(xz_disabled)
    assert info_dis.valid_wpilog is True
    assert info_dis.was_enabled is False
    assert info_dis.fms_attached is False

    # Corrupt .wpilogxz returns invalid safely
    xz_bad = tmp_path / "corrupt.wpilogxz"
    xz_bad.write_bytes(b"\xfd7zXZ\x00not-real-xz-data")
    assert inspect_wpilog(xz_bad).valid_wpilog is False


def test_inspect_wpilib_tbd_and_disabled_fms_label(tmp_path: Path) -> None:
    assert is_tbd_temp_wpilog("WPILIB_TBD_abc123.wpilog") is True
    assert is_tbd_temp_wpilog("WPILIB_TBD_abc123.2.wpilogxz") is True

    log_path = _write_wpilog(
        tmp_path / "disabled_fms.wpilog",
        [
            _pack_start_record(1, "DS:/Dscomm/Status/Robot/StatusWord", "uint32"),
            _pack_start_record(2, "DS:/DriverStation/FMSAttached", "boolean"),
            _pack_start_record(3, "NT:/DriverStation/MatchType", "int64"),
            _pack_start_record(4, "NT:/DriverStation/MatchNumber", "int64"),
            _pack_wpilog_record(2, 0, b"\x01"),
            _pack_wpilog_record(3, 0, struct.pack("<q", 2)),
            _pack_wpilog_record(4, 0, struct.pack("<q", 42)),
            _pack_wpilog_record(1, 1_000_000, struct.pack("<I", 0x010)),  # brownout only, disabled
            _pack_wpilog_record(1, 10_000_000, struct.pack("<I", 0x000)),
        ],
    )
    info = inspect_wpilog(log_path)
    assert info.valid_wpilog is True
    assert info.was_enabled is False
    assert info.fms_attached is True
    assert info.fms_match_label == "Q42"
    assert info.has_disabled_fms is True
