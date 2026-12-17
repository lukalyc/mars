"""Legacy timeline-based match and test-run sorting helper.

Kept for backwards compatibility with ``CartRuntimeState.resolve_bundle_for_file``
and regression tests; v1.2+ primary ingestion uses deterministic operator-driven
Active Match routing and ``group_staged_runs`` (``StagedTriageModal``).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel

from .models import BundleKind, FileCategory, MatchManifest, SortConfidence
from .parser import ParsedMatchHint, ParsedWpilog, is_plausible_capture_time, parse_wpilog_filename
from .tba import (
    EventScheduleSnapshot,
    estimate_schedule_offset_seconds,
    suggest_tba_match_for_time,
)

DEFAULT_MATCH_DURATION_SECONDS = 180
PRE_MATCH_TOLERANCE_SECONDS = 180
POST_MATCH_TOLERANCE_SECONDS = 360
AMBIGUITY_MARGIN_SECONDS = 120
TEST_WINDOW_PRE_SECONDS = 180
TEST_WINDOW_POST_SECONDS = 480
PENDING_MAX_AGE_MINUTES = 20


class MatchAnchorWindow(BaseModel):
    """Real-world time window for a match established by an FMS log or verified start time."""

    bundle_id: str
    event_code: str
    season_year: int
    match_type: Literal["P", "Q", "E"]
    match_number: int
    match_label: str
    start_utc: datetime
    end_utc: datetime


class SortDecision(BaseModel):
    """Routing decision for an incoming file."""

    target_kind: BundleKind
    event_code: str
    season_year: int
    match_type: Literal["P", "Q", "E"] | None = None
    match_number: int | None = None
    display_name: str
    event_dir: str | None = None
    match_dir: str | None = None
    bundle_id: str | None = None
    confidence: SortConfidence
    reason: str
    suggested_match_label: str | None = None
    suggested_event_code: str | None = None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def extract_anchor_windows(manifests: list[MatchManifest]) -> list[MatchAnchorWindow]:
    """Build match anchor windows from FMS `.wpilog` files (one per log) and verified match bounds."""
    windows: list[MatchAnchorWindow] = []
    for m in manifests:
        if m.bundle_kind != "match" or m.event_code == "UNMATCHED":
            continue
        if m.match_type is None or m.match_number is None:
            continue
        match_label = f"{m.match_type}{m.match_number}"
        added_from_log = False
        for entry in m.files:
            if entry.category != "robot_log":
                continue
            parsed = parse_wpilog_filename(entry.original_filename)
            if parsed is not None and parsed.is_fms:
                start = _ensure_utc(parsed.started_at_utc)
                end = start + timedelta(seconds=DEFAULT_MATCH_DURATION_SECONDS)
                windows.append(
                    MatchAnchorWindow(
                        bundle_id=m.bundle_id,
                        event_code=m.event_code,
                        season_year=m.season_year,
                        match_type=m.match_type,
                        match_number=m.match_number,
                        match_label=match_label,
                        start_utc=start,
                        end_utc=end,
                    )
                )
                added_from_log = True
        if not added_from_log and m.match_started_at is not None:
            start = _ensure_utc(m.match_started_at)
            end = (
                _ensure_utc(m.match_ended_at)
                if m.match_ended_at is not None
                else start + timedelta(seconds=DEFAULT_MATCH_DURATION_SECONDS)
            )
            windows.append(
                MatchAnchorWindow(
                    bundle_id=m.bundle_id,
                    event_code=m.event_code,
                    season_year=m.season_year,
                    match_type=m.match_type,
                    match_number=m.match_number,
                    match_label=match_label,
                    start_utc=start,
                    end_utc=end,
                )
            )
    return windows


def extract_test_windows(
    manifests: list[MatchManifest],
) -> list[tuple[MatchManifest, datetime, datetime]]:
    """Build time windows for existing `test` (non-FMS) bundles."""
    result: list[tuple[MatchManifest, datetime, datetime]] = []
    for m in manifests:
        if m.bundle_kind != "test":
            continue
        times: list[datetime] = []
        for entry in m.files:
            if entry.captured_at is not None:
                times.append(_ensure_utc(entry.captured_at))
            else:
                parsed = parse_wpilog_filename(entry.original_filename)
                if parsed is not None:
                    times.append(_ensure_utc(parsed.started_at_utc))
        if not times:
            times.append(_ensure_utc(m.created_at))
        result.append((m, min(times), max(times)))
    return result


def _distance_to_window(ts: datetime, start: datetime, end: datetime) -> float:
    if start <= ts <= end:
        return 0.0
    if ts < start:
        return (start - ts).total_seconds()
    return (ts - end).total_seconds()


def _most_recent_match_suggestion(manifests: list[MatchManifest]) -> tuple[str | None, str | None]:
    for m in manifests:
        if m.bundle_kind == "match" and m.match_type and m.match_number is not None:
            return f"{m.match_type}{m.match_number}", m.event_code
    return None, None


def _active_pending_bundle(
    manifests: list[MatchManifest],
    now_utc: datetime,
) -> MatchManifest | None:
    cutoff = now_utc - timedelta(minutes=PENDING_MAX_AGE_MINUTES)
    for m in manifests:
        if m.bundle_kind == "pending" and m.match_dir.startswith("PROV_"):
            if _ensure_utc(m.created_at) >= cutoff:
                return m
    return None


def _match_against_anchors(
    ts: datetime,
    windows: list[MatchAnchorWindow],
) -> list[tuple[MatchAnchorWindow, float]]:
    hits: list[tuple[MatchAnchorWindow, float]] = []
    for win in windows:
        lo = win.start_utc - timedelta(seconds=PRE_MATCH_TOLERANCE_SECONDS)
        hi = win.end_utc + timedelta(seconds=POST_MATCH_TOLERANCE_SECONDS)
        if lo <= ts <= hi:
            dist = _distance_to_window(ts, win.start_utc, win.end_utc)
            hits.append((win, dist))
    hits.sort(key=lambda item: item[1])
    return hits


def decide_file_bundle(
    *,
    category: FileCategory,
    filename: str,
    captured_at: datetime | None,
    capture_source: str,
    manifests: list[MatchManifest],
    active_event_code: str,
    season_year: int,
    schedule: EventScheduleSnapshot | None = None,
    manual_override: tuple[str, int, Literal["P", "Q", "E"], int] | None = None,
    explicit_hint: ParsedMatchHint | None = None,
    parsed_wpilog: ParsedWpilog | None = None,
    now: datetime | None = None,
) -> SortDecision:
    """Decide which bundle an incoming file belongs to (legacy heuristic helper)."""
    now_utc = _ensure_utc(now or datetime.now(timezone.utc))
    clean_event = (active_event_code or "TEST").strip().upper()

    # 1. FMS-stamped WPILib log is always verified ground truth.
    if parsed_wpilog is not None and parsed_wpilog.is_fms and parsed_wpilog.event_code:
        mtype = parsed_wpilog.match_type
        mnum = parsed_wpilog.match_number
        if mtype and mnum is not None:
            return SortDecision(
                target_kind="match",
                event_code=parsed_wpilog.event_code,
                season_year=parsed_wpilog.season_year,
                match_type=mtype,
                match_number=mnum,
                display_name=f"{mtype}{mnum}",
                confidence="verified",
                reason="FMS robot log",
            )

    # 2. Explicit `.match.json` sidecar or match-tagged filename.
    if explicit_hint is not None:
        ev = (explicit_hint.event_code or clean_event).upper()
        yr = explicit_hint.season_year or season_year
        return SortDecision(
            target_kind="match",
            event_code=ev,
            season_year=yr,
            match_type=explicit_hint.match_type,
            match_number=explicit_hint.match_number,
            display_name=explicit_hint.match_id,
            confidence="verified",
            reason=f"Tagged video ({explicit_hint.source})",
        )

    # 3. Operator manual override (e.g. match replay or broken camera clock).
    if manual_override is not None:
        ov_ev, ov_yr, ov_type, ov_num = manual_override
        return SortDecision(
            target_kind="match",
            event_code=ov_ev.upper(),
            season_year=ov_yr,
            match_type=ov_type,
            match_number=ov_num,
            display_name=f"{ov_type}{ov_num}",
            confidence="verified",
            reason="Manual match override",
        )

    anchors = extract_anchor_windows(manifests)
    anchor_starts = {a.match_label: a.start_utc for a in anchors}
    offset_sec = estimate_schedule_offset_seconds(
        schedule.matches if schedule else [],
        anchor_starts,
    )
    recent_match_label, recent_event = _most_recent_match_suggestion(manifests)

    # 4. Non-FMS `.wpilog` carries an explicit WPILib timestamp; group into Test Run before clock gate.
    if parsed_wpilog is not None and not parsed_wpilog.is_fms:
        ts_wpilog = _ensure_utc(parsed_wpilog.started_at_utc)
        best_test: tuple[MatchManifest, float] | None = None
        for tm, t_start, t_end in extract_test_windows(manifests):
            if (
                t_start - timedelta(seconds=TEST_WINDOW_PRE_SECONDS)
                <= ts_wpilog
                <= t_end + timedelta(seconds=TEST_WINDOW_POST_SECONDS)
            ):
                dist = _distance_to_window(ts_wpilog, t_start, t_end)
                if best_test is None or dist < best_test[1]:
                    best_test = (tm, dist)
        if best_test is not None:
            tm = best_test[0]
            return SortDecision(
                target_kind="test",
                event_code=tm.event_code,
                season_year=tm.season_year,
                display_name=tm.display_name,
                event_dir=tm.event_dir,
                match_dir=tm.match_dir,
                bundle_id=tm.bundle_id,
                confidence="auto",
                reason="Grouped with test run",
            )
        disp = f"{parsed_wpilog.started_at_utc.strftime('%m-%d %H:%M')}"
        return SortDecision(
            target_kind="test",
            event_code="UNMATCHED",
            season_year=parsed_wpilog.season_year,
            display_name=disp,
            event_dir="UNMATCHED",
            match_dir=parsed_wpilog.match_dir,
            bundle_id=f"UNMATCHED_{parsed_wpilog.match_dir}",
            confidence="verified",
            reason="Non-FMS robot log",
        )

    # 5. Unplausible or missing clock -> refuse to guess blindly.
    if not is_plausible_capture_time(captured_at, reference_now=now_utc):
        # Exception: non-FMS wpilog already has a valid filename timestamp unless clock is bogus.
        stamp = now_utc.strftime("%Y%m%d_%H%M%S")
        return SortDecision(
            target_kind="pending",
            event_code="UNMATCHED",
            season_year=season_year,
            display_name="NEEDS REVIEW",
            event_dir="UNMATCHED",
            match_dir=f"REVIEW_{stamp}",
            bundle_id=f"UNMATCHED_REVIEW_{stamp}",
            confidence="needs_review",
            reason="Clock mismatch — select match",
            suggested_match_label=recent_match_label,
            suggested_event_code=recent_event or clean_event,
        )

    assert captured_at is not None
    ts_utc = _ensure_utc(captured_at)

    # 5. Match against FMS anchor windows.
    hits = _match_against_anchors(ts_utc, anchors)
    if not hits and capture_source == "limelight_filename":
        local_tz = datetime.now().astimezone().tzinfo
        if local_tz is not None:
            ts_local_as_utc = ts_utc.replace(tzinfo=None).replace(tzinfo=local_tz).astimezone(timezone.utc)
            hits = _match_against_anchors(ts_local_as_utc, anchors)

    if hits:
        best_win, best_dist = hits[0]
        # Collapse duplicate windows for the same bundle (e.g. match replay) before ambiguity check.
        distinct_bundles: list[tuple[MatchAnchorWindow, float]] = []
        seen_bids: set[str] = set()
        for w, d in hits:
            if w.bundle_id not in seen_bids:
                seen_bids.add(w.bundle_id)
                distinct_bundles.append((w, d))
        if len(distinct_bundles) == 1 or (
            distinct_bundles[1][1] - best_dist >= AMBIGUITY_MARGIN_SECONDS
        ):
            return SortDecision(
                target_kind="match",
                event_code=best_win.event_code,
                season_year=best_win.season_year,
                match_type=best_win.match_type,
                match_number=best_win.match_number,
                display_name=best_win.match_label,
                bundle_id=best_win.bundle_id,
                confidence="auto",
                reason=f"Matched {best_win.match_label} window",
            )
        return SortDecision(
            target_kind="match",
            event_code=best_win.event_code,
            season_year=best_win.season_year,
            match_type=best_win.match_type,
            match_number=best_win.match_number,
            display_name=best_win.match_label,
            bundle_id=best_win.bundle_id,
            confidence="needs_review",
            reason="Ambiguous match time — verify",
            suggested_match_label=best_win.match_label,
            suggested_event_code=best_win.event_code,
        )

    # 6. Group non-FMS `.wpilog` / `.hoot` / Limelight / DS logs into a Test Run.
    test_windows = extract_test_windows(manifests)
    best_test: tuple[MatchManifest, float] | None = None
    for tm, t_start, t_end in test_windows:
        if (
            t_start - timedelta(seconds=TEST_WINDOW_PRE_SECONDS)
            <= ts_utc
            <= t_end + timedelta(seconds=TEST_WINDOW_POST_SECONDS)
        ):
            dist = _distance_to_window(ts_utc, t_start, t_end)
            if best_test is None or dist < best_test[1]:
                best_test = (tm, dist)

    if best_test is not None:
        tm = best_test[0]
        return SortDecision(
            target_kind="test",
            event_code=tm.event_code,
            season_year=tm.season_year,
            display_name=tm.display_name,
            event_dir=tm.event_dir,
            match_dir=tm.match_dir,
            bundle_id=tm.bundle_id,
            confidence="auto",
            reason="Grouped with test run",
        )

    if parsed_wpilog is not None and not parsed_wpilog.is_fms:
        disp = f"{parsed_wpilog.started_at_utc.strftime('%m-%d %H:%M')}"
        return SortDecision(
            target_kind="test",
            event_code="UNMATCHED",
            season_year=parsed_wpilog.season_year,
            display_name=disp,
            event_dir="UNMATCHED",
            match_dir=parsed_wpilog.match_dir,
            bundle_id=f"UNMATCHED_{parsed_wpilog.match_dir}",
            confidence="verified",
            reason="Non-FMS robot log",
        )

    # 7. No FMS anchor yet -> pending holding bundle (deprecated TBA suggestion kept for legacy callers/tests).
    tba_match = suggest_tba_match_for_time(schedule, ts_utc, offset_seconds=offset_sec)
    suggested_label = tba_match.match_label if tba_match else recent_match_label
    suggested_ev = clean_event if tba_match else (recent_event or clean_event)

    is_recent = (now_utc - ts_utc) <= timedelta(minutes=PENDING_MAX_AGE_MINUTES)
    if is_recent:
        existing_prov = _active_pending_bundle(manifests, now_utc)
        if existing_prov is not None:
            match_dir = existing_prov.match_dir
            bundle_id = existing_prov.bundle_id
        else:
            stamp = ts_utc.strftime("%Y%m%d_%H%M%S")
            match_dir = f"PROV_{stamp}"
            bundle_id = f"UNMATCHED_{match_dir}"
        reason = (
            f"Waiting for robot log · looks like {tba_match.match_label}"
            if tba_match
            else "Waiting for robot log"
        )
        return SortDecision(
            target_kind="pending",
            event_code="UNMATCHED",
            season_year=season_year,
            display_name="PENDING",
            event_dir="UNMATCHED",
            match_dir=match_dir,
            bundle_id=bundle_id,
            confidence="needs_review",
            reason=reason,
            suggested_match_label=suggested_label,
            suggested_event_code=suggested_ev,
        )

    stamp = ts_utc.strftime("%Y%m%d_%H%M%S")
    match_dir = f"REVIEW_{stamp}"
    reason = (
        f"No robot log · looks like {tba_match.match_label}"
        if tba_match
        else "No matching robot log"
    )
    return SortDecision(
        target_kind="pending",
        event_code="UNMATCHED",
        season_year=season_year,
        display_name="NEEDS REVIEW",
        event_dir="UNMATCHED",
        match_dir=match_dir,
        bundle_id=f"UNMATCHED_{match_dir}",
        confidence="needs_review",
        reason=reason,
        suggested_match_label=suggested_label,
        suggested_event_code=suggested_ev,
    )
