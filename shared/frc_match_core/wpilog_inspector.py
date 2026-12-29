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
from dataclasses import dataclass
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
_STATUS_WORD_ENTRY_NAMES = frozenset({"Dscomm/Status/Robot/StatusWord"})
_ROBOT_STATE_ENTRY_NAMES = frozenset({"Dscomm/Status/DriverStation/RobotState"})
_DSCOMM_CONTROL_DATA_ENTRY_NAMES = frozenset({"Dscomm/Control/Robot/ControlData"})
_MATCH_TYPE_ENTRY_NAMES = frozenset({"DriverStation/MatchType"})
_MATCH_NUMBER_ENTRY_NAMES = frozenset({"DriverStation/MatchNumber"})
_SYSTEMCORE_CONTROL_DATA_NAME = "Systemcore/Netcomm/Control/ControlData"
_STRUCT_SCHEMA_PREFIX = ".schema/struct:"
_INT_SCALAR_TYPES = frozenset(
    {"int", "int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64"}
)
_FLOAT_SCALAR_TYPES = frozenset({"float", "float32", "double", "float64"})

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
_STRUCT_ENUM_PREFIX_RE = re.compile(r"^enum\s*\{(?P<body>[^}]*)\}\s*")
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
    fms_match_label: str | None = None
    has_disabled_fms: bool = False


def _read_uint_le(data: bytes) -> int:
    return int.from_bytes(data, byteorder="little", signed=False)


def _read_int_le(data: bytes, *, signed: bool) -> int:
    return int.from_bytes(data, byteorder="little", signed=signed)


def _normalize_entry_name(name: str) -> str:
    if name.startswith("NT:") or name.startswith("DS:/"):
        cleaned = name[3:]
    else:
        cleaned = name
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


@dataclass(frozen=True, slots=True)
class _StructField:
    name: str
    type_name: str
    bit_offset: int
    bit_width: int
    is_signed: bool
    enum_map: dict[int, str]


@dataclass(frozen=True, slots=True)
class _DecodedDsState:
    enabled: bool | None = None
    auto: bool | None = None
    test: bool | None = None
    estop: bool | None = None
    fms: bool | None = None
    has_explicit_enabled: bool = False


def _parse_enum_body(body: str) -> dict[int, str]:
    mapping: dict[int, str] = {}
    for entry in body.split(","):
        item = entry.strip()
        if not item or "=" not in item:
            continue
        k, v = item.split("=", 1)
        try:
            mapping[int(v.strip(), 0)] = k.strip().lower()
        except ValueError:
            continue
    return mapping


def _parse_struct_schema(schema_text: str) -> list[_StructField] | None:
    """Parse a WPILib structschema string into ordered field descriptors with bit offsets."""
    bit_offset = 0
    in_bitfield_bits_remaining = 0
    in_bitfield_unit_bits = 0
    fields: list[_StructField] = []

    for raw_decl in schema_text.split(";"):
        decl = raw_decl.strip()
        if not decl:
            continue
        enum_map: dict[int, str] = {}
        enum_match = _STRUCT_ENUM_PREFIX_RE.match(decl)
        if enum_match is not None:
            enum_map = _parse_enum_body(enum_match.group("body"))
            decl = decl[enum_match.end() :]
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
        is_signed = type_name.startswith("int")

        if bits_raw is not None and arr_raw is None:
            if type_name in _FLOAT_SCALAR_TYPES:
                return None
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

            fields.append(
                _StructField(
                    name=field_name,
                    type_name=type_name,
                    bit_offset=field_bit_start,
                    bit_width=field_bits,
                    is_signed=is_signed,
                    enum_map=enum_map,
                )
            )
            continue

        if in_bitfield_bits_remaining > 0:
            bit_offset += in_bitfield_bits_remaining
            in_bitfield_bits_remaining = 0
            in_bitfield_unit_bits = 0

        count = int(arr_raw) if arr_raw is not None else 1
        field_bits = base_bits * count
        field_bit_start = bit_offset
        fields.append(
            _StructField(
                name=field_name,
                type_name=type_name,
                bit_offset=field_bit_start,
                bit_width=field_bits,
                is_signed=is_signed,
                enum_map=enum_map,
            )
        )
        bit_offset += field_bits

    return fields or None


def _parse_struct_control_word_layout(schema_text: str) -> tuple[int, int] | None:
    """Parse a WPILib structschema string and return `(byte_offset, byte_size)` for `control_word`."""
    fields = _parse_struct_schema(schema_text)
    if not fields:
        return None
    for field in fields:
        if field.name == "control_word":
            return (field.bit_offset // 8, max(1, (field.bit_width + 7) // 8))
    return None


def _extract_struct_field_int(payload: bytes, field: _StructField) -> int | None:
    if field.type_name in _FLOAT_SCALAR_TYPES:
        return None
    byte_start = field.bit_offset // 8
    bit_in_byte = field.bit_offset % 8
    total_bits = bit_in_byte + field.bit_width
    byte_count = (total_bits + 7) // 8
    if byte_count <= 0 or byte_start + byte_count > len(payload):
        return None
    raw = _read_uint_le(payload[byte_start : byte_start + byte_count])
    mask = (1 << field.bit_width) - 1
    val = (raw >> bit_in_byte) & mask
    if field.is_signed and field.bit_width > 0 and (val & (1 << (field.bit_width - 1))):
        val -= 1 << field.bit_width
    return val


def _decode_mode_token(
    label: str,
) -> tuple[bool | None, bool | None, bool | None, bool | None]:
    """Map mode/state label to `(enabled_hint, auto, test, estop)`."""
    norm = label.strip("\x00").strip().lower()
    if not norm:
        return (None, None, None, None)
    if "estop" in norm or "emergency" in norm:
        return (False, None, None, True)
    if "auto" in norm:
        en_hint = False if "disabled" in norm else True
        return (en_hint, True, False, False)
    if "test" in norm or "utility" in norm:
        en_hint = False if "disabled" in norm else True
        return (en_hint, False, True, False)
    if "teleop" in norm:
        en_hint = False if "disabled" in norm else True
        return (en_hint, False, False, False)
    if "disabled" in norm or norm == "none":
        return (False, None, None, False)
    if "enabled" in norm:
        return (True, None, None, False)
    return (None, None, None, None)


def _decode_bitmask_word(cw: int, *, kind: str) -> _DecodedDsState:
    if kind == "status_word":
        # WPILib 2027 StatusWord raw bitmask: 0x003=mode, 0x004=enabled, 0x008=estop; 0x010=brownout (ignored).
        robot_mode = cw & 0x03
        return _DecodedDsState(
            enabled=bool(cw & 0x04),
            auto=robot_mode == 1,
            test=robot_mode == 3,
            estop=bool(cw & 0x08),
            fms=None,
            has_explicit_enabled=True,
        )
    if kind == "control_data":
        # Systemcore/Dscomm ControlData: bit0=enabled, bits1..2=mode, bit3=estop.
        robot_mode = (cw >> 1) & 0x03
        return _DecodedDsState(
            enabled=bool(cw & 0x01),
            auto=robot_mode == 1,
            test=robot_mode == 3,
            estop=bool(cw & 0x08),
            fms=None,
            has_explicit_enabled=True,
        )
    # Legacy ControlWord bitmask: bit0=enabled, bit1=auto, bit2=test, bit3=estop, bit4=fms.
    return _DecodedDsState(
        enabled=bool(cw & 0x01),
        auto=bool(cw & 0x02),
        test=bool(cw & 0x04),
        estop=bool(cw & 0x08),
        fms=bool(cw & 0x10),
        has_explicit_enabled=True,
    )


def _decode_dynamic_ds_struct(
    fields: list[_StructField],
    payload: bytes,
    *,
    word_kind: str,
) -> _DecodedDsState | None:
    """Decode DS enabled/mode/estop/fms state from a dynamically parsed WPILib structschema."""
    enabled: bool | None = None
    auto: bool | None = None
    test: bool | None = None
    estop: bool | None = None
    fms: bool | None = None
    has_explicit_enabled = False
    matched_any = False

    def _norm(name: str) -> str:
        return name.lower().replace("_", "")

    for field in fields:
        fname = _norm(field.name)
        if fname in ("enabled", "enable", "robotenabled", "isenabled"):
            val = _extract_struct_field_int(payload, field)
            if val is not None:
                enabled = bool(val)
                has_explicit_enabled = True
                matched_any = True
        elif fname in ("disabled", "isdisabled"):
            val = _extract_struct_field_int(payload, field)
            if val is not None and enabled is None:
                enabled = not bool(val)
                has_explicit_enabled = True
                matched_any = True
        elif fname in ("autonomous", "auto", "isauto", "isautonomous"):
            val = _extract_struct_field_int(payload, field)
            if val is not None:
                auto = bool(val)
                matched_any = True
        elif fname in ("teleop", "teleoperated", "isteleop", "isteleoperated"):
            val = _extract_struct_field_int(payload, field)
            if val is not None and bool(val):
                if auto is None:
                    auto = False
                if test is None:
                    test = False
                matched_any = True
        elif fname in ("test", "utility", "istest", "isutility"):
            val = _extract_struct_field_int(payload, field)
            if val is not None:
                test = bool(val)
                matched_any = True
        elif fname in ("estop", "emergencystop", "estopped", "isestop", "isestopped"):
            val = _extract_struct_field_int(payload, field)
            if val is not None:
                estop = bool(val)
                matched_any = True
        elif fname in ("fms", "fmsattached", "isfms", "isfmsattached"):
            val = _extract_struct_field_int(payload, field)
            if val is not None:
                fms = bool(val)
                matched_any = True
        elif fname in ("mode", "robotmode", "state", "robotstate"):
            val = _extract_struct_field_int(payload, field)
            if val is not None:
                matched_any = True
                if val in field.enum_map:
                    en_hint, m_auto, m_test, m_estop = _decode_mode_token(field.enum_map[val])
                    if m_auto is not None:
                        auto = m_auto
                    if m_test is not None:
                        test = m_test
                    if m_estop is True:
                        estop = True
                    elif estop is None and m_estop is False:
                        estop = False
                    if en_hint is not None and enabled is None:
                        enabled = en_hint
                        if "enabled" in field.enum_map[val] or "disabled" in field.enum_map[val]:
                            has_explicit_enabled = True
                else:
                    if val == 0:
                        if enabled is None:
                            enabled = False
                    elif val == 1:
                        auto = True
                        test = False
                        if enabled is None:
                            enabled = True
                    elif val == 2:
                        auto = False
                        test = False
                        if enabled is None:
                            enabled = True
                    elif val == 3:
                        auto = False
                        test = True
                        if enabled is None:
                            enabled = True
                    elif val == 4 and word_kind == "robot_state":
                        estop = True
                        if enabled is None:
                            enabled = False

    if matched_any:
        return _DecodedDsState(
            enabled=enabled,
            auto=auto,
            test=test,
            estop=estop,
            fms=fms,
            has_explicit_enabled=has_explicit_enabled,
        )

    for field in fields:
        fname = _norm(field.name)
        if fname in ("controlword", "statusword", "word", "flags", "raw", "value"):
            val = _extract_struct_field_int(payload, field)
            if val is not None:
                if word_kind == "robot_state":
                    if val == 0:
                        return _DecodedDsState(enabled=False, auto=False, test=False, estop=False)
                    if val == 1:
                        return _DecodedDsState(enabled=True, auto=True, test=False, estop=False)
                    if val == 2:
                        return _DecodedDsState(enabled=True, auto=False, test=False, estop=False)
                    if val == 3:
                        return _DecodedDsState(enabled=True, auto=False, test=True, estop=False)
                    if val == 4:
                        return _DecodedDsState(enabled=False, auto=False, test=False, estop=True)
                    return None
                return _decode_bitmask_word(val, kind=word_kind)

    return None


def _parse_match_type_token(raw: str) -> str | None:
    norm = raw.strip("\x00").strip().lower()
    if not norm:
        return None
    if "::" in norm:
        norm = norm.rsplit("::", 1)[-1]
    if norm.startswith("k") and len(norm) > 1:
        candidate = norm[1:]
        if candidate in (
            "p",
            "prac",
            "practice",
            "q",
            "qual",
            "qualification",
            "e",
            "elim",
            "elimination",
            "playoff",
        ):
            norm = candidate
    if norm in ("p", "prac", "practice"):
        return "P"
    if norm in ("q", "qual", "qualification"):
        return "Q"
    if norm in ("e", "elim", "elimination", "playoff"):
        return "E"
    return None


def _parse_match_type_value(
    payload: bytes,
    entry_type: str,
    struct_schemas: dict[str, list[_StructField]],
) -> str | None:
    if entry_type == "string":
        return _parse_match_type_token(payload.decode("utf-8", errors="replace"))
    if entry_type.startswith("struct:"):
        fields = struct_schemas.get(entry_type[len("struct:") :])
        if not fields:
            return None
        target = next(
            (f for f in fields if f.name.lower().replace("_", "") in ("matchtype", "type", "value", "state")),
            fields[0] if len(fields) == 1 else None,
        )
        if target is None:
            return None
        val = _extract_struct_field_int(payload, target)
        if val is None:
            return None
        if val in target.enum_map:
            return _parse_match_type_token(target.enum_map[val])
        return {1: "P", 2: "Q", 3: "E"}.get(val)
    if (entry_type in _INT_SCALAR_TYPES or entry_type == "") and 1 <= len(payload) <= 8:
        val = _read_int_le(payload, signed=entry_type.startswith("int"))
        return {1: "P", 2: "Q", 3: "E"}.get(val)
    return None


def _parse_match_number_value(
    payload: bytes,
    entry_type: str,
    struct_schemas: dict[str, list[_StructField]],
) -> int | None:
    val: int | None = None
    if entry_type == "string":
        text = payload.decode("utf-8", errors="replace").strip("\x00").strip()
        if text.isdigit():
            val = int(text)
    elif entry_type.startswith("struct:"):
        fields = struct_schemas.get(entry_type[len("struct:") :])
        if not fields:
            return None
        target = next(
            (
                f
                for f in fields
                if f.name.lower().replace("_", "") in ("matchnumber", "matchnum", "number", "value")
            ),
            fields[0] if len(fields) == 1 else None,
        )
        if target is None:
            return None
        val = _extract_struct_field_int(payload, target)
    elif (entry_type in _INT_SCALAR_TYPES or entry_type == "") and 1 <= len(payload) <= 8:
        val = _read_int_le(payload, signed=entry_type.startswith("int"))
    if val is not None and val > 0:
        return val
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
            status_word_ids: set[int] = set()
            robot_state_ids: set[int] = set()
            dscomm_control_ids: set[int] = set()
            systemcore_control_ids: set[int] = set()
            match_type_ids: set[int] = set()
            match_number_ids: set[int] = set()
            schema_entry_names: dict[int, str] = {}
            entry_types: dict[int, str] = {}
            struct_schemas: dict[str, list[_StructField]] = {}
            struct_control_word_layouts: dict[str, tuple[int, int]] = {}

            saw_ds_record = False
            saw_explicit_enabled_record = False
            saw_explicit_estop_record = False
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
            seen_match_type: str | None = None
            seen_match_number: int | None = None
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
                            elif name in _STATUS_WORD_ENTRY_NAMES:
                                status_word_ids.add(target_id)
                            elif name in _ROBOT_STATE_ENTRY_NAMES:
                                robot_state_ids.add(target_id)
                            elif name in _DSCOMM_CONTROL_DATA_ENTRY_NAMES:
                                dscomm_control_ids.add(target_id)
                            elif name in _MATCH_TYPE_ENTRY_NAMES:
                                match_type_ids.add(target_id)
                            elif name in _MATCH_NUMBER_ENTRY_NAMES:
                                match_number_ids.add(target_id)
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
                        status_word_ids.discard(target_id)
                        robot_state_ids.discard(target_id)
                        dscomm_control_ids.discard(target_id)
                        match_type_ids.discard(target_id)
                        match_number_ids.discard(target_id)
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
                    or entry_id in status_word_ids
                    or entry_id in robot_state_ids
                    or entry_id in dscomm_control_ids
                    or entry_id in match_type_ids
                    or entry_id in match_number_ids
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
                        schema_name = schema_entry_names[entry_id]
                        schema_text = payload.decode("utf-8", errors="replace").strip("\x00").strip()
                        fields = _parse_struct_schema(schema_text)
                        if fields is not None:
                            struct_schemas[schema_name] = fields
                        layout = _parse_struct_control_word_layout(schema_text)
                        if layout is not None:
                            struct_control_word_layouts[schema_name] = layout
                    elif entry_id in enabled_ids and len(payload) >= 1:
                        saw_ds_record = True
                        saw_explicit_enabled_record = True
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
                        saw_explicit_estop_record = True
                        cur_estop = bool(payload[0])
                        _apply_state(ts_us, raw_enabled and not cur_estop, cur_auto, cur_test)
                    elif entry_id in fms_ids and len(payload) >= 1:
                        fms_attached = bool(payload[0]) or (fms_attached is True)
                    elif entry_id in mode_ids:
                        en_hint, m_auto, m_test, m_estop = _decode_mode_token(
                            payload.decode("utf-8", errors="replace")
                        )
                        if en_hint is not None or m_auto is not None or m_test is not None or m_estop is not None:
                            saw_ds_record = True
                            if m_estop:
                                cur_estop = True
                                _apply_state(ts_us, False, cur_auto, cur_test)
                            elif m_auto is not None or m_test is not None:
                                next_auto = cur_auto if m_auto is None else m_auto
                                next_test = cur_test if m_test is None else m_test
                                if not saw_explicit_enabled_record and en_hint is not None:
                                    raw_enabled = en_hint
                                _apply_state(
                                    ts_us,
                                    (raw_enabled and not cur_estop) if not saw_explicit_enabled_record else cur_enabled,
                                    next_auto,
                                    next_test,
                                )
                            elif en_hint is False:
                                if not saw_explicit_enabled_record:
                                    raw_enabled = False
                                _apply_state(
                                    ts_us,
                                    False if not saw_explicit_enabled_record else cur_enabled,
                                    cur_auto,
                                    cur_test,
                                )
                    elif entry_id in control_ids and len(payload) >= 1:
                        etype = entry_types.get(entry_id, "")
                        decoded: _DecodedDsState | None = None
                        if etype.startswith(("proto:", "protobuf:")):
                            decoded = None
                        elif etype.startswith("struct:"):
                            struct_name = etype[len("struct:") :]
                            schema_fields = struct_schemas.get(struct_name)
                            if schema_fields is not None:
                                decoded = _decode_dynamic_ds_struct(
                                    schema_fields, payload, word_kind="control_word"
                                )
                            elif etype == "struct:ControlWord" and len(payload) == 8:
                                cw = _read_uint_le(payload[:8])
                                robot_mode = (cw >> 56) & 0x03
                                decoded = _DecodedDsState(
                                    enabled=bool((cw >> 58) & 1),
                                    auto=robot_mode == 1,
                                    test=robot_mode == 3,
                                    estop=bool((cw >> 59) & 1),
                                    fms=bool((cw >> 60) & 1),
                                    has_explicit_enabled=True,
                                )
                        elif (etype in _INT_SCALAR_TYPES or etype == "") and len(payload) >= 4:
                            cw = _read_uint_le(payload[:8] if len(payload) >= 8 else payload[:4])
                            decoded = _decode_bitmask_word(cw, kind="control_word")

                        if decoded is not None:
                            saw_ds_record = True
                            if decoded.enabled is not None:
                                saw_explicit_enabled_record = True
                            if decoded.estop is not None:
                                saw_explicit_estop_record = True
                            if decoded.fms is True:
                                fms_attached = True
                            elif decoded.fms is False and fms_attached is None:
                                fms_attached = False
                            next_enabled = raw_enabled if decoded.enabled is None else decoded.enabled
                            next_estop = cur_estop if decoded.estop is None else decoded.estop
                            next_auto = cur_auto if decoded.auto is None else decoded.auto
                            next_test = cur_test if decoded.test is None else decoded.test
                            raw_enabled = next_enabled
                            cur_estop = next_estop
                            _apply_state(ts_us, next_enabled and not next_estop, next_auto, next_test)
                    elif entry_id in status_word_ids and len(payload) >= 1:
                        etype = entry_types.get(entry_id, "")
                        decoded = None
                        # Fail open on protobuf or schema-less struct:StatusWord.
                        if etype.startswith(("proto:", "protobuf:")):
                            decoded = None
                        elif etype.startswith("struct:"):
                            schema_fields = struct_schemas.get(etype[len("struct:") :])
                            if schema_fields is not None:
                                decoded = _decode_dynamic_ds_struct(
                                    schema_fields, payload, word_kind="status_word"
                                )
                        elif (etype in _INT_SCALAR_TYPES or etype == "") and 1 <= len(payload) <= 8:
                            decoded = _decode_bitmask_word(
                                _read_uint_le(payload), kind="status_word"
                            )

                        if decoded is not None:
                            saw_ds_record = True
                            if decoded.enabled is not None:
                                saw_explicit_enabled_record = True
                            if decoded.estop is not None:
                                saw_explicit_estop_record = True
                            if decoded.fms is True:
                                fms_attached = True
                            elif decoded.fms is False and fms_attached is None:
                                fms_attached = False
                            next_enabled = raw_enabled if decoded.enabled is None else decoded.enabled
                            next_estop = cur_estop if decoded.estop is None else decoded.estop
                            next_auto = cur_auto if decoded.auto is None else decoded.auto
                            next_test = cur_test if decoded.test is None else decoded.test
                            raw_enabled = next_enabled
                            cur_estop = next_estop
                            _apply_state(ts_us, next_enabled and not next_estop, next_auto, next_test)
                    elif entry_id in robot_state_ids and len(payload) >= 1:
                        etype = entry_types.get(entry_id, "")
                        decoded = None
                        # Fail open on protobuf or schema-less struct:RobotState.
                        if etype.startswith(("proto:", "protobuf:")):
                            decoded = None
                        elif etype == "string":
                            en_hint, m_auto, m_test, m_estop = _decode_mode_token(
                                payload.decode("utf-8", errors="replace")
                            )
                            if (
                                en_hint is not None
                                or m_auto is not None
                                or m_test is not None
                                or m_estop is not None
                            ):
                                decoded = _DecodedDsState(
                                    enabled=en_hint,
                                    auto=m_auto,
                                    test=m_test,
                                    estop=m_estop,
                                    has_explicit_enabled=False,
                                )
                        elif etype.startswith("struct:"):
                            schema_fields = struct_schemas.get(etype[len("struct:") :])
                            if schema_fields is not None:
                                decoded = _decode_dynamic_ds_struct(
                                    schema_fields, payload, word_kind="robot_state"
                                )
                        elif (etype in _INT_SCALAR_TYPES or etype == "") and 1 <= len(payload) <= 8:
                            val = _read_int_le(payload, signed=etype.startswith("int"))
                            if val in (0, 1, 2, 3, 4):
                                decoded = _DecodedDsState(
                                    enabled=val in (1, 2, 3),
                                    auto=val == 1,
                                    test=val == 3,
                                    estop=val == 4,
                                    has_explicit_enabled=False,
                                )

                        if decoded is not None:
                            saw_ds_record = True
                            if decoded.fms is True:
                                fms_attached = True
                            elif decoded.fms is False and fms_attached is None:
                                fms_attached = False
                            next_auto = cur_auto if decoded.auto is None else decoded.auto
                            next_test = cur_test if decoded.test is None else decoded.test
                            if decoded.estop is True:
                                cur_estop = True
                                _apply_state(ts_us, False, next_auto, next_test)
                            else:
                                if decoded.estop is False and not saw_explicit_estop_record:
                                    cur_estop = False
                                if decoded.has_explicit_enabled and decoded.enabled is not None:
                                    saw_explicit_enabled_record = True
                                    raw_enabled = decoded.enabled
                                    _apply_state(
                                        ts_us,
                                        raw_enabled and not cur_estop,
                                        next_auto,
                                        next_test,
                                    )
                                elif not saw_explicit_enabled_record and decoded.enabled is not None:
                                    raw_enabled = decoded.enabled
                                    _apply_state(
                                        ts_us,
                                        raw_enabled and not cur_estop,
                                        next_auto,
                                        next_test,
                                    )
                                else:
                                    _apply_state(ts_us, cur_enabled, next_auto, next_test)
                    elif entry_id in dscomm_control_ids:
                        etype = entry_types.get(entry_id, "")
                        decoded = None
                        # Fail open on protobuf/raw/unknown payloads without affecting valid_wpilog.
                        if etype.startswith("struct:"):
                            schema_fields = struct_schemas.get(etype[len("struct:") :])
                            if schema_fields is not None:
                                decoded = _decode_dynamic_ds_struct(
                                    schema_fields, payload, word_kind="control_data"
                                )
                        elif etype in _INT_SCALAR_TYPES and 1 <= len(payload) <= 8:
                            decoded = _decode_bitmask_word(
                                _read_uint_le(payload), kind="control_data"
                            )

                        if decoded is not None:
                            saw_ds_record = True
                            if decoded.enabled is not None:
                                saw_explicit_enabled_record = True
                            if decoded.estop is not None:
                                saw_explicit_estop_record = True
                            if decoded.fms is True:
                                fms_attached = True
                            elif decoded.fms is False and fms_attached is None:
                                fms_attached = False
                            next_enabled = raw_enabled if decoded.enabled is None else decoded.enabled
                            next_estop = cur_estop if decoded.estop is None else decoded.estop
                            next_auto = cur_auto if decoded.auto is None else decoded.auto
                            next_test = cur_test if decoded.test is None else decoded.test
                            raw_enabled = next_enabled
                            cur_estop = next_estop
                            _apply_state(ts_us, next_enabled and not next_estop, next_auto, next_test)
                    elif entry_id in match_type_ids:
                        parsed_mt = _parse_match_type_value(
                            payload, entry_types.get(entry_id, ""), struct_schemas
                        )
                        if parsed_mt is not None:
                            seen_match_type = parsed_mt
                    elif entry_id in match_number_ids:
                        parsed_mn = _parse_match_number_value(
                            payload, entry_types.get(entry_id, ""), struct_schemas
                        )
                        if parsed_mn is not None:
                            seen_match_number = parsed_mn
                    elif entry_id in systemcore_control_ids and len(payload) >= 1:
                        etype = entry_types.get(entry_id, "")
                        if etype.startswith(("proto:", "protobuf:")):
                            continue
                        struct_name = etype[len("struct:") :] if etype.startswith("struct:") else ""
                        layout = struct_control_word_layouts.get(struct_name)
                        if layout is not None:
                            offset, size = layout
                            if offset + size <= len(payload) and size > 0:
                                saw_ds_record = True
                                saw_explicit_enabled_record = True
                                saw_explicit_estop_record = True
                                cw = _read_uint_le(payload[offset : offset + size])
                                decoded = _decode_bitmask_word(cw, kind="control_data")
                                raw_enabled = bool(decoded.enabled)
                                cur_estop = bool(decoded.estop)
                                _apply_state(
                                    ts_us,
                                    raw_enabled and not cur_estop,
                                    bool(decoded.auto),
                                    bool(decoded.test),
                                )
                        elif struct_name in struct_schemas:
                            decoded = _decode_dynamic_ds_struct(
                                struct_schemas[struct_name], payload, word_kind="control_data"
                            )
                            if decoded is not None:
                                saw_ds_record = True
                                if decoded.enabled is not None:
                                    saw_explicit_enabled_record = True
                                if decoded.estop is not None:
                                    saw_explicit_estop_record = True
                                if decoded.fms is True:
                                    fms_attached = True
                                elif decoded.fms is False and fms_attached is None:
                                    fms_attached = False
                                next_enabled = (
                                    raw_enabled if decoded.enabled is None else decoded.enabled
                                )
                                next_estop = cur_estop if decoded.estop is None else decoded.estop
                                next_auto = cur_auto if decoded.auto is None else decoded.auto
                                next_test = cur_test if decoded.test is None else decoded.test
                                raw_enabled = next_enabled
                                cur_estop = next_estop
                                _apply_state(
                                    ts_us, next_enabled and not next_estop, next_auto, next_test
                                )
                        elif (
                            etype == "struct:ControlData"
                            or etype in _INT_SCALAR_TYPES
                            or etype == ""
                        ) and len(payload) >= 4:
                            offset, size = 0, (8 if len(payload) >= 8 else 4)
                            if offset + size <= len(payload) and size > 0:
                                saw_ds_record = True
                                saw_explicit_enabled_record = True
                                saw_explicit_estop_record = True
                                cw = _read_uint_le(payload[offset : offset + size])
                                decoded = _decode_bitmask_word(cw, kind="control_data")
                                raw_enabled = bool(decoded.enabled)
                                cur_estop = bool(decoded.estop)
                                _apply_state(
                                    ts_us,
                                    raw_enabled and not cur_estop,
                                    bool(decoded.auto),
                                    bool(decoded.test),
                                )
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
            fms_match_label = (
                f"{seen_match_type}{seen_match_number}"
                if (
                    fms_attached is True
                    and seen_match_type in ("P", "Q", "E")
                    and seen_match_number is not None
                    and seen_match_number > 0
                )
                else None
            )
            has_disabled_fms = bool(fms_attached is True and was_enabled is False)
            return WpilogInspection(
                valid_wpilog=True,
                was_enabled=was_enabled,
                enabled_duration_seconds=enabled_s,
                had_autonomous=had_auto,
                had_teleop=had_teleop,
                had_test=had_test,
                duration_seconds=duration_s,
                fms_attached=fms_attached,
                fms_match_label=fms_match_label,
                has_disabled_fms=has_disabled_fms,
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
