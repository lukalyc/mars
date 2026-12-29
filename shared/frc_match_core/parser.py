"""WPILib DataLogManager filename parsing and match label helpers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

MatchType = Literal["P", "Q", "E"]

WPILOG_REGEX = re.compile(
    r"^(?:FRC|WPILIB)_(?P<date>\d{8})_(?P<time>\d{6})(?:\.(?P<frac>\d+))?"
    r"(?:_(?P<event>[A-Za-z0-9]+)_(?P<match_type>[PQE])(?P<match_num>\d+))?"
    r"(?:_\d+)?(?:\.(?P<seg>\d+))?(?i:\.wpilog(?:xz)?)$"
)
_DS_WPILOG_STANDARD_REGEX = re.compile(
    r"^FIRST_DS_(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})_(?P<H>\d{2})(?P<M>\d{2})(?P<S>\d{2})"
    r"(?:\.(?P<frac>\d+))?"
    r"(?:_(?P<mode>FMS|TIMED)_(?P<event>[^/\\]+?)_(?P<match_type>[NPQET])_(?P<match_num>\d+)(?:\((?P<replay>\d+)\))?)?"
    r"(?:\.(?P<seg>\d+))?(?i:\.wpilog(?:xz)?)$"
)
_DS_WPILOG_LEGACY_REGEX = re.compile(
    r"^FIRST_DS_(?P<mode>FMS|TIMED)_(?P<event>[^/\\]+?)_(?P<match_type>[NPQET])_(?P<match_num>\d+)"
    r"(?:\((?P<replay>\d+)\))?_"
    r"(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})_(?P<H>\d{2})(?P<M>\d{2})(?P<S>\d{2})"
    r"(?:\.(?P<frac>\d+))?(?:\.(?P<seg>\d+))?(?i:\.wpilog(?:xz)?)$"
)
_AKIT_COMPACT_REGEX = re.compile(
    r"^akit_(?P<date>\d{8})_(?P<time>\d{6})"
    r"(?:_(?P<event>[A-Za-z0-9]+)_(?P<match_type>[PQE])(?P<match_num>\d+))?(?:_\d+)?"
    r"(?:\.(?P<seg>\d+))?\.wpilog(?:xz)?$",
    re.IGNORECASE,
)
_AKIT_DASH_REGEX = re.compile(
    r"^akit_(?P<y>\d{2,4})-(?P<m>\d{2})-(?P<d>\d{2})_(?P<H>\d{2})-(?P<M>\d{2})-(?P<S>\d{2})"
    r"(?:_(?P<event>[A-Za-z0-9]+)_(?P<match_type>[PQE])(?P<match_num>\d+))?(?:_\d+)?"
    r"(?:\.(?P<seg>\d+))?\.wpilog(?:xz)?$",
    re.IGNORECASE,
)
_TBD_TEMP_WPILOG_REGEX = re.compile(r"^(?:FRC|WPILIB)_TBD_.*\.wpilog(?:xz)?$", re.IGNORECASE)
_WPILOG_EXT_RE = re.compile(r"\.wpilog(?:xz)?$", re.IGNORECASE)

_MANUAL_MATCH_REGEX = re.compile(r"^\s*(?P<match_type>[PQEF])\s*(?P<match_num>\d+)\s*$", re.IGNORECASE)
_MATCH_TYPE_ORDER: dict[str | None, int] = {"P": 0, "Q": 1, "E": 2, None: 3}
_VIDEO_FPS_PRACTICE_NUMS: frozenset[int] = frozenset({24, 25, 30, 48, 50, 60, 120})


def normalize_match_type_and_number(raw_type: str, raw_num: int) -> tuple[MatchType, int] | None:
    """Normalize match type/number, mapping post-2023 Finals F1-F3 to E14-E16."""
    mtype = raw_type.upper()
    if raw_num <= 0:
        return None
    if mtype == "F":
        if 1 <= raw_num <= 3:
            return ("E", 13 + raw_num)
        return None
    if mtype in ("P", "Q", "E"):
        return (mtype, raw_num)  # type: ignore[return-value]
    return None


_normalize_match_type_and_number = normalize_match_type_and_number


@dataclass(frozen=True, slots=True)
class ParsedWpilog:
    """Structured metadata parsed from a WPILib DataLogManager .wpilog filename."""

    filename: str
    started_at_utc: datetime
    season_year: int
    is_fms: bool
    event_code: str | None
    match_type: MatchType | None
    match_number: int | None
    date_str: str
    time_str: str
    segment_number: int = 1
    replay_number: int = 0
    is_ds_log: bool = False
    is_timed: bool = False
    base_stem: str | None = None

    @property
    def match_id(self) -> str | None:
        if (
            not self.is_fms
            or self.match_type not in ("P", "Q", "E")
            or self.match_number is None
            or self.match_number <= 0
        ):
            return None
        return f"{self.match_type}{self.match_number}"

    @property
    def event_dir(self) -> str:
        if self.is_fms and self.event_code:
            return f"{self.season_year}_{self.event_code}"
        return "UNMATCHED"

    @property
    def match_dir(self) -> str:
        if self.is_fms and self.match_id:
            return self.match_id
        return f"{self.date_str}_{self.time_str}"

    def sort_key(self) -> tuple[int, str, int, int, datetime]:
        """Sort key ordering P < Q < E, numeric match number, then UTC timestamp."""
        return (
            self.season_year,
            self.event_code or "ZZZZ",
            _MATCH_TYPE_ORDER[self.match_type],
            self.match_number or 0,
            self.started_at_utc,
        )


def _disambiguate_frac_and_seg(
    frac: str | None,
    seg: str | None,
    *,
    has_middle: bool,
) -> tuple[str | None, int]:
    """Disambiguate trailing `.digits` when no event/match section separates frac and seg."""
    if not has_middle and frac is not None and seg is None:
        # Treat short non-zero-padded suffixes (e.g. `.2`, `.10`) as split-segment numbers,
        # while keeping millisecond/microsecond timestamps (`.123`, `.05`, `.123456`) as frac.
        if len(frac) <= 2 and not frac.startswith("0") and int(frac) >= 1:
            return None, int(frac)
    parsed_seg = int(seg) if seg is not None else 1
    return frac, max(1, parsed_seg)


def _compute_base_stem(filename: str, seg_raw: str | None, *, has_seg: bool) -> str:
    stem = _WPILOG_EXT_RE.sub("", filename)
    if has_seg and seg_raw is not None:
        suffix = f".{seg_raw}"
        if stem.endswith(suffix):
            return stem[: -len(suffix)]
    return stem


def _parse_frac_microseconds(frac: str | None) -> int:
    if not frac:
        return 0
    return int(frac[:6].ljust(6, "0"))


def parse_wpilog_filename(filename: str) -> ParsedWpilog | None:
    """Parse a WPILib DataLogManager or AdvantageKit `.wpilog` filename.

    Supports both FMS match logs (`FRC_`/`WPILIB_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog`),
    non-FMS logs (`FRC_`/`WPILIB_YYYYMMDD_HHMMSS.wpilog`), optional fractional seconds,
    split-segment suffixes (`.2.wpilog`), collision-suffixed duplicates (`_1`),
    and AdvantageKit logs (`akit_...`). Match number 0 is treated as non-FMS.
    """
    match = WPILOG_REGEX.match(filename) or _AKIT_COMPACT_REGEX.match(filename)
    if match is not None:
        date_str = match.group("date")
        time_str = match.group("time")
    else:
        dmatch = _AKIT_DASH_REGEX.match(filename)
        if dmatch is None:
            return None
        y_raw = dmatch.group("y")
        year_full = f"{2000 + int(y_raw):04d}" if len(y_raw) == 2 else y_raw
        date_str = f"{year_full}{dmatch.group('m')}{dmatch.group('d')}"
        time_str = f"{dmatch.group('H')}{dmatch.group('M')}{dmatch.group('S')}"
        match = dmatch

    groups = match.groupdict()
    event_code = groups.get("event")
    raw_match_type = groups.get("match_type")
    raw_match_num = groups.get("match_num")
    has_middle = event_code is not None
    raw_frac = groups.get("frac")
    raw_seg = groups.get("seg")
    frac, segment_number = _disambiguate_frac_and_seg(raw_frac, raw_seg, has_middle=has_middle)
    seg_token = raw_seg if raw_seg is not None else (raw_frac if frac is None and raw_frac is not None else None)
    base_stem = _compute_base_stem(filename, seg_token, has_seg=seg_token is not None)

    try:
        started_at = datetime.strptime(f"{date_str}{time_str}", "%Y%m%d%H%M%S").replace(
            microsecond=_parse_frac_microseconds(frac),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None

    parsed_num = int(raw_match_num) if raw_match_num is not None else None
    norm_type = raw_match_type.upper() if raw_match_type else None
    is_fms = (
        event_code is not None
        and norm_type in ("P", "Q", "E")
        and parsed_num is not None
        and parsed_num > 0
    )
    match_type: MatchType | None = norm_type if (is_fms and norm_type in ("P", "Q", "E")) else None  # type: ignore[assignment]
    match_number = parsed_num if is_fms else None

    return ParsedWpilog(
        filename=filename,
        started_at_utc=started_at,
        season_year=started_at.year,
        is_fms=is_fms,
        event_code=event_code.upper() if (is_fms and event_code) else None,
        match_type=match_type,
        match_number=match_number,
        date_str=date_str,
        time_str=time_str,
        segment_number=segment_number,
        replay_number=0,
        is_ds_log=False,
        is_timed=False,
        base_stem=base_stem,
    )


def parse_ds_wpilog_filename(filename: str) -> ParsedWpilog | None:
    """Parse a 2027 Driver Station `FIRST_DS_*.wpilog[xz]` filename (UTC).

    Supports both standard timestamp-first format:
        `FIRST_DS_YYYYMMDD_HHMMSS[.frac][_(FMS|TIMED)_<event>_<N|P|Q|E|T>_<num>[(<replay>)]][.<seg>].wpilog[xz]`
    and legacy match-first beta format:
        `FIRST_DS_(FMS|TIMED)_<event>_<N|P|Q|E|T>_<num>[(<replay>)]_YYYYMMDD_HHMMSS[.frac][.<seg>].wpilog[xz]`
    """
    match = _DS_WPILOG_STANDARD_REGEX.match(filename)
    is_standard = match is not None
    if match is None:
        match = _DS_WPILOG_LEGACY_REGEX.match(filename)
    if match is None:
        return None

    groups = match.groupdict()
    date_str = f"{groups['y']}{groups['m']}{groups['d']}"
    time_str = f"{groups['H']}{groups['M']}{groups['S']}"
    mode = groups.get("mode")
    raw_event = groups.get("event")
    raw_match_type = groups.get("match_type")
    raw_match_num = groups.get("match_num")
    raw_replay = groups.get("replay")
    raw_frac = groups.get("frac")
    raw_seg = groups.get("seg")

    has_middle = is_standard and mode is not None
    frac, segment_number = _disambiguate_frac_and_seg(raw_frac, raw_seg, has_middle=has_middle)
    seg_token = raw_seg if raw_seg is not None else (raw_frac if frac is None and raw_frac is not None else None)
    base_stem = _compute_base_stem(filename, seg_token, has_seg=seg_token is not None)

    try:
        started_at = datetime(
            int(groups["y"]),
            int(groups["m"]),
            int(groups["d"]),
            int(groups["H"]),
            int(groups["M"]),
            int(groups["S"]),
            _parse_frac_microseconds(frac),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None

    parsed_num = int(raw_match_num) if raw_match_num is not None else None
    norm_type = raw_match_type.upper() if raw_match_type else None
    is_timed = mode == "TIMED"
    is_fms = (
        mode == "FMS"
        and norm_type in ("P", "Q", "E")
        and parsed_num is not None
        and parsed_num > 0
    )
    match_type: MatchType | None = norm_type if (is_fms and norm_type in ("P", "Q", "E")) else None  # type: ignore[assignment]
    event_code = raw_event.strip().upper() if (raw_event and raw_event.strip()) else None
    replay_number = int(raw_replay) if raw_replay is not None else 0

    return ParsedWpilog(
        filename=filename,
        started_at_utc=started_at,
        season_year=started_at.year,
        is_fms=is_fms,
        event_code=event_code,
        match_type=match_type,
        match_number=parsed_num,
        date_str=date_str,
        time_str=time_str,
        segment_number=segment_number,
        replay_number=replay_number,
        is_ds_log=True,
        is_timed=is_timed,
        base_stem=base_stem,
    )


def is_boot_stub(size_bytes: int, min_bytes: int = 50_000) -> bool:
    """Return True if a log file is too small to contain meaningful match data."""
    return size_bytes < min_bytes


def parse_manual_match_label(label: str) -> tuple[MatchType, int] | None:
    """Parse a manually entered match label such as 'Q42', 'P6', 'E11', or 'F1'..'F3'."""
    match = _MANUAL_MATCH_REGEX.match(label)
    if not match:
        return None
    return _normalize_match_type_and_number(match.group("match_type"), int(match.group("match_num")))


_INLINE_EVENT_MATCH_REGEX = re.compile(
    r"^(?:(?P<year>20\d{2})[_\-])?(?P<event>[A-Za-z]{2,}[A-Za-z0-9]*)[_\-](?P<match_type>[PQEF])(?P<match_num>\d+)(?!\.\d)(?:[_\-\s.]|$)",
    re.IGNORECASE,
)
_INLINE_MATCH_ONLY_REGEX = re.compile(
    r"(?:^|[_\-\s])(?P<match_type>[PQEF])(?P<match_num>\d+)(?!\.\d)(?:[_\-\s.]|$)",
    re.IGNORECASE,
)


_INLINE_TS_EVENT_MATCH_REGEX = re.compile(
    r"^(?P<date>20\d{6})_(?P<time>\d{6})_(?P<event>[A-Za-z][A-Za-z0-9_-]{1,23})_(?P<match_type>[PQEF])(?P<match_num>\d+)(?!\.\d)(?:[_\-\s.]|$)",
    re.IGNORECASE,
)


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val:
        return None
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(val)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_optional_float(raw: object, *, min_value: float, strict_gt: bool = False) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return None
    if strict_gt and num <= min_value:
        return None
    if not strict_gt and num < min_value:
        return None
    return num


def _infer_camera_view(text: str) -> str | None:
    norm = re.sub(r"[\s_]+", "-", text.lower())
    if "field-side" in norm or "fieldside" in norm:
        return "Field-side"
    if "full-field" in norm or "fullfield" in norm:
        return "Full field"
    return None


@dataclass(frozen=True, slots=True)
class ParsedMatchHint:
    """Explicit match label read from a `.match.json` sidecar or tagged filename."""

    match_type: MatchType
    match_number: int
    event_code: str | None = None
    season_year: int | None = None
    source: Literal["sidecar", "filename"] = "filename"
    camera_view: str | None = None
    title_card_seconds: float | None = None
    duration_seconds: float | None = None
    recorded_at_utc: datetime | None = None

    @property
    def match_id(self) -> str:
        return f"{self.match_type}{self.match_number}"


def is_wpilog_filename(filename: str) -> bool:
    """Return True if filename is a WPILib DataLog (`.wpilog` or `.wpilogxz`)."""
    return filename.lower().endswith((".wpilog", ".wpilogxz"))


def is_tbd_temp_wpilog(filename: str) -> bool:
    """Return True if filename is an undated WPILib temporary log (`FRC_TBD_*.wpilog[xz]` or `WPILIB_TBD_*.wpilog[xz]`)."""
    return _TBD_TEMP_WPILOG_REGEX.match(filename) is not None


def is_hoot_log(filename: str) -> bool:
    """Return True if filename is a CTRE Phoenix `.hoot` log."""
    return filename.lower().endswith(".hoot")


def is_ds_log(filename: str) -> bool:
    """Return True if filename is an FRC Driver Station log (`.dslog`, `.dsevents`, or `FIRST_DS_*.wpilog[xz]`)."""
    lower = filename.lower()
    if lower.endswith((".dslog", ".dsevents")):
        return True
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return name.startswith("FIRST_DS_") and lower.endswith((".wpilog", ".wpilogxz"))


def wpilog_segment_number(filename: str) -> int:
    """Return the split-segment number (>= 1) for a `.wpilog`/`.wpilogxz` filename."""
    if not is_wpilog_filename(filename):
        return 1
    parsed_ds = parse_ds_wpilog_filename(filename)
    if parsed_ds is not None:
        return max(1, parsed_ds.segment_number)
    parsed_robot = parse_wpilog_filename(filename)
    if parsed_robot is not None:
        return max(1, parsed_robot.segment_number)
    match = re.search(r"\.(\d+)\.wpilog(?:xz)?$", filename, re.IGNORECASE)
    if match is None:
        return 1
    raw = match.group(1)
    if len(raw) >= 3 or raw.startswith("0"):
        return 1
    return max(1, int(raw))


def is_wpilog_overflow_segment(filename: str) -> bool:
    """Return True if filename is a split `.wpilog`/`.wpilogxz` overflow segment (.2 or higher)."""
    return wpilog_segment_number(filename) >= 2


def parse_video_match_label(
    filename: str,
    sidecar_path: Path | None = None,
    *,
    default_event: str | None = None,
) -> ParsedMatchHint | None:
    """Extract an explicit match label from a `<clip>.match.json` sidecar or tagged filename.

    Supports JSON match-metadata sidecar files alongside uploaded clips:
        {"event_code": "TXMAN", "match_type": "Q", "match_number": 42, "season_year": 2026,
         "camera_view": "Field-side", "title_card_seconds": 1.0, "duration_seconds": 145.2,
         "recorded_at_utc": "2026-03-29T14:30:01Z"}
    as well as tagged video filenames such as `TXMAN_Q42_VID_20260329_143012.mp4`,
    `20260404_150000_TXHOU_Q17_field-side_a1b2c3d4.mp4`, or `Q42_clip.mp4`.
    """
    fallback_ev = default_event.strip().upper() if default_event else None
    stem = Path(filename).stem
    inferred_view = _infer_camera_view(stem)

    if sidecar_path is not None and sidecar_path.is_file():
        try:
            raw = json.loads(sidecar_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                raw_type = str(raw.get("match_type") or "").strip().upper()
                raw_num = raw.get("match_number")
                parsed_pair = None
                if raw_type and raw_num is not None and not isinstance(raw_num, bool):
                    try:
                        if isinstance(raw_num, float) and not raw_num.is_integer():
                            raise ValueError("non-integer float")
                        if isinstance(raw_num, str) and not raw_num.strip().isdigit():
                            raise ValueError("non-integer string")
                        parsed_pair = _normalize_match_type_and_number(raw_type, int(raw_num))
                    except (TypeError, ValueError):
                        parsed_pair = None
                if parsed_pair is None and isinstance(raw.get("match_label"), str):
                    parsed_pair = parse_manual_match_label(raw["match_label"])
                if parsed_pair is not None:
                    norm_type, norm_num = parsed_pair
                    ev = str(raw.get("event_code") or "").strip().upper() or fallback_ev
                    yr = int(raw["season_year"]) if raw.get("season_year") else None
                    raw_view = raw.get("camera_view") or raw.get("view")
                    camera_view = (
                        raw_view.strip() if isinstance(raw_view, str) and raw_view.strip() else inferred_view
                    )
                    title_card_s = _parse_optional_float(
                        raw.get("title_card_seconds"), min_value=0.0, strict_gt=False
                    )
                    duration_s = _parse_optional_float(
                        raw.get("duration_seconds"), min_value=0.0, strict_gt=True
                    )
                    recorded_at = _parse_iso_utc(raw.get("recorded_at_utc"))
                    return ParsedMatchHint(
                        match_type=norm_type,
                        match_number=norm_num,
                        event_code=ev,
                        season_year=yr,
                        source="sidecar",
                        camera_view=camera_view,
                        title_card_seconds=title_card_s,
                        duration_seconds=duration_s,
                        recorded_at_utc=recorded_at,
                    )
        except Exception:
            pass

    m = _INLINE_EVENT_MATCH_REGEX.search(stem)
    if m:
        ev = m.group("event").upper()
        if ev not in ("VID", "IMG", "MOV", "CLIP", "FIELD", "MATCH", "GOPRO"):
            parsed_pair = _normalize_match_type_and_number(
                m.group("match_type"), int(m.group("match_num"))
            )
            if parsed_pair is not None:
                yr = int(m.group("year")) if m.group("year") else None
                return ParsedMatchHint(
                    match_type=parsed_pair[0],
                    match_number=parsed_pair[1],
                    event_code=ev,
                    season_year=yr,
                    source="filename",
                    camera_view=inferred_view,
                )

    m_ts = _INLINE_TS_EVENT_MATCH_REGEX.search(stem)
    if m_ts:
        ev = m_ts.group("event").upper()
        yr = int(m_ts.group("date")[:4])
        if ev not in ("VID", "IMG", "MOV", "CLIP", "FIELD", "MATCH", "GOPRO"):
            parsed_pair = _normalize_match_type_and_number(
                m_ts.group("match_type"), int(m_ts.group("match_num"))
            )
            if parsed_pair is not None:
                return ParsedMatchHint(
                    match_type=parsed_pair[0],
                    match_number=parsed_pair[1],
                    event_code=ev,
                    season_year=yr,
                    source="filename",
                    camera_view=inferred_view,
                )

    for m2 in _INLINE_MATCH_ONLY_REGEX.finditer(stem):
        parsed_pair = _normalize_match_type_and_number(
            m2.group("match_type"), int(m2.group("match_num"))
        )
        if parsed_pair is None:
            continue
        mtype, mnum = parsed_pair
        if mtype == "P" and mnum in _VIDEO_FPS_PRACTICE_NUMS:
            continue
        return ParsedMatchHint(
            match_type=mtype,
            match_number=mnum,
            event_code=fallback_ev,
            source="filename",
            camera_view=inferred_view,
        )

    return None


_HOOT_TS_DASH_RE = re.compile(
    r"(?P<y>20\d{2})-(?P<m>\d{2})-(?P<d>\d{2})[T_ ](?P<H>\d{2})[-_](?P<M>\d{2})[-_](?P<S>\d{2})"
)
_HOOT_TS_COMPACT_RE = re.compile(r"(?P<date>20\d{6})_(?P<time>\d{6})")
_LIMELIGHT_REWIND_RE = re.compile(
    r"rewind_(?P<date>(?:19|20)\d{6})_(?P<time>\d{6})", re.IGNORECASE
)
_DS_TS_RE = re.compile(
    r"(?P<y>20\d{2})_(?P<m>\d{2})_(?P<d>\d{2})\s+(?P<H>\d{2})_(?P<M>\d{2})_(?P<S>\d{2})"
)
_VIDEO_TS_RE = re.compile(
    r"(?:PXL|VID|IMG|CLIP|MOV)?_?(?P<date>20\d{6})_(?P<time>\d{6})",
    re.IGNORECASE,
)


def _parse_ymd_hms(date_str: str, time_str: str, *, local_tz: bool = False) -> datetime | None:
    try:
        naive = datetime.strptime(f"{date_str}{time_str}", "%Y%m%d%H%M%S")
        if local_tz:
            tz = datetime.now().astimezone().tzinfo or timezone.utc
            return naive.replace(tzinfo=tz).astimezone(timezone.utc)
        return naive.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def extract_capture_timestamp(
    filename: str,
    *,
    fallback_mtime_epoch: float | None = None,
) -> tuple[datetime | None, str]:
    """Extract the real-world capture timestamp (UTC) and source tag for a file."""
    lower = filename.lower()

    parsed_ds = parse_ds_wpilog_filename(filename)
    if parsed_ds is not None:
        return parsed_ds.started_at_utc, "ds_wpilog_filename"

    if is_wpilog_filename(filename):
        parsed = parse_wpilog_filename(filename)
        if parsed is not None:
            return parsed.started_at_utc, "wpilog_filename"

    if is_hoot_log(filename):
        stem = Path(filename).stem
        m_dash = _HOOT_TS_DASH_RE.search(stem)
        if m_dash:
            dt = _parse_ymd_hms(
                f"{m_dash.group('y')}{m_dash.group('m')}{m_dash.group('d')}",
                f"{m_dash.group('H')}{m_dash.group('M')}{m_dash.group('S')}",
            )
            if dt is not None:
                return dt, "hoot_filename"
        m_comp = _HOOT_TS_COMPACT_RE.search(stem)
        if m_comp:
            dt = _parse_ymd_hms(m_comp.group("date"), m_comp.group("time"))
            if dt is not None:
                return dt, "hoot_filename"
        if fallback_mtime_epoch is not None and fallback_mtime_epoch > 0:
            return datetime.fromtimestamp(fallback_mtime_epoch, tz=timezone.utc), "mtime"

    if lower.endswith((".avi", ".mp4")) and "rewind" in lower:
        m_ll = _LIMELIGHT_REWIND_RE.search(filename)
        if m_ll:
            dt = _parse_ymd_hms(m_ll.group("date"), m_ll.group("time"))
            if dt is not None:
                return dt, "limelight_filename"

    if is_ds_log(filename):
        m_ds = _DS_TS_RE.search(filename)
        if m_ds:
            dt = _parse_ymd_hms(
                f"{m_ds.group('y')}{m_ds.group('m')}{m_ds.group('d')}",
                f"{m_ds.group('H')}{m_ds.group('M')}{m_ds.group('S')}",
                local_tz=True,
            )
            if dt is not None:
                return dt, "ds_filename"

    m_vid = _VIDEO_TS_RE.search(Path(filename).stem)
    if m_vid:
        dt = _parse_ymd_hms(m_vid.group("date"), m_vid.group("time"))
        if dt is not None:
            return dt, "video_filename"

    if lower.endswith((".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi")):
        m_vid_dash = _HOOT_TS_DASH_RE.search(Path(filename).stem)
        if m_vid_dash:
            dt = _parse_ymd_hms(
                f"{m_vid_dash.group('y')}{m_vid_dash.group('m')}{m_vid_dash.group('d')}",
                f"{m_vid_dash.group('H')}{m_vid_dash.group('M')}{m_vid_dash.group('S')}",
            )
            if dt is not None:
                return dt, "video_filename"

    m_generic = _HOOT_TS_COMPACT_RE.search(Path(filename).stem)
    if m_generic:
        dt = _parse_ymd_hms(m_generic.group("date"), m_generic.group("time"))
        if dt is not None:
            return dt, "limelight_filename" if lower.endswith((".avi", ".mp4")) else "filename"

    if fallback_mtime_epoch is not None and fallback_mtime_epoch > 0:
        return datetime.fromtimestamp(fallback_mtime_epoch, tz=timezone.utc), "mtime"

    return None, "none"


def is_plausible_capture_time(
    captured_at: datetime | None,
    *,
    reference_now: datetime | None = None,
    max_future_minutes: int = 10,
    max_age_days: int = 7,
) -> bool:
    """Return True if a capture timestamp is plausible relative to reference_now."""
    if captured_at is None:
        return False
    now = reference_now or datetime.now(timezone.utc)
    if captured_at.tzinfo is None:
        captured_at = captured_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if captured_at > now + timedelta(minutes=max_future_minutes):
        return False
    if captured_at < now - timedelta(days=max_age_days):
        return False
    return True
