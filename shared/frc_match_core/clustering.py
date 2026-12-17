"""Timestamp & FMS-based run clustering for staged incoming files."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .models import FileCategory
from .parser import is_plausible_capture_time, parse_wpilog_filename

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
    return None


def _fms_label(item: StagedFileItem) -> str | None:
    if item.fms_match_label:
        return item.fms_match_label
    if item.category == "robot_log":
        parsed = parse_wpilog_filename(item.original_filename)
        if parsed is not None and parsed.is_fms and parsed.match_id:
            return parsed.match_id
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
        def __init__(self, kind: GroupKind, label: str | None, ts: datetime | None) -> None:
            self.kind: GroupKind = kind
            self.label: str | None = label
            self.ts: datetime | None = ts
            self.items: list[StagedFileItem] = []

    clusters: list[_Cluster] = []

    # 1. Seed runs from robot_log files
    sorted_rios = sorted(
        robot_logs,
        key=lambda f: _file_time(f) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    for rlog in sorted_rios:
        r_label = _fms_label(rlog)
        r_ts = _file_time(rlog)
        merged = False
        for c in clusters:
            c_disabled = all(x.wpilog_was_enabled is False for x in c.items if x.category == "robot_log")
            r_disabled = rlog.wpilog_was_enabled is False
            if c_disabled != r_disabled:
                continue
            if r_label and c.label == r_label:
                c.items.append(rlog)
                if r_ts and (c.ts is None or r_ts > c.ts):
                    c.ts = r_ts
                merged = True
                break
            if (
                not r_label
                and not c.label
                and r_ts is not None
                and c.ts is not None
                and abs((r_ts - c.ts).total_seconds()) <= 240.0
            ):
                c.items.append(rlog)
                if r_ts > c.ts:
                    c.ts = r_ts
                merged = True
                break
        if not merged:
            kind: GroupKind = "fms_match" if r_label else "non_fms_run"
            cl = _Cluster(kind=kind, label=r_label, ts=r_ts)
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

    # 3. Attach DS logs (.dslog/.dsevents) and field videos with plausible clocks
    unattached_ds: list[StagedFileItem] = []
    for d in ds_logs:
        d_ts = _file_time(d)
        if d_ts is not None and is_plausible_capture_time(d_ts, reference_now=now_utc):
            target = _find_closest_cluster(d_ts, pre_s=180.0, post_s=360.0)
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
        d_stem = Path(d.original_filename).stem
        placed = False
        for c in clusters:
            if c.kind == "ds_only":
                if any(Path(x.original_filename).stem == d_stem for x in c.items):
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
        was_enabled: bool | None = None
        enabled_secs: float | None = None
        had_auto: bool | None = None
        had_teleop: bool | None = None
        for r in rlogs:
            if r.wpilog_was_enabled is not None:
                was_enabled = bool(was_enabled) or r.wpilog_was_enabled
            if r.wpilog_enabled_seconds is not None:
                enabled_secs = round((enabled_secs or 0.0) + r.wpilog_enabled_seconds, 1)
            if r.wpilog_had_auto is not None:
                had_auto = bool(had_auto) or r.wpilog_had_auto
            if r.wpilog_had_teleop is not None:
                had_teleop = bool(had_teleop) or r.wpilog_had_teleop

        suggested = c.label
        matches_active = bool(suggested and active_clean and suggested == active_clean)
        is_mismatch = bool(suggested and active_clean and suggested != active_clean)

        if c.kind == "fms_match" and suggested:
            title = f"{suggested} (FMS)"
        elif c.kind == "non_fms_run":
            title = f"Robot Run · {_fmt_local_time(c.ts)}"
        elif c.kind == "media_only":
            title = f"Field Video · {_fmt_local_time(c.ts)}"
        elif c.kind == "ds_only":
            title = f"Driver Station · {_fmt_local_time(c.ts)}"
        else:
            title = "Unstamped Limelight Clips"

        reasons = [x.sort_reason for x in c.items if x.sort_reason]
        if is_mismatch:
            reason = f"Robot log says {suggested}, Active Match is {active_clean}"
            if c.kind == "fms_match" and was_enabled is False:
                reason = f"{reason} (0s enabled)"
        elif reasons:
            reason = reasons[0]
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
            )
        )

    def _sort_key(g: StagedRunGroup) -> tuple[int, float]:
        # Unstamped clips at bottom; matches_active/mismatch first; newest timestamp first
        tier = 2 if g.group_kind == "unstamped_clips" else (0 if (g.matches_active or g.is_mismatch) else 1)
        ts_val = g.timestamp_utc.timestamp() if g.timestamp_utc else 0.0
        return (tier, -ts_val)

    groups.sort(key=_sort_key)
    return groups
