"""WPILib DataLogManager filename parsing and match label helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

MatchType = Literal["P", "Q", "E"]

WPILOG_REGEX = re.compile(
    r"^FRC_(?P<date>\d{8})_(?P<time>\d{6})"
    r"(?:_(?P<event>[A-Za-z0-9]+)_(?P<match_type>[PQE])(?P<match_num>\d+))?\.wpilog$"
)

_MANUAL_MATCH_REGEX = re.compile(r"^\s*(?P<match_type>[PQE])\s*(?P<match_num>\d+)\s*$", re.IGNORECASE)
_MATCH_TYPE_ORDER: dict[str | None, int] = {"P": 0, "Q": 1, "E": 2, None: 3}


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

    @property
    def match_id(self) -> str | None:
        if self.match_type is None or self.match_number is None:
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


def parse_wpilog_filename(filename: str) -> ParsedWpilog | None:
    """Parse a WPILib DataLogManager .wpilog filename.

    Supports both FMS match logs (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog`)
    and non-FMS logs (`FRC_YYYYMMDD_HHMMSS.wpilog`). Returns None if the name
    does not match WPILib DataLogManager conventions.
    """
    match = WPILOG_REGEX.match(filename)
    if not match:
        return None

    date_str = match.group("date")
    time_str = match.group("time")
    try:
        started_at = datetime.strptime(f"{date_str}{time_str}", "%Y%m%d%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None

    event_code = match.group("event")
    raw_match_type = match.group("match_type")
    raw_match_num = match.group("match_num")

    is_fms = event_code is not None and raw_match_type is not None and raw_match_num is not None
    match_type: MatchType | None = raw_match_type if raw_match_type in ("P", "Q", "E") else None  # type: ignore[assignment]
    match_number = int(raw_match_num) if raw_match_num is not None else None

    return ParsedWpilog(
        filename=filename,
        started_at_utc=started_at,
        season_year=started_at.year,
        is_fms=is_fms,
        event_code=event_code.upper() if event_code else None,
        match_type=match_type,
        match_number=match_number,
        date_str=date_str,
        time_str=time_str,
    )


def is_boot_stub(size_bytes: int, min_bytes: int = 50_000) -> bool:
    """Return True if a log file is too small to contain meaningful match data."""
    return size_bytes < min_bytes


def parse_manual_match_label(label: str) -> tuple[MatchType, int] | None:
    """Parse a manually entered match label such as 'Q42', 'P6', or 'E11'."""
    match = _MANUAL_MATCH_REGEX.match(label)
    if not match:
        return None
    mtype = match.group("match_type").upper()
    mnum = int(match.group("match_num"))
    if mnum <= 0 or mtype not in ("P", "Q", "E"):
        return None
    return (mtype, mnum)  # type: ignore[return-value]
