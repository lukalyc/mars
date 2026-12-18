"""Pure-Python seekable VP8 WebM fixture generator for Debrief Player Playwright E2E tests."""

from __future__ import annotations

import struct
from pathlib import Path

# RFC 6386 Section 13.4 default token coefficient update probabilities (4 x 8 x 3 x 11).
# fmt: off
_COEFF_UPDATE_PROBS: tuple[tuple[tuple[tuple[int, ...], ...], ...], ...] = (
    (
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((176, 246, 255, 255, 255, 255, 255, 255, 255, 255, 255), (223, 241, 252, 255, 255, 255, 255, 255, 255, 255, 255), (249, 253, 253, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 244, 252, 255, 255, 255, 255, 255, 255, 255, 255), (234, 254, 254, 255, 255, 255, 255, 255, 255, 255, 255), (253, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 246, 254, 255, 255, 255, 255, 255, 255, 255, 255), (239, 253, 254, 255, 255, 255, 255, 255, 255, 255, 255), (254, 255, 254, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 248, 254, 255, 255, 255, 255, 255, 255, 255, 255), (251, 255, 254, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 253, 254, 255, 255, 255, 255, 255, 255, 255, 255), (251, 254, 254, 255, 255, 255, 255, 255, 255, 255, 255), (254, 255, 254, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 254, 253, 255, 254, 255, 255, 255, 255, 255, 255), (250, 255, 254, 255, 254, 255, 255, 255, 255, 255, 255), (254, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
    ),
    (
        ((217, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (225, 252, 241, 253, 255, 255, 254, 255, 255, 255, 255), (234, 250, 241, 250, 253, 255, 253, 254, 255, 255, 255)),
        ((255, 254, 255, 255, 255, 255, 255, 255, 255, 255, 255), (223, 254, 254, 255, 255, 255, 255, 255, 255, 255, 255), (238, 253, 254, 254, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 248, 254, 255, 255, 255, 255, 255, 255, 255, 255), (249, 254, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 253, 255, 255, 255, 255, 255, 255, 255, 255, 255), (247, 254, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 253, 255, 255, 255, 255, 255, 255, 255, 255, 255), (252, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 254, 255, 255, 255, 255, 255, 255, 255, 255, 255), (253, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 254, 253, 255, 255, 255, 255, 255, 255, 255, 255), (250, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (254, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
    ),
    (
        ((186, 251, 250, 255, 255, 255, 255, 255, 255, 255, 255), (234, 251, 244, 254, 255, 255, 255, 255, 255, 255, 255), (251, 251, 243, 253, 254, 255, 254, 255, 255, 255, 255)),
        ((255, 253, 254, 255, 255, 255, 255, 255, 255, 255, 255), (236, 253, 254, 255, 255, 255, 255, 255, 255, 255, 255), (251, 253, 253, 255, 254, 255, 255, 255, 255, 255, 255)),
        ((255, 254, 254, 255, 255, 255, 255, 255, 255, 255, 255), (254, 254, 254, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 254, 255, 255, 255, 255, 255, 255, 255, 255, 255), (254, 254, 255, 255, 255, 255, 255, 255, 255, 255, 255), (254, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (254, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (254, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
    ),
    (
        ((248, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (250, 254, 252, 254, 255, 255, 255, 255, 255, 255, 255), (248, 254, 249, 253, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 253, 253, 255, 255, 255, 255, 255, 255, 255, 255), (246, 253, 253, 255, 255, 255, 255, 255, 255, 255, 255), (252, 254, 251, 254, 254, 255, 255, 255, 255, 255, 255)),
        ((255, 254, 252, 255, 255, 255, 255, 255, 255, 255, 255), (248, 254, 253, 255, 255, 255, 255, 255, 255, 255, 255), (253, 255, 254, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 251, 254, 255, 255, 255, 255, 255, 255, 255, 255), (245, 251, 254, 255, 255, 255, 255, 255, 255, 255, 255), (253, 253, 254, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 251, 253, 255, 255, 255, 255, 255, 255, 255, 255), (252, 253, 254, 255, 255, 255, 255, 255, 255, 255, 255), (255, 254, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 252, 255, 255, 255, 255, 255, 255, 255, 255, 255), (249, 255, 254, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 254, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 253, 255, 255, 255, 255, 255, 255, 255, 255), (250, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
        ((255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (254, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255), (255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255)),
    ),
)
# fmt: on


class _Vp8BoolEncoder:
    """Exact RFC 6386 Section 7.2 boolean arithmetic encoder."""

    def __init__(self) -> None:
        self.output = bytearray()
        self.range = 255
        self.bottom = 0
        self.bit_count = 24

    def _add_one_to_output(self) -> None:
        pos = len(self.output) - 1
        while pos >= 0:
            if self.output[pos] < 255:
                self.output[pos] += 1
                break
            self.output[pos] = 0
            pos -= 1

    def write_bit(self, prob: int, bit: int) -> None:
        split = 1 + (((self.range - 1) * prob) >> 8)
        if bit:
            self.bottom += split
            self.range -= split
        else:
            self.range = split

        while self.range < 128:
            self.range <<= 1
            if self.bottom & (1 << 31):
                self._add_one_to_output()
            self.bottom = (self.bottom << 1) & 0xFFFFFFFF
            self.bit_count -= 1
            if self.bit_count == 0:
                self.output.append((self.bottom >> 24) & 0xFF)
                self.bottom &= 0x00FFFFFF
                self.bit_count = 8

    def write_literal(self, value: int, bits: int) -> None:
        for shift in range(bits - 1, -1, -1):
            self.write_bit(128, (value >> shift) & 1)

    def finish(self) -> bytes:
        for _ in range(32):
            self.write_bit(128, 0)
        return bytes(self.output)


def _encode_vp8_16x16_keyframe() -> bytes:
    """Build a valid RFC 6386 16x16 VP8 keyframe (1 skipped macroblock, solid frame)."""
    enc = _Vp8BoolEncoder()
    # 1. Keyframe color_space=0, clamping_type=0
    enc.write_bit(128, 0)
    enc.write_bit(128, 0)
    # 2. segmentation_enabled=0
    enc.write_bit(128, 0)
    # 3. filter_type=0, loop_filter_level=0 (6 bits), sharpness_level=0 (3 bits), mb_lf_delta_enabled=0
    enc.write_bit(128, 0)
    enc.write_literal(0, 6)
    enc.write_literal(0, 3)
    enc.write_bit(128, 0)
    # 4. log2_nbr_of_dct_partitions=0 (1 token partition)
    enc.write_literal(0, 2)
    # 5. Quantizer indices: y_ac_qi=4, all 5 deltas not present
    enc.write_literal(4, 7)
    for _ in range(5):
        enc.write_bit(128, 0)
    # 6. refresh_entropy_probs=0
    enc.write_bit(128, 0)
    # 7. Token probability update flags = all 0
    for plane in _COEFF_UPDATE_PROBS:
        for band in plane:
            for ctx in band:
                for p in ctx:
                    enc.write_bit(p, 0)
    # 8. mb_no_skip_coeff=1, prob_skip_false=128
    enc.write_bit(128, 1)
    enc.write_literal(128, 8)
    # 9. Single 16x16 macroblock prediction record: skip=1, Y_MODE=DC_PRED (1,0), UV_MODE=DC_PRED (0)
    enc.write_bit(128, 1)
    enc.write_bit(145, 1)
    enc.write_bit(156, 0)
    enc.write_bit(142, 0)

    part0 = enc.finish()
    # Pad Partition 1 cleanly so libvpx's lookahead bool decoder never underruns.
    part1 = b"\x00\x00\x00\x00"

    frame_tag = (len(part0) << 5) | (1 << 4) | 0  # keyframe=0, version=0, show_frame=1
    header = (
        bytes((frame_tag & 0xFF, (frame_tag >> 8) & 0xFF, (frame_tag >> 16) & 0xFF))
        + b"\x9d\x01\x2a"
        + struct.pack("<HH", 16, 16)
    )
    return header + part0 + part1


def _ebml_vint(value: int, width: int | None = None) -> bytes:
    if width is not None:
        marker = 1 << (7 * width)
        return (marker | value).to_bytes(width, "big")
    for w in range(1, 9):
        limit = (1 << (7 * w)) - 2
        if value <= limit:
            marker = 1 << (7 * w)
            return (marker | value).to_bytes(w, "big")
    raise ValueError(f"EBML integer too large: {value}")


def _ebml_uint(value: int) -> bytes:
    if value == 0:
        return b"\x00"
    nbytes = (value.bit_length() + 7) // 8
    return value.to_bytes(nbytes, "big")


def _ebml_el(el_id: bytes, payload: bytes) -> bytes:
    return el_id + _ebml_vint(len(payload)) + payload


def _simple_block(track_num: int, rel_ts_ms: int, frame: bytes, keyframe: bool = True) -> bytes:
    flags = 0x80 if keyframe else 0x00
    return _ebml_vint(track_num) + struct.pack(">h", rel_ts_ms) + bytes((flags,)) + frame


def build_synthetic_webm(path: Path | None = None, *, duration_s: float = 60.0) -> bytes:
    """Create a seekable VP8 WebM file of `duration_s` seconds (1 keyframe/sec + Cues index)."""
    if duration_s < 2.0:
        raise ValueError("duration_s must be at least 2.0 seconds")

    duration_ms = int(round(duration_s * 1000.0))
    frame_bytes = _encode_vp8_16x16_keyframe()

    ebml_header = _ebml_el(
        b"\x1a\x45\xdf\xa3",
        b"".join(
            [
                _ebml_el(b"\x42\x86", b"\x01"),  # EBMLVersion = 1
                _ebml_el(b"\x42\xf7", b"\x01"),  # EBMLReadVersion = 1
                _ebml_el(b"\x42\xf2", b"\x04"),  # EBMLMaxIDLength = 4
                _ebml_el(b"\x42\xf3", b"\x08"),  # EBMLMaxSizeLength = 8
                _ebml_el(b"\x42\x82", b"webm"),  # DocType
                _ebml_el(b"\x42\x87", b"\x02"),  # DocTypeVersion = 2
                _ebml_el(b"\x42\x85", b"\x02"),  # DocTypeReadVersion = 2
            ]
        ),
    )

    info_el = _ebml_el(
        b"\x15\x49\xa9\x66",
        b"".join(
            [
                _ebml_el(b"\x2a\xd7\xb1", _ebml_uint(1_000_000)),  # TimestampScale = 1 ms
                _ebml_el(b"\x4d\x80", b"mars-e2e"),  # MuxingApp
                _ebml_el(b"\x57\x41", b"mars-e2e"),  # WritingApp
                _ebml_el(b"\x44\x89", struct.pack(">d", float(duration_ms))),  # Duration (ms)
            ]
        ),
    )

    video_el = _ebml_el(
        b"\xe0",
        b"".join(
            [
                _ebml_el(b"\xb0", _ebml_uint(16)),  # PixelWidth
                _ebml_el(b"\xba", _ebml_uint(16)),  # PixelHeight
            ]
        ),
    )

    track_entry_el = _ebml_el(
        b"\xae",
        b"".join(
            [
                _ebml_el(b"\xd7", b"\x01"),  # TrackNumber
                _ebml_el(b"\x73\xc5", b"\x01"),  # TrackUID
                _ebml_el(b"\x83", b"\x01"),  # TrackType = video
                _ebml_el(b"\x9c", b"\x00"),  # FlagLacing = 0
                _ebml_el(b"\x86", b"V_VP8"),  # CodecID
                _ebml_el(b"\x23\xe3\x83", _ebml_uint(1_000_000_000)),  # DefaultDuration = 1s
                video_el,
            ]
        ),
    )
    tracks_el = _ebml_el(b"\x16\x54\xae\x6b", track_entry_el)

    segment_body_prefix = info_el + tracks_el
    cluster_chunks: list[bytes] = []
    cue_points: list[bytes] = []
    cursor = len(segment_body_prefix)

    timestamps_ms = list(range(0, duration_ms, 1000))
    for ts_ms in timestamps_ms:
        block = _simple_block(1, 0, frame_bytes, keyframe=True)
        cluster_el = _ebml_el(
            b"\x1f\x43\xb6\x75",
            _ebml_el(b"\xe7", _ebml_uint(ts_ms)) + _ebml_el(b"\xa3", block),
        )
        cue_track_pos = _ebml_el(
            b"\xb7",
            _ebml_el(b"\xf7", b"\x01") + _ebml_el(b"\xf1", _ebml_uint(cursor)),
        )
        cue_point = _ebml_el(b"\xbb", _ebml_el(b"\xb3", _ebml_uint(ts_ms)) + cue_track_pos)
        cue_points.append(cue_point)
        cluster_chunks.append(cluster_el)
        cursor += len(cluster_el)

    cues_el = _ebml_el(b"\x1c\x53\xbb\x6b", b"".join(cue_points))
    segment_payload = segment_body_prefix + b"".join(cluster_chunks) + cues_el
    segment_el = b"\x18\x53\x80\x67" + _ebml_vint(len(segment_payload), width=4) + segment_payload
    blob = ebml_header + segment_el

    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
    return blob
