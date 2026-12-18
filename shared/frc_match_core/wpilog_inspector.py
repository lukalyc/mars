"""Pure-Python streaming WPILib DataLog (`.wpilog`) inspector.

Reads only record headers and Driver Station enabled/auto/FMS state transitions
while seeking past telemetry payloads, keeping inspection fast (~0.2-0.5s for
150 MB logs) and memory-bounded.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

from pydantic import BaseModel

_WPILOG_MAGIC = b"WPILOG"
_WPILOG_VERSION = 0x0100
_MAX_INSPECT_RECORD_BYTES = 16 * 1024 * 1024

_ENABLED_ENTRY_NAMES = frozenset(
    {
        "DS:enabled",
        "/DriverStation/Enabled",
        "DriverStation/Enabled",
        "RealOutputs/DS/Enabled",
    }
)
_AUTO_ENTRY_NAMES = frozenset(
    {
        "DS:autonomous",
        "/DriverStation/Autonomous",
        "DriverStation/Autonomous",
    }
)
_TEST_ENTRY_NAMES = frozenset(
    {
        "DS:test",
        "/DriverStation/Test",
        "DriverStation/Test",
    }
)
_FMS_ENTRY_NAMES = frozenset(
    {
        "DS:fms",
        "/DriverStation/FMSAttached",
        "DriverStation/FMSAttached",
    }
)
_CONTROL_WORD_ENTRY_NAMES = frozenset(
    {
        "DS:controlWord",
        "/DriverStation/ControlWord",
        "NT:/FMSInfo/FMSControlData",
        "/FMSInfo/FMSControlData",
    }
)


class WpilogInspection(BaseModel):
    """Summary of robot enabled/mode state extracted from a `.wpilog` file."""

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


def inspect_wpilog(path: Path) -> WpilogInspection:
    """Stream-inspect a `.wpilog` file for DS enabled/auto/teleop/test/FMS state.

    Returns `was_enabled=None` if the file is not a valid `.wpilog` or contains no
    recognized Driver Station state entries (for example, synthetic test payloads).
    """
    if not path.is_file():
        return WpilogInspection()

    try:
        file_size = path.stat().st_size
        if file_size < 12:
            return WpilogInspection()

        with open(path, "rb") as fh:
            header = fh.read(12)
            if len(header) < 12 or header[:6] != _WPILOG_MAGIC:
                return WpilogInspection()
            version, extra_len = struct.unpack("<HI", header[6:12])
            if version != _WPILOG_VERSION:
                return WpilogInspection()
            if extra_len > 0:
                if fh.tell() + extra_len > file_size:
                    return WpilogInspection(valid_wpilog=True)
                fh.seek(extra_len, os.SEEK_CUR)

            enabled_ids: set[int] = set()
            auto_ids: set[int] = set()
            test_ids: set[int] = set()
            fms_ids: set[int] = set()
            control_ids: set[int] = set()
            entry_types: dict[int, str] = {}

            saw_ds_record = False
            min_ts_us: int | None = None
            max_ts_us: int | None = None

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

                pos = fh.tell()
                if payload_size < 0 or pos + payload_size > file_size:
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
                            name = payload[9:name_end].decode("utf-8", errors="replace")
                            type_len = struct.unpack_from("<I", payload, name_end)[0]
                            type_end = name_end + 4 + type_len
                            if type_end <= len(payload):
                                entry_types[target_id] = payload[name_end + 4 : type_end].decode(
                                    "utf-8", errors="replace"
                                )
                            if name in _ENABLED_ENTRY_NAMES:
                                enabled_ids.add(target_id)
                            elif name in _AUTO_ENTRY_NAMES:
                                auto_ids.add(target_id)
                            elif name in _TEST_ENTRY_NAMES:
                                test_ids.add(target_id)
                            elif name in _FMS_ENTRY_NAMES:
                                fms_ids.add(target_id)
                            elif name in _CONTROL_WORD_ENTRY_NAMES:
                                control_ids.add(target_id)
                    # Control Finish record (type == 1)
                    elif payload[0] == 1 and len(payload) >= 5:
                        target_id = struct.unpack_from("<I", payload, 1)[0]
                        enabled_ids.discard(target_id)
                        auto_ids.discard(target_id)
                        test_ids.discard(target_id)
                        fms_ids.discard(target_id)
                        control_ids.discard(target_id)
                        entry_types.pop(target_id, None)
                elif (
                    entry_id in enabled_ids
                    or entry_id in auto_ids
                    or entry_id in test_ids
                    or entry_id in fms_ids
                    or entry_id in control_ids
                ):
                    if payload_size > _MAX_INSPECT_RECORD_BYTES:
                        truncated = True
                        break
                    payload = fh.read(payload_size)
                    if len(payload) < payload_size:
                        truncated = True
                        break
                    if entry_id in enabled_ids and len(payload) >= 1:
                        saw_ds_record = True
                        _apply_state(ts_us, bool(payload[0]), cur_auto, cur_test)
                    elif entry_id in auto_ids and len(payload) >= 1:
                        saw_ds_record = True
                        _apply_state(ts_us, cur_enabled, bool(payload[0]), cur_test)
                    elif entry_id in test_ids and len(payload) >= 1:
                        saw_ds_record = True
                        _apply_state(ts_us, cur_enabled, cur_auto, bool(payload[0]))
                    elif entry_id in fms_ids and len(payload) >= 1:
                        fms_attached = bool(payload[0]) or (fms_attached is True)
                    elif entry_id in control_ids and len(payload) >= 4:
                        saw_ds_record = True
                        cw = _read_uint_le(payload[:8] if len(payload) >= 8 else payload[:4])
                        cw_enabled = bool(cw & 0x01)
                        cw_auto = bool(cw & 0x02)
                        cw_test = bool(cw & 0x04)
                        cw_fms = bool(cw & 0x10)
                        if cw_fms:
                            fms_attached = True
                        elif fms_attached is None:
                            fms_attached = False
                        _apply_state(ts_us, cw_enabled, cw_auto, cw_test)
                else:
                    fh.seek(payload_size, os.SEEK_CUR)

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
    except OSError:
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
) -> Path:
    """Write a valid `.wpilog` binary file with DS enabled/auto/FMS records for testing."""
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
    dest.write_bytes(b"".join(chunks))
    return dest
