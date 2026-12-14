"""The Blue Alliance (TBA) v3 schedule models and offline schedule-matching helpers."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class TbaEventSummary(BaseModel):
    """Summary of an FRC event from TBA `/team/frc{team}/events/{year}/simple`."""

    event_key: str
    event_code: str
    name: str
    short_name: str | None = None
    year: int
    start_date: date
    end_date: date
    timezone: str | None = None


class TbaScheduledMatch(BaseModel):
    """A single match for our team from TBA `/team/frc{team}/event/{key}/matches/simple`."""

    match_key: str
    match_type: Literal["P", "Q", "E"]
    match_number: int
    match_label: str
    display_label: str
    alliance: Literal["red", "blue"] | None = None
    scheduled_time: datetime | None = None
    predicted_time: datetime | None = None
    actual_time: datetime | None = None
    played: bool = False


class EventScheduleSnapshot(BaseModel):
    """Cached event list + active event match schedule shared from Pit to Cart."""

    schema_version: int = 1
    team_number: int = 118
    season_year: int = Field(default_factory=lambda: datetime.now(timezone.utc).year)
    active_event_code: str = "TEST"
    active_event_key: str | None = None
    active_event_name: str | None = None
    active_event_source: Literal["default", "tba_auto", "fms_auto", "manual"] = "default"
    events: list[TbaEventSummary] = Field(default_factory=list)
    matches: list[TbaScheduledMatch] = Field(default_factory=list)
    fetched_at: datetime | None = None
    pushed_to_cart_at: datetime | None = None
    tba_configured: bool = False
    last_error: str | None = None


def _epoch_to_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def tba_event_to_summary(raw: dict[str, Any]) -> TbaEventSummary | None:
    """Convert a TBA v3 simple event dict into `TbaEventSummary`."""
    try:
        key = str(raw["key"]).strip()
        code = str(raw.get("event_code") or key[4:]).strip().upper()
        name = str(raw.get("name") or code).strip()
        year = int(raw.get("year") or key[:4])
        start_d = date.fromisoformat(str(raw["start_date"]))
        end_d = date.fromisoformat(str(raw["end_date"]))
        short_name = str(raw.get("short_name") or "").strip() or None
        tz = str(raw.get("timezone") or "").strip() or None
        return TbaEventSummary(
            event_key=key,
            event_code=code,
            name=name,
            short_name=short_name,
            year=year,
            start_date=start_d,
            end_date=end_d,
            timezone=tz,
        )
    except Exception:
        return None


def tba_match_to_scheduled(raw: dict[str, Any], team_number: int) -> TbaScheduledMatch | None:
    """Convert a TBA v3 simple match dict into `TbaScheduledMatch`."""
    try:
        match_key = str(raw["key"]).strip()
        comp_level = str(raw.get("comp_level") or "").lower()
        match_num_raw = int(raw.get("match_number") or 0)
        set_num_raw = int(raw.get("set_number") or 0)
    except Exception:
        return None

    match_type: Literal["P", "Q", "E"]
    match_number: int
    display_label: str

    if comp_level == "qm" and match_num_raw > 0:
        match_type = "Q"
        match_number = match_num_raw
        display_label = f"Q{match_number}"
    elif comp_level == "sf" and set_num_raw > 0:
        match_type = "E"
        match_number = set_num_raw
        display_label = f"E{match_number} (SF {set_num_raw})"
    elif comp_level == "f" and match_num_raw > 0:
        match_type = "E"
        match_number = 13 + match_num_raw
        display_label = f"E{match_number} (Final {match_num_raw})"
    elif comp_level in ("qf", "ef") and match_num_raw > 0:
        match_type = "E"
        match_number = set_num_raw or match_num_raw
        display_label = f"E{match_number}"
    else:
        return None

    match_label = f"{match_type}{match_number}"
    team_key = f"frc{team_number}"
    alliance: Literal["red", "blue"] | None = None
    alliances = raw.get("alliances")
    if isinstance(alliances, dict):
        for color in ("red", "blue"):
            side = alliances.get(color)
            if isinstance(side, dict):
                keys = side.get("team_keys") or []
                if team_key in keys:
                    alliance = color
                    break

    scheduled = _epoch_to_utc(raw.get("time"))
    predicted = _epoch_to_utc(raw.get("predicted_time"))
    actual = _epoch_to_utc(raw.get("actual_time"))
    played = actual is not None

    return TbaScheduledMatch(
        match_key=match_key,
        match_type=match_type,
        match_number=match_number,
        match_label=match_label,
        display_label=display_label,
        alliance=alliance,
        scheduled_time=scheduled,
        predicted_time=predicted,
        actual_time=actual,
        played=played,
    )


def select_active_event_from_tba(
    events: list[TbaEventSummary],
    today: date,
    *,
    lead_days: int = 1,
    trail_days: int = 0,
) -> TbaEventSummary | None:
    """Select the event active on `today` (including `lead_days` load-in)."""
    candidates = [
        ev
        for ev in events
        if (ev.start_date - timedelta(days=lead_days)) <= today <= (ev.end_date + timedelta(days=trail_days))
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda ev: (abs((ev.start_date - today).days), ev.start_date))
    return candidates[0]


def estimate_schedule_offset_seconds(
    matches: list[TbaScheduledMatch],
    anchor_starts: dict[str, datetime],
) -> float:
    """Estimate how far behind/ahead of TBA schedule the event is running (seconds)."""
    if not matches or not anchor_starts:
        return 0.0

    best_time: datetime | None = None
    best_offset = 0.0
    for m in matches:
        actual = anchor_starts.get(m.match_label)
        ref = m.predicted_time or m.scheduled_time
        if actual is None or ref is None:
            continue
        if actual.tzinfo is None:
            actual = actual.replace(tzinfo=timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        if best_time is None or actual > best_time:
            best_time = actual
            best_offset = (actual - ref).total_seconds()

    return max(-3600.0, min(14400.0, best_offset))


def suggest_tba_match_for_time(
    snapshot: EventScheduleSnapshot | None,
    captured_at: datetime,
    *,
    offset_seconds: float = 0.0,
    max_delta_minutes: int = 25,
) -> TbaScheduledMatch | None:
    """Find the closest TBA scheduled match to `captured_at` (adjusted for schedule drift)."""
    if snapshot is None or not snapshot.matches:
        return None
    target = captured_at if captured_at.tzinfo else captured_at.replace(tzinfo=timezone.utc)
    best: TbaScheduledMatch | None = None
    best_delta: float | None = None

    for m in snapshot.matches:
        ref = m.actual_time or m.predicted_time or m.scheduled_time
        if ref is None:
            continue
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        adjusted = ref if m.actual_time is not None else (ref + timedelta(seconds=offset_seconds))
        delta = abs((target - adjusted).total_seconds())
        if delta <= max_delta_minutes * 60 and (best_delta is None or delta < best_delta):
            best = m
            best_delta = delta

    return best
