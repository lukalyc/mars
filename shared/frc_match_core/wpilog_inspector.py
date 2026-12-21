"""Pure-Python streaming WPILib DataLog (`.wpilog` / `.wpilogxz`) inspector.

Reads only record headers and Driver Station enabled/auto/teleop/test/e-stop/FMS
state transitions while seeking (or chunk-skipping for XZ-compressed streams)
past telemetry payloads, keeping inspection fast and memory-bounded.
"""

from __future__ import annotations

import lzma
import os
import re
import struct
from pathlib import Path
from typing import BinaryIO

from pydantic import BaseModel

_WPILOG_MAGIC = b"WPILOG"
_WPILOG_VERSION = 0x0100
_XZ_MAGIC = b"\xfd7zXZ\x00"
_MAX_INSPECT_RECORD_BYTES = 16 * 1024 * 1024
_SKIP_CHUNK_BYTES = 64 * 1024

_ENABLED_ENTRY_NAMES = frozenset(
    {
        "DS:enabled",
        "DriverStation/Enabled",
        "AdvantageKit/DriverStation/Enabled",
        "RealOutputs/DS/Enabled",
        "DS:controlWord/enabled",
        "RobotEnable",
    }
)
_AUTO_ENTRY_NAMES = frozenset(
    {
        "DS:autonomous",
        "DriverStation/Autonomous",
        "AdvantageKit/DriverStation/Autonomous",
    }
)
_TEST_ENTRY_NAMES = frozenset(
    {
        "DS:test",
        "DriverStation/Test",
        "AdvantageKit/DriverStation/Test",
    }
)
_ESTOP_ENTRY_NAMES = frozenset(
    {
        "DS:estop",
        "DriverStation/EmergencyStop",
        "AdvantageKit/DriverStation/EmergencyStop",
    }
)
_FMS_ENTRY_NAMES = frozenset(
    {
        "DS:fms",
        "DriverStation/FMSAttached",
        "AdvantageKit/DriverStation/FMSAttached",
    }
)
_MODE_STRING_ENTRY_NAMES = frozenset(
    {
        "DriverStation/RobotMode",
        "AdvantageKit/DriverStation/RobotMode",
        "DS:controlWord/robotMode",
        "RobotMode",
    }
)
_CONTROL_WORD_ENTRY_NAMES = frozenset(
    {
        "DS:controlWord",
        "DriverStation/ControlWord",
        "AdvantageKit/DriverStation/ControlWord",
        "FMSInfo/FMSControlData",
    }
)
_SYSTEMCORE_CONTROL_DATA_NAME = "Systemcore/Netcomm/Control/ControlData"
_STRUCT_SCHEMA_PREFIX = ".schema/struct:"

_SCALAR_BIT_WIDTHS: dict[str, int] = {
    "bool": 8,
    "char": 8,
    "int8": 8,
    "uint8": 8,
    "int16": 16,
    "uint16": 16,
    "int32": 32,
    "uint32": 32,
    "float": 32,
    "float32": 32,
    "int64": 64,
    "uint64": 64,
    "double": 64,
    "float64": 64,
}
_STRUCT_ENUM_PREFIX_RE = re.compile(r"^enum\s*\{[^}]*\}\s*")
_STRUCT_FIELD_RE = re.compile(
    r"^(?P<type>[A-Za-z_][A-Za-z0-9_]*)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:\[(?P<arr>\d+)\])?(?::(?P<bits>\d+))?$"
)


class WpilogInspection(BaseModel):
    """Summary of robot enabled/mode state extracted from a `.wpilog` or `.wpilogxz` file."""

    valid_wpilog: bool = False
    was_enabled: bool | None = None
    enabled_duration_seconds: float = 0.0
    had_autonomous: bool = False
    had_teleop: bool = False
    had_test: bool = False
    duration_seconds: float = 0.0
    fms_attached: bool | None = None


def _read_uint_le(data: bytes) -> int:
    return int.from_bytes(data, byteorder="little", signed=False)


def _normalize_entry_name(name: str) -> str:
    cleaned = name[3:] if name.startswith("NT:") else name
    return cleaned.lstrip("/")


def _skip_bytes(fh: BinaryIO, count: int, *, compressed: bool) -> bool:
    """Advance `fh` by `count` bytes. Returns False if EOF hit early."""
    if count <= 0:
        return True
    if not compressed:
        fh.seek(count, os.SEEK_CUR)
        return True
    remaining = count
    while remaining > 0:
        chunk = fh.read(min(_SKIP_CHUNK_BYTES, remaining))
        if not chunk:
            return False
        remaining -= len(chunk)
    return True


def _parse_struct_control_word_layout(schema_text: str) -> tuple[int, int] | None:
    """Parse a WPILib structschema string and return `(byte_offset, byte_size)` for `control_word`."""
    bit_offset = 0
    in_bitfield_bits_remaining = 0
    in_bitfield_unit_bits = 0

    for raw_decl in schema_text.split(";"):
        decl = raw_decl.strip()
        if not decl:
            continue
        decl = _STRUCT_ENUM_PREFIX_RE.sub("", decl)
        match = _STRUCT_FIELD_RE.match(decl)
        if not match:
            return None
        type_name = match.group("type")
        field_name = match.group("name")
        arr_raw = match.group("arr")
        bits_raw = match.group("bits")

        base_bits = _SCALAR_BIT_WIDTHS.get(type_name)
        if base_bits is None:
            return None

        if bits_raw is not None and arr_raw is None:
            field_bits = int(bits_raw)
            unit_bits = 8 if type_name == "bool" else base_bits
            if field_bits <= 0 or field_bits > unit_bits:
                return None
            if in_bitfield_unit_bits == unit_bits and field_bits <= in_bitfield_bits_remaining:
                field_bit_start = bit_offset
                bit_offset += field_bits
                in_bitfield_bits_remaining -= field_bits
            else:
                if in_bitfield_bits_remaining > 0:
                    bit_offset += in_bitfield_bits_remaining
                field_bit_start = bit_offset
                bit_offset += field_bits
                in_bitfield_unit_bits = unit_bits
                in_bitfield_bits_remaining = unit_bits - field_bits

            if field_name == "control_word":
                return (field_bit_start // 8, max(1, (field_bits + 7) // 8))
            continue

        if in_bitfield_bits_remaining > 0:
            bit_offset += in_bitfield_bits_remaining
            in_bitfield_bits_remaining = 0
            in_bitfield_unit_bits = 0

        count = int(arr_raw) if arr_raw is not None else 1
        field_bits = base_bits * count
        field_bit_start = bit_offset
        if field_name == "control_word":
            return (field_bit_start // 8, field_bits // 8)
        bit_offset += field_bits

    return None


def _is_xz_file(path: Path) -> bool:
    if path.suffix.lower() == ".wpilogxz":
        return True
    try:
        with open(path, "rb") as fh:
            return fh.read(len(_XZ_MAGIC)) == _XZ_MAGIC
    except OSError:
        return False


def inspect_wpilog(path: Path) -> WpilogInspection:
    """Stream-inspect a `.wpilog` or `.wpilogxz` file for DS enabled/auto/teleop/test/FMS state.

    Returns `was_enabled=None` if the file is not a valid `.wpilog` or contains no
    recognized Driver Station state entries (for example, synthetic test payloads).
    """
    if not path.is_file():
        return WpilogInspection()

    try:
        compressed = _is_xz_file(path)
        file_size = path.stat().st_size
        if not compressed and file_size < 12:
            return WpilogInspection()

        opener = lzma.open if compressed else open
        with opener(path, "rb") as fh:
            header = fh.read(12)
            if len(header) < 12 or header[:6] != _WPILOG_MAGIC:
                return WpilogInspection()
            version, extra_len = struct.unpack("<HI", header[6:12])
            if version != _WPILOG_VERSION:
                return WpilogInspection()
            if extra_len > 0:
                if not compressed and fh.tell() + extra_len > file_size:
                    return WpilogInspection(valid_wpilog=True)
                if not _skip_bytes(fh, extra_len, compressed=compressed):
                    return WpilogInspection(valid_wpilog=True)

            enabled_ids: set[int] = set()
            auto_ids: set[int] = set()
            test_ids: set[int] = set()
            estop_ids: set[int] = set()
            fms_ids: set[int] = set()
            mode_ids: set[int] = set()
            control_ids: set[int] = set()
            systemcore_control_ids: set[int] = set()
            schema_entry_names: dict[int, str] = {}
            entry_types: dict[int, str] = {}
            struct_control_word_layouts: dict[str, tuple[int, int]] = {}

            saw_ds_record = False
            min_ts_us: int | None = None
            max_ts_us: int | None = None

            raw_enabled = False
            cur_estop = False
            cur_enabled = False
            enabled_start_us: int | None = None
            enabled_total_us = 0
            cur_auto = False
            cur_test = False
            had_auto = False
            had_teleop = False
            had_test = False
            fms_attached: bool | None = None
            truncated = False

            def _apply_state(
                ts_us: int, next_enabled: bool, next_auto: bool, next_test: bool = False
            ) -> None:
                nonlocal cur_enabled, enabled_start_us, enabled_total_us
                nonlocal cur_auto, cur_test, had_auto, had_teleop, had_test
                if next_enabled and not cur_enabled:
                    enabled_start_us = ts_us
                elif not next_enabled and cur_enabled and enabled_start_us is not None:
                    if ts_us >= enabled_start_us:
                        enabled_total_us += ts_us - enabled_start_us
                    enabled_start_us = None

                cur_enabled = next_enabled
                cur_auto = next_auto
                cur_test = next_test
                if cur_enabled:
                    if cur_auto:
                        had_auto = True
                    elif cur_test:
                        had_test = True
                    else:
                        had_teleop = True

            while True:
                bitfield_b = fh.read(1)
                if not bitfield_b:
                    break
                hdr = bitfield_b[0]
                entry_len = (hdr & 0x03) + 1
                size_len = ((hdr >> 2) & 0x03) + 1
                ts_len = ((hdr >> 4) & 0x07) + 1

                meta = fh.read(entry_len + size_len + ts_len)
                if len(meta) < entry_len + size_len + ts_len:
                    truncated = True
                    break

                entry_id = _read_uint_le(meta[:entry_len])
                payload_size = _read_uint_le(meta[entry_len : entry_len + size_len])
                ts_us = _read_uint_le(meta[entry_len + size_len :])

                if not compressed:
                    pos = fh.tell()
                    if payload_size < 0 or pos + payload_size > file_size:
                        truncated = True
                        break
                elif payload_size < 0:
                    truncated = True
                    break

                if entry_id != 0:
                    if min_ts_us is None or ts_us < min_ts_us:
                        min_ts_us = ts_us
                    if max_ts_us is None or ts_us > max_ts_us:
                        max_ts_us = ts_us

                if entry_id == 0 and payload_size >= 1:
                    if payload_size > _MAX_INSPECT_RECORD_BYTES:
                        truncated = True
                        break
                    payload = fh.read(payload_size)
                    if len(payload) < payload_size:
                        truncated = True
                        break
                    # Control Start record (type == 0)
                    if payload[0] == 0 and len(payload) >= 17:
                        target_id = struct.unpack_from("<I", payload, 1)[0]
                        name_len = struct.unpack_from("<I", payload, 5)[0]
                        name_end = 9 + name_len
                        if name_end + 4 <= len(payload):
                            raw_name = payload[9:name_end].decode("utf-8", errors="replace")
                            name = _normalize_entry_name(raw_name)
                            type_len = struct.unpack_from("<I", payload, name_end)[0]
                            type_end = name_end + 4 + type_len
                            entry_type = ""
                            if type_end <= len(payload):
                                entry_type = payload[name_end + 4 : type_end].decode(
                                    "utf-8", errors="replace"
                                )
                                entry_types[target_id] = entry_type
                            if entry_type == "structschema" and name.startswith(_STRUCT_SCHEMA_PREFIX):
                                schema_entry_names[target_id] = name[len(_STRUCT_SCHEMA_PREFIX) :]
                            elif name in _ENABLED_ENTRY_NAMES:
                                enabled_ids.add(target_id)
                            elif name in _AUTO_ENTRY_NAMES:
                                auto_ids.add(target_id)
                            elif name in _TEST_ENTRY_NAMES:
                                test_ids.add(target_id)
                            elif name in _ESTOP_ENTRY_NAMES:
                                estop_ids.add(target_id)
                            elif name in _FMS_ENTRY_NAMES:
                                fms_ids.add(target_id)
                            elif name in _MODE_STRING_ENTRY_NAMES:
                                mode_ids.add(target_id)
                            elif name in _CONTROL_WORD_ENTRY_NAMES:
                                control_ids.add(target_id)
                            elif name == _SYSTEMCORE_CONTROL_DATA_NAME:
                                systemcore_control_ids.add(target_id)
                    # Control Finish record (type == 1)
                    elif payload[0] == 1 and len(payload) >= 5:
                        target_id = struct.unpack_from("<I", payload, 1)[0]
                        enabled_ids.discard(target_id)
                        auto_ids.discard(target_id)
                        test_ids.discard(target_id)
                        estop_ids.discard(target_id)
                        fms_ids.discard(target_id)
                        mode_ids.discard(target_id)
                        control_ids.discard(target_id)
                        systemcore_control_ids.discard(target_id)
                        schema_entry_names.pop(target_id, None)
                        entry_types.pop(target_id, None)
                elif (
                    entry_id in enabled_ids
                    or entry_id in auto_ids
                    or entry_id in test_ids
                    or entry_id in estop_ids
                    or entry_id in fms_ids
                    or entry_id in mode_ids
                    or entry_id in control_ids
                    or entry_id in systemcore_control_ids
                    or entry_id in schema_entry_names
                ):
                    if payload_size > _MAX_INSPECT_RECORD_BYTES:
                        truncated = True
                        break
                    payload = fh.read(payload_size)
                    if len(payload) < payload_size:
                        truncated = True
                        break
                    if entry_id in schema_entry_names:
                        schema_text = payload.decode("utf-8", errors="replace").strip("\x00").strip()
                        layout = _parse_struct_control_word_layout(schema_text)
                        if layout is not None:
                            struct_control_word_layouts[schema_entry_names[entry_id]] = layout
                    elif entry_id in enabled_ids and len(payload) >= 1:
                        saw_ds_record = True
                        raw_enabled = bool(payload[0])
                        _apply_state(ts_us, raw_enabled and not cur_estop, cur_auto, cur_test)
                    elif entry_id in auto_ids and len(payload) >= 1:
                        saw_ds_record = True
                        _apply_state(ts_us, cur_enabled, bool(payload[0]), cur_test)
                    elif entry_id in test_ids and len(payload) >= 1:
                        saw_ds_record = True
                        _apply_state(ts_us, cur_enabled, cur_auto, bool(payload[0]))
                    elif entry_id in estop_ids and len(payload) >= 1:
                        saw_ds_record = True
                        cur_estop = bool(payload[0])
                        _apply_state(ts_us, raw_enabled and not cur_estop, cur_auto, cur_test)
                    elif entry_id in fms_ids and len(payload) >= 1:
                        fms_attached = bool(payload[0]) or (fms_attached is True)
                    elif entry_id in mode_ids:
                        mode_str = payload.decode("utf-8", errors="replace").strip("\x00").strip().lower()
                        if mode_str:
                            saw_ds_record = True
                            has_explicit_enabled = bool(
                                enabled_ids or control_ids or systemcore_control_ids
                            )
                            if mode_str in ("autonomous", "auto"):
                                if not has_explicit_enabled:
                                    raw_enabled = True
                                _apply_state(
                                    ts_us,
                                    (raw_enabled and not cur_estop) if not has_explicit_enabled else cur_enabled,
                                    True,
                                    False,
                                )
                            elif mode_str in ("utility", "test"):
                                if not has_explicit_enabled:
                                    raw_enabled = True
                                _apply_state(
                                    ts_us,
                                    (raw_enabled and not cur_estop) if not has_explicit_enabled else cur_enabled,
                                    False,
                                    True,
                                )
                            elif mode_str in ("teleoperated", "teleop"):
                                if not has_explicit_enabled:
                                    raw_enabled = True
                                _apply_state(
                                    ts_us,
                                    (raw_enabled and not cur_estop) if not has_explicit_enabled else cur_enabled,
                                    False,
                                    False,
                                )
                            elif mode_str == "disabled":
                                if not has_explicit_enabled:
                                    raw_enabled = False
                                _apply_state(
                                    ts_us,
                                    False if not has_explicit_enabled else cur_enabled,
                                    cur_auto,
                                    cur_test,
                                )
                    elif entry_id in control_ids and len(payload) >= 4:
                        saw_ds_record = True
                        if entry_types.get(entry_id) == "struct:ControlWord" and len(payload) >= 8:
                            cw = _read_uint_le(payload[:8])
                            robot_mode = (cw >> 56) & 0x03
                            cw_auto = robot_mode == 1
                            cw_test = robot_mode == 3
                            cw_enabled = bool((cw >> 58) & 1)
                            cw_estop = bool((cw >> 59) & 1)
                            cw_fms = bool((cw >> 60) & 1)
                        else:
                            cw = _read_uint_le(payload[:8] if len(payload) >= 8 else payload[:4])
                            cw_enabled = bool(cw & 0x01)
                            cw_auto = bool(cw & 0x02)
                            cw_test = bool(cw & 0x04)
                            cw_estop = bool(cw & 0x08)
                            cw_fms = bool(cw & 0x10)
                        if cw_fms:
                            fms_attached = True
                        elif fms_attached is None:
                            fms_attached = False
                        raw_enabled = cw_enabled
                        cur_estop = cw_estop
                        _apply_state(ts_us, cw_enabled and not cw_estop, cw_auto, cw_test)
                    elif entry_id in systemcore_control_ids and len(payload) >= 4:
                        etype = entry_types.get(entry_id, "")
                        struct_name = etype[len("struct:") :] if etype.startswith("struct:") else ""
                        layout = struct_control_word_layouts.get(struct_name)
                        if layout is not None:
                            offset, size = layout
                        else:
                            offset, size = 0, (8 if len(payload) >= 8 else 4)
                        if offset + size <= len(payload) and size > 0:
                            saw_ds_record = True
                            cw = _read_uint_le(payload[offset : offset + size])
                            cw_enabled = bool(cw & 0x01)
                            robot_mode = (cw >> 1) & 0x03
                            cw_auto = robot_mode == 1
                            cw_test = robot_mode == 3
                            cw_estop = bool(cw & 0x08)
                            raw_enabled = cw_enabled
                            cur_estop = cw_estop
                            _apply_state(ts_us, cw_enabled and not cw_estop, cw_auto, cw_test)
                else:
                    if not _skip_bytes(fh, payload_size, compressed=compressed):
                        truncated = True
                        break

            if cur_enabled and enabled_start_us is not None and max_ts_us is not None:
                if max_ts_us >= enabled_start_us:
                    enabled_total_us += max_ts_us - enabled_start_us

            duration_s = (
                round((max_ts_us - min_ts_us) / 1_000_000.0, 3)
                if min_ts_us is not None and max_ts_us is not None and max_ts_us >= min_ts_us
                else 0.0
            )
            enabled_s = round(enabled_total_us / 1_000_000.0, 3)
            was_enabled: bool | None
            if enabled_total_us > 0 or had_auto or had_teleop or had_test:
                was_enabled = True
            elif truncated:
                was_enabled = None
            elif saw_ds_record:
                was_enabled = False
            else:
                was_enabled = None
            return WpilogInspection(
                valid_wpilog=True,
                was_enabled=was_enabled,
                enabled_duration_seconds=enabled_s,
                had_autonomous=had_auto,
                had_teleop=had_teleop,
                had_test=had_test,
                duration_seconds=duration_s,
                fms_attached=fms_attached,
            )
    except (OSError, lzma.LZMAError):
        return WpilogInspection()


def _pack_wpilog_record(entry_id: int, ts_us: int, payload: bytes) -> bytes:
    e_bytes = entry_id.to_bytes(4, "little")
    s_bytes = len(payload).to_bytes(4, "little")
    t_bytes = ts_us.to_bytes(8, "little")
    # entry_len=4 (3), size_len=4 (3<<2), ts_len=8 (7<<4)
    hdr = 3 | (3 << 2) | (7 << 4)
    return bytes([hdr]) + e_bytes + s_bytes + t_bytes + payload


def _pack_start_record(target_id: int, name: str, type_str: str) -> bytes:
    name_b = name.encode("utf-8")
    type_b = type_str.encode("utf-8")
    payload = (
        b"\x00"
        + struct.pack("<I", target_id)
        + struct.pack("<I", len(name_b))
        + name_b
        + struct.pack("<I", len(type_b))
        + type_b
        + struct.pack("<I", 0)
    )
    return _pack_wpilog_record(0, 0, payload)


def build_synthetic_wpilog(
    dest: Path,
    *,
    enabled_segments: list[tuple[float, float, bool]] | None = None,
    total_duration_s: float = 150.0,
    fms_attached: bool = True,
    compress_xz: bool = False,
) -> Path:
    """Write a valid `.wpilog` (or `.wpilogxz` when `compress_xz=True`) binary file for testing."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    chunks: list[bytes] = [
        _WPILOG_MAGIC + struct.pack("<HI", _WPILOG_VERSION, 0),
        _pack_start_record(1, "DS:enabled", "boolean"),
        _pack_start_record(2, "DS:autonomous", "boolean"),
        _pack_start_record(3, "DS:fms", "boolean"),
        _pack_wpilog_record(3, 0, b"\x01" if fms_attached else b"\x00"),
        _pack_wpilog_record(1, 0, b"\x00"),
        _pack_wpilog_record(2, 0, b"\x00"),
    ]
    for start_s, end_s, is_auto in enabled_segments or []:
        t0 = max(0, int(start_s * 1_000_000))
        t1 = max(t0, int(end_s * 1_000_000))
        chunks.append(_pack_wpilog_record(2, t0, b"\x01" if is_auto else b"\x00"))
        chunks.append(_pack_wpilog_record(1, t0, b"\x01"))
        chunks.append(_pack_wpilog_record(1, t1, b"\x00"))
    end_us = max(0, int(total_duration_s * 1_000_000))
    chunks.append(_pack_wpilog_record(1, end_us, b"\x00"))
    raw = b"".join(chunks)
    if compress_xz:
        raw = lzma.compress(raw, format=lzma.FORMAT_XZ)
    dest.write_bytes(raw)
    return dest
