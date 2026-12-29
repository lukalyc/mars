"""Timestamp & FMS-based run clustering for staged incoming files."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .models import FileCategory
from .parser import (
    is_plausible_capture_time,
    is_wpilog_overflow_segment,
    parse_ds_wpilog_filename,
    parse_wpilog_filename,
)

GroupKind = Literal["fms_match", "non_fms_run", "media_only", "ds_only", "unstamped_clips"]


class StagedFileItem(BaseModel):
    """Lightweight metadata for a file currently held in `_STAGING/INBOX`."""

    relative_path: str
    original_filename: str
    category: FileCategory
    source_device: str
    size_bytes: int
    captured_at: datetime | None = None
    ingested_at: datetime | None = None
    fms_match_label: str | None = None
    fms_event_code: str | None = None
    wpilog_was_enabled: bool | None = None
    wpilog_enabled_seconds: float | None = None
    wpilog_had_auto: bool | None = None
    wpilog_had_teleop: bool | None = None
    sort_reason: str | None = None
    fms_replay_number: int | None = None
    wpilog_segment: int | None = None
    has_disabled_fms: bool | None = None
    suggested_match_label: str | None = None


class RecentMatchFileRef(BaseModel):
    """Reference to a file recently routed into Active Match (offered for mismatch rescue)."""

    bundle_id: str
    bundle_display_name: str
    relative_path: str
    original_filename: str
    category: FileCategory
    ingested_at: datetime


class StagedRunGroup(BaseModel):
    """Cohesive run card shown on the Cart touchscreen triage modal."""

    group_id: str
    group_kind: GroupKind
    title: str
    reason: str
    suggested_match_label: str | None = None
    matches_active: bool = False
    is_mismatch: bool = False
    timestamp_utc: datetime | None = None
    was_enabled: bool | None = None
    enabled_seconds: float | None = None
    had_auto: bool | None = None
    had_teleop: bool | None = None
    total_bytes: int = 0
    files: list[StagedFileItem] = Field(default_factory=list)
    recent_active_files: list[RecentMatchFileRef] = Field(default_factory=list)
    replay_number: int | None = None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _file_time(item: StagedFileItem) -> datetime | None:
    if item.captured_at is not None:
        return _ensure_utc(item.captured_at)
    if item.category == "robot_log":
        parsed = parse_wpilog_filename(item.original_filename)
        if parsed is not None:
            return _ensure_utc(parsed.started_at_utc)
    if item.category == "ds_log":
        parsed_ds = parse_ds_wpilog_filename(item.original_filename)
        if parsed_ds is not None:
            return _ensure_utc(parsed_ds.started_at_utc)
    return None


def _is_timed_ds_log(item: StagedFileItem) -> bool:
    if item.category != "ds_log":
        return False
    parsed_ds = parse_ds_wpilog_filename(item.original_filename)
    return parsed_ds is not None and parsed_ds.is_timed


def _is_overflow_segment(item: StagedFileItem) -> bool:
    if item.wpilog_segment is not None and item.wpilog_segment >= 2:
        return True
    if item.category in ("robot_log", "ds_log"):
        return is_wpilog_overflow_segment(item.original_filename)
    return False


def _fms_label(item: StagedFileItem) -> str | None:
    if item.category == "ds_log":
        parsed_ds = parse_ds_wpilog_filename(item.original_filename)
        if parsed_ds is not None:
            if parsed_ds.is_timed:
                return None
            if parsed_ds.is_fms:
                return parsed_ds.match_id
            # Explicit non-FMS match tag (_N_/_T_/_Q_0) overrides stray item.fms_match_label.
            if parsed_ds.match_number is not None:
                return None
    if item.fms_match_label:
        cleaned = item.fms_match_label.strip().upper()
        if cleaned:
            return cleaned
    if item.category == "robot_log":
        parsed = parse_wpilog_filename(item.original_filename)
        if parsed is not None and parsed.is_fms and parsed.match_id:
            return parsed.match_id
    return None


def _fms_replay(item: StagedFileItem) -> int | None:
    if item.fms_replay_number is not None:
        return item.fms_replay_number
    if item.category == "ds_log":
        parsed_ds = parse_ds_wpilog_filename(item.original_filename)
        if parsed_ds is not None and parsed_ds.is_fms:
            return parsed_ds.replay_number
    if item.category == "robot_log":
        parsed = parse_wpilog_filename(item.original_filename)
        if parsed is not None and parsed.is_fms and parsed.replay_number > 0:
            return parsed.replay_number
    return None


def _base_stem(item: StagedFileItem) -> str | None:
    if item.category == "robot_log":
        parsed = parse_wpilog_filename(item.original_filename)
        if parsed is not None and parsed.base_stem:
            return parsed.base_stem
    if item.category == "ds_log":
        parsed_ds = parse_ds_wpilog_filename(item.original_filename)
        if parsed_ds is not None and parsed_ds.base_stem:
            return parsed_ds.base_stem
    return None


def _fmt_local_time(dt: datetime | None) -> str:
    if dt is None:
        return "Unknown time"
    local_dt = _ensure_utc(dt).astimezone()
    return local_dt.strftime("%I:%M %p").lstrip("0")


def _limelight_stem(rel_path: str) -> str:
    name = Path(rel_path).name
    for suffix in ("_manifest.jsonl", "_bootlog.txt.gz"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return Path(name).stem


def group_staged_runs(
    files: list[StagedFileItem],
    *,
    active_match_label: str | None,
    recent_active_files: list[RecentMatchFileRef] | None = None,
    now: datetime | None = None,
) -> list[StagedRunGroup]:
    """Cluster staged files into clean Run Cards by FMS label and timestamp proximity."""
    if not files:
        return []

    now_utc = _ensure_utc(now or datetime.now(timezone.utc))
    active_clean = active_match_label.strip().upper() if active_match_label else None

    robot_logs = [f for f in files if f.category == "robot_log"]
    hoot_logs = [f for f in files if f.category == "hoot_log"]
    ds_logs = [f for f in files if f.category == "ds_log"]
    field_videos = [f for f in files if f.category == "field_video"]
    ll_videos = [f for f in files if f.category == "limelight_video"]
    ll_sidecars = [
        f for f in files if f.category in ("limelight_manifest", "limelight_bootlog")
    ]
    others = [
        f
        for f in files
        if f.category
        not in (
            "robot_log",
            "hoot_log",
            "ds_log",
            "field_video",
            "limelight_video",
            "limelight_manifest",
            "limelight_bootlog",
        )
    ]

    # Internal mutable cluster representation
    class _Cluster:
        def __init__(
            self,
            kind: GroupKind,
            label: str | None,
            ts: datetime | None,
            replay: int | None = None,
            anchor_is_disabled_overflow: bool = False,
        ) -> None:
            self.kind: GroupKind = kind
            self.label: str | None = label
            self.replay: int | None = replay
            self.ts: datetime | None = ts
            self.anchor_is_disabled_overflow: bool = anchor_is_disabled_overflow
            self.items: list[StagedFileItem] = []

    def _maybe_update_ts(
        c: _Cluster,
        cand_ts: datetime | None,
        *,
        is_overflow: bool = False,
        is_disabled: bool = False,
    ) -> None:
        if cand_ts is None:
            return
        cand_is_dis_ovf = is_overflow and is_disabled
        if c.ts is None:
            c.ts = cand_ts
            c.anchor_is_disabled_overflow = cand_is_dis_ovf
            return
        c_plausible = is_plausible_capture_time(c.ts, reference_now=now_utc)
        cand_plausible = is_plausible_capture_time(cand_ts, reference_now=now_utc)
        if not c_plausible and cand_plausible:
            c.ts = cand_ts
            c.anchor_is_disabled_overflow = cand_is_dis_ovf
            return
        if c_plausible and not cand_plausible:
            return
        if c.anchor_is_disabled_overflow and not cand_is_dis_ovf:
            c.ts = cand_ts
            c.anchor_is_disabled_overflow = False
            return
        if cand_is_dis_ovf:
            return
        if cand_ts > c.ts:
            c.ts = cand_ts

    clusters: list[_Cluster] = []

    # 1a. Seed FMS match clusters from FMS-stamped (or has_disabled_fms) DS logs keyed by
    # (label, replay_number) so replays stay distinct while rotated DS segments merge.
    fms_ds_logs = [
        d
        for d in ds_logs
        if _fms_label(d) is not None or (d.has_disabled_fms is True and not _is_timed_ds_log(d))
    ]
    other_ds_logs = [
        d
        for d in ds_logs
        if _fms_label(d) is None and (d.has_disabled_fms is not True or _is_timed_ds_log(d))
    ]
    sorted_fms_ds = sorted(
        fms_ds_logs,
        key=lambda f: _file_time(f) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    # Process explicit replay numbers before bare (replay=None) rotated DS segments.
    sorted_fms_ds.sort(key=lambda f: 0 if _fms_replay(f) is not None else 1)
    for dlog in sorted_fms_ds:
        d_label = _fms_label(dlog)
        d_replay = _fms_replay(dlog)
        d_ts = _file_time(dlog)
        d_ovf = _is_overflow_segment(dlog)
        d_dis = dlog.wpilog_was_enabled is False
        d_stem = _base_stem(dlog)

        target_ds: _Cluster | None = None
        if d_stem is not None:
            for c in clusters:
                if any(x.category == "ds_log" and _base_stem(x) == d_stem for x in c.items):
                    target_ds = c
                    break
        if target_ds is None and d_label is not None:
            if d_replay is not None:
                for c in clusters:
                    if c.kind == "fms_match" and c.label == d_label and c.replay == d_replay:
                        target_ds = c
                        break
            else:
                best_ds: tuple[_Cluster, float] | None = None
                for c in clusters:
                    if c.kind != "fms_match" or c.label != d_label:
                        continue
                    dist = (
                        abs((d_ts - c.ts).total_seconds())
                        if (d_ts is not None and c.ts is not None)
                        else float("inf")
                    )
                    if best_ds is None or dist < best_ds[1]:
                        best_ds = (c, dist)
                if best_ds is not None:
                    target_ds = best_ds[0]

        if target_ds is not None:
            target_ds.items.append(dlog)
            _maybe_update_ts(target_ds, d_ts, is_overflow=d_ovf, is_disabled=d_dis)
        else:
            cl = _Cluster(
                kind="fms_match",
                label=d_label,
                ts=d_ts,
                replay=d_replay,
                anchor_is_disabled_overflow=d_ovf and d_dis,
            )
            cl.items.append(dlog)
            clusters.append(cl)

    # 1b. Seed/attach runs from robot_log files (enabled/unknown before disabled-only
    # so a newer disabled FMS robot log never steals an enabled DS FMS cluster).
    sorted_rios = sorted(
        robot_logs,
        key=lambda f: _file_time(f) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    sorted_rios.sort(key=lambda f: 1 if f.wpilog_was_enabled is False else 0)
    for rlog in sorted_rios:
        r_label = _fms_label(rlog)
        r_replay = _fms_replay(rlog)
        r_stem = _base_stem(rlog)
        r_ts = _file_time(rlog)
        r_ovf = _is_overflow_segment(rlog)
        r_disabled = rlog.wpilog_was_enabled is False

        # Group split robot log segments (e.g. .wpilog + disabled cooldown .2.wpilog)
        # sharing the same base_stem BEFORE disabled/240s split checks.
        if r_stem is not None:
            stem_target: _Cluster | None = None
            for c in clusters:
                if any(
                    x.category == "robot_log" and _base_stem(x) == r_stem for x in c.items
                ):
                    stem_target = c
                    break
            if stem_target is not None:
                stem_target.items.append(rlog)
                if r_label:
                    if stem_target.kind != "fms_match":
                        stem_target.kind = "fms_match"
                        stem_target.label = r_label
                    elif stem_target.label is None:
                        stem_target.label = r_label
                elif rlog.has_disabled_fms is True and stem_target.kind != "fms_match":
                    stem_target.kind = "fms_match"
                if stem_target.replay is None and r_replay is not None:
                    stem_target.replay = r_replay
                _maybe_update_ts(
                    stem_target, r_ts, is_overflow=r_ovf, is_disabled=r_disabled
                )
                continue

        if r_label:
            best_fms: tuple[_Cluster, int, float] | None = None
            for c in clusters:
                if c.kind != "fms_match" or c.label != r_label:
                    continue
                if r_replay is not None and c.replay is not None and c.replay != r_replay:
                    continue
                c_rlogs = [x for x in c.items if x.category == "robot_log"]
                if c_rlogs:
                    c_disabled = all(x.wpilog_was_enabled is False for x in c_rlogs)
                    if c_disabled != r_disabled:
                        continue
                elif r_disabled and any(
                    x.category == "ds_log" and x.wpilog_was_enabled is True for x in c.items
                ):
                    # Do not bind a disabled-only robot log to an enabled DS FMS cluster.
                    continue
                replay_tier = 0 if (r_replay is not None and c.replay == r_replay) else 1
                if r_ts is not None and c.ts is not None:
                    dist = abs((r_ts - c.ts).total_seconds())
                else:
                    dist = float("inf")
                if best_fms is None or (replay_tier, dist) < (best_fms[1], best_fms[2]):
                    best_fms = (c, replay_tier, dist)
            if best_fms is not None:
                target_fms = best_fms[0]
                target_fms.items.append(rlog)
                if target_fms.replay is None and r_replay is not None:
                    target_fms.replay = r_replay
                _maybe_update_ts(
                    target_fms, r_ts, is_overflow=r_ovf, is_disabled=r_disabled
                )
            else:
                cl = _Cluster(
                    kind="fms_match",
                    label=r_label,
                    ts=r_ts,
                    replay=r_replay,
                    anchor_is_disabled_overflow=r_ovf and r_disabled,
                )
                cl.items.append(rlog)
                clusters.append(cl)
            continue

        if rlog.has_disabled_fms is True:
            # Never auto-park an explicit disabled-FMS log in a non_fms_run cluster.
            cl = _Cluster(
                kind="fms_match",
                label=None,
                ts=r_ts,
                replay=r_replay,
                anchor_is_disabled_overflow=r_ovf and r_disabled,
            )
            cl.items.append(rlog)
            clusters.append(cl)
            continue

        merged = False
        for c in clusters:
            if c.label or c.kind != "non_fms_run":
                continue
            c_rlogs = [x for x in c.items if x.category == "robot_log"]
            c_disabled = bool(c_rlogs) and all(x.wpilog_was_enabled is False for x in c_rlogs)
            if c_disabled != r_disabled:
                continue
            if r_ts is not None and c.ts is not None and abs((r_ts - c.ts).total_seconds()) <= 240.0:
                c.items.append(rlog)
                _maybe_update_ts(c, r_ts, is_overflow=r_ovf, is_disabled=r_disabled)
                merged = True
                break
        if not merged:
            cl = _Cluster(
                kind="non_fms_run",
                label=None,
                ts=r_ts,
                anchor_is_disabled_overflow=r_ovf and r_disabled,
            )
            cl.items.append(rlog)
            clusters.append(cl)

    def _cluster_is_disabled_only(c: _Cluster) -> bool:
        rlogs = [x for x in c.items if x.category == "robot_log"]
        return bool(rlogs) and all(x.wpilog_was_enabled is False for x in rlogs)

    def _find_closest_cluster(
        ts: datetime,
        *,
        pre_s: float,
        post_s: float,
        allowed_kinds: tuple[GroupKind, ...] | None = None,
        prefer_enabled: bool = False,
        exclude_disabled_non_fms: bool = False,
    ) -> _Cluster | None:
        best: tuple[_Cluster, int, float] | None = None
        for c in clusters:
            if allowed_kinds and c.kind not in allowed_kinds:
                continue
            if c.ts is None:
                continue
            is_dis = _cluster_is_disabled_only(c)
            if exclude_disabled_non_fms and is_dis and c.kind == "non_fms_run":
                continue
            delta = (ts - c.ts).total_seconds()
            if -pre_s <= delta <= post_s:
                dist = abs(delta)
                tier = 1 if (prefer_enabled and is_dis) else 0
                if best is None or (tier, dist) < (best[1], best[2]):
                    best = (c, tier, dist)
        return best[0] if best else None

    # 2. Attach .hoot logs to closest robot_log run [-300s, +240s], preferring enabled clusters
    # and never dragging .hoot into a disabled non-FMS bench-boot cluster.
    orphan_hoots: list[StagedFileItem] = []
    for h in hoot_logs:
        h_ts = _file_time(h)
        if h_ts is not None:
            target = _find_closest_cluster(
                h_ts,
                pre_s=300.0,
                post_s=240.0,
                allowed_kinds=("fms_match", "non_fms_run"),
                prefer_enabled=True,
                exclude_disabled_non_fms=True,
            )
            if target is not None:
                target.items.append(h)
                continue
        orphan_hoots.append(h)

    for h in sorted(
        orphan_hoots,
        key=lambda f: _file_time(f) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    ):
        h_ts = _file_time(h)
        placed = False
        if h_ts is not None:
            for c in clusters:
                if (
                    c.kind == "non_fms_run"
                    and not _cluster_is_disabled_only(c)
                    and c.ts is not None
                    and abs((h_ts - c.ts).total_seconds()) <= 240.0
                ):
                    c.items.append(h)
                    placed = True
                    break
        if not placed:
            cl = _Cluster(kind="non_fms_run", label=None, ts=h_ts)
            cl.items.append(h)
            clusters.append(cl)

    # 3. Attach non-FMS DS logs (.dslog/.dsevents/TIMED) and field videos with plausible clocks
    unattached_ds: list[StagedFileItem] = []
    # Process non-overflow segments before overflow segments so base_stem matching finds primaries first.
    ordered_other_ds = sorted(other_ds_logs, key=lambda f: 1 if _is_overflow_segment(f) else 0)
    for d in ordered_other_ds:
        d_stem = _base_stem(d)
        if d_stem is not None:
            stem_ds_target = next(
                (
                    c
                    for c in clusters
                    if any(x.category == "ds_log" and _base_stem(x) == d_stem for x in c.items)
                ),
                None,
            )
            if stem_ds_target is not None:
                stem_ds_target.items.append(d)
                continue
        d_ts = _file_time(d)
        if d_ts is not None and is_plausible_capture_time(d_ts, reference_now=now_utc):
            # Restrict TIMED DS runs to non_fms_run so they never merge into FMS matches.
            allowed: tuple[GroupKind, ...] | None = (
                ("non_fms_run",) if _is_timed_ds_log(d) else None
            )
            target = _find_closest_cluster(d_ts, pre_s=180.0, post_s=360.0, allowed_kinds=allowed)
            if target is not None:
                target.items.append(d)
                continue
        unattached_ds.append(d)

    for d in sorted(
        unattached_ds,
        key=lambda f: _file_time(f) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    ):
        d_ts = _file_time(d)
        d_stem = _base_stem(d) or Path(d.original_filename).stem
        placed = False
        for c in clusters:
            if c.kind == "ds_only":
                if any((_base_stem(x) or Path(x.original_filename).stem) == d_stem for x in c.items):
                    c.items.append(d)
                    placed = True
                    break
                if d_ts is not None and c.ts is not None and abs((d_ts - c.ts).total_seconds()) <= 240.0:
                    c.items.append(d)
                    placed = True
                    break
        if not placed:
            cl = _Cluster(kind="ds_only", label=None, ts=d_ts)
            cl.items.append(d)
            clusters.append(cl)

    unattached_fv: list[StagedFileItem] = []
    for v in field_videos:
        v_ts = _file_time(v)
        if v_ts is not None and is_plausible_capture_time(v_ts, reference_now=now_utc):
            target = _find_closest_cluster(v_ts, pre_s=180.0, post_s=360.0)
            if target is not None:
                target.items.append(v)
                continue
        unattached_fv.append(v)

    for v in sorted(
        unattached_fv,
        key=lambda f: _file_time(f) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    ):
        v_ts = _file_time(v)
        placed = False
        if v_ts is not None:
            for c in clusters:
                if c.kind == "media_only" and c.ts is not None and abs((v_ts - c.ts).total_seconds()) <= 240.0:
                    c.items.append(v)
                    placed = True
                    break
        if not placed:
            cl = _Cluster(kind="media_only", label=None, ts=v_ts)
            cl.items.append(v)
            clusters.append(cl)

    # 4. Attach Limelight videos (+ sidecars) when clock is plausible; else put in unstamped_clips
    sidecars_by_stem: dict[tuple[str, str], list[StagedFileItem]] = {}
    for sc in ll_sidecars:
        key = (sc.source_device, _limelight_stem(sc.relative_path))
        sidecars_by_stem.setdefault(key, []).append(sc)

    unstamped_cluster: _Cluster | None = None
    local_tz = datetime.now().astimezone().tzinfo
    for ll in ll_videos:
        ll_ts = _file_time(ll)
        siblings = sidecars_by_stem.pop((ll.source_device, _limelight_stem(ll.relative_path)), [])
        target: _Cluster | None = None
        if ll_ts is not None and is_plausible_capture_time(ll_ts, reference_now=now_utc):
            target = _find_closest_cluster(ll_ts, pre_s=180.0, post_s=360.0)
            if target is None and local_tz is not None:
                ts_local = ll_ts.replace(tzinfo=None).replace(tzinfo=local_tz).astimezone(timezone.utc)
                target = _find_closest_cluster(ts_local, pre_s=180.0, post_s=360.0)
        if target is not None:
            target.items.append(ll)
            target.items.extend(siblings)
        else:
            if unstamped_cluster is None:
                unstamped_cluster = _Cluster(kind="unstamped_clips", label=None, ts=None)
            unstamped_cluster.items.append(ll)
            unstamped_cluster.items.extend(siblings)

    # Any leftover Limelight sidecars or other files go to unstamped_clips
    leftover = [sc for grp in sidecars_by_stem.values() for sc in grp] + others
    if leftover:
        if unstamped_cluster is None:
            unstamped_cluster = _Cluster(kind="unstamped_clips", label=None, ts=None)
        unstamped_cluster.items.extend(leftover)

    if unstamped_cluster is not None:
        clusters.append(unstamped_cluster)

    # 5. Materialize StagedRunGroup objects
    groups: list[StagedRunGroup] = []
    for c in clusters:
        rels = sorted(x.relative_path for x in c.items)
        gid = hashlib.sha1("|".join(rels).encode("utf-8")).hexdigest()[:12]

        rlogs = [x for x in c.items if x.category == "robot_log"]
        dlogs = [x for x in c.items if x.category == "ds_log"]
        was_enabled: bool | None = None
        robot_enabled: float | None = None
        ds_enabled: float | None = None
        had_auto: bool | None = None
        had_teleop: bool | None = None
        for r in rlogs:
            if r.wpilog_was_enabled is not None:
                was_enabled = bool(was_enabled) or r.wpilog_was_enabled
            if r.wpilog_enabled_seconds is not None:
                robot_enabled = round((robot_enabled or 0.0) + r.wpilog_enabled_seconds, 1)
            if r.wpilog_had_auto is not None:
                had_auto = bool(had_auto) or r.wpilog_had_auto
            if r.wpilog_had_teleop is not None:
                had_teleop = bool(had_teleop) or r.wpilog_had_teleop
        for d in dlogs:
            if d.wpilog_was_enabled is not None:
                was_enabled = bool(was_enabled) or d.wpilog_was_enabled
            if d.wpilog_enabled_seconds is not None:
                ds_enabled = max(ds_enabled or 0.0, round(d.wpilog_enabled_seconds, 1))
            if d.wpilog_had_auto is not None:
                had_auto = bool(had_auto) or d.wpilog_had_auto
            if d.wpilog_had_teleop is not None:
                had_teleop = bool(had_teleop) or d.wpilog_had_teleop

        if robot_enabled is not None and ds_enabled is not None:
            enabled_secs: float | None = max(robot_enabled, ds_enabled)
        elif robot_enabled is not None:
            enabled_secs = robot_enabled
        else:
            enabled_secs = ds_enabled

        suggested = c.label
        rescued_label: str | None = None
        if not suggested and c.kind == "non_fms_run":
            cand_labels = {
                x.suggested_match_label.strip().upper()
                for x in rlogs
                if x.suggested_match_label and x.suggested_match_label.strip()
            }
            if len(cand_labels) == 1:
                rescued_label = next(iter(cand_labels))
                suggested = rescued_label
        matches_active = bool(suggested and active_clean and suggested == active_clean)
        is_mismatch = bool(suggested and active_clean and suggested != active_clean)

        if c.kind == "fms_match" and suggested:
            if c.replay is not None and c.replay > 0:
                title = f"{suggested} (FMS Replay {c.replay})"
            else:
                title = f"{suggested} (FMS)"
        elif c.kind == "fms_match":
            title = f"FMS Match · {_fmt_local_time(c.ts)}"
        elif c.kind == "non_fms_run":
            if rescued_label:
                title = f"{rescued_label} (matched DS)"
            else:
                title = f"Robot Run · {_fmt_local_time(c.ts)}"
        elif c.kind == "media_only":
            title = f"Field Video · {_fmt_local_time(c.ts)}"
        elif c.kind == "ds_only":
            title = f"Driver Station · {_fmt_local_time(c.ts)}"
        else:
            title = "Unstamped Limelight Clips"

        reasons = [x.sort_reason for x in c.items if x.sort_reason]
        if is_mismatch and not rescued_label:
            has_robot_fms = any(
                x.category == "robot_log" and _fms_label(x) == suggested for x in c.items
            )
            src_label = "Robot log" if has_robot_fms else "DS FMS log"
            reason = f"{src_label} says {suggested}, Active Match is {active_clean}"
            if c.kind == "fms_match" and was_enabled is False:
                reason = f"{reason} (0s enabled)"
        elif reasons:
            reason = reasons[0]
            if c.kind == "fms_match" and was_enabled is False and "0s" not in reason.lower():
                reason = f"{reason} (0s enabled)"
        elif is_mismatch and rescued_label:
            reason = f"Matched DS {rescued_label} window, Active Match is {active_clean}"
        elif active_clean is None:
            reason = "No Active Match set"
            if c.kind == "fms_match" and was_enabled is False:
                reason = f"{reason} (0s enabled)"
        elif c.kind == "unstamped_clips":
            reason = "Camera clock unsynced — choose match"
        elif c.kind == "fms_match" and was_enabled is False:
            reason = "FMS match log (0s enabled) — review and assign"
        else:
            reason = "Review and assign to match"

        rescue_refs = list(recent_active_files or []) if is_mismatch else []
        groups.append(
            StagedRunGroup(
                group_id=gid,
                group_kind=c.kind,
                title=title,
                reason=reason,
                suggested_match_label=suggested,
                matches_active=matches_active,
                is_mismatch=is_mismatch,
                timestamp_utc=c.ts,
                was_enabled=was_enabled,
                enabled_seconds=enabled_secs,
                had_auto=had_auto,
                had_teleop=had_teleop,
                total_bytes=sum(x.size_bytes for x in c.items),
                files=c.items,
                recent_active_files=rescue_refs,
                replay_number=c.replay,
            )
        )

    def _sort_key(g: StagedRunGroup) -> tuple[int, float]:
        # Unstamped clips at bottom; matches_active/mismatch first; newest timestamp first
        tier = 2 if g.group_kind == "unstamped_clips" else (0 if (g.matches_active or g.is_mismatch) else 1)
        ts_val = g.timestamp_utc.timestamp() if g.timestamp_utc else 0.0
        return (tier, -ts_val)

    groups.sort(key=_sort_key)
    return groups
