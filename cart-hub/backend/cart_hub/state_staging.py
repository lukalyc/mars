"""Staging inbox, arrival confirmation, and bundle creation helpers for CartRuntimeState."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from frc_match_core import (
    BundleEditOp,
    BundleFileEntry,
    FileCategory,
    MatchManifest,
    RecentMatchFileRef,
    SortConfidence,
    StagedFileItem,
    StagedRunGroup,
    group_staged_runs,
    normalize_event_name,
    parse_manual_match_label,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import _SPECIAL_EVENT_DIRS

from .state_models import STAGING_BUNDLE_ID, ActiveMatchSession, RecentArrival


class _CartStagingMixin:
    """Staging inbox triage, bundle creation helpers, and recent arrival tracking."""

    def ensure_staging_bundle(self) -> tuple[Path, MatchManifest]:
        """Return or create the local Cart staging inbox (`_STAGING/INBOX`)."""
        return self.store.ensure_bundle(
            event_code="_STAGING",
            season_year=self.active_event.season_year,
            match_type=None,
            match_number=None,
            display_name="STAGING",
            event_dir="_STAGING",
            match_dir="INBOX",
            bundle_id=STAGING_BUNDLE_ID,
            bundle_kind="staged",
            drive_approval="pending_review",
        )

    def ensure_unsorted_bundle(self, stamp: str | None = None) -> tuple[Path, MatchManifest]:
        """Return or create a hidden `_UNSORTED` vault bundle (syncs to Pit, never to Drive)."""
        now_utc = utc_now()
        tag = stamp or now_utc.strftime("%Y%m%d_%H%M%S")
        disp = f"Unsorted {now_utc.strftime('%m-%d %H:%M')}"
        return self.store.ensure_bundle(
            event_code="_UNSORTED",
            season_year=self.active_event.season_year,
            match_type=None,
            match_number=None,
            display_name=disp,
            event_dir="_UNSORTED",
            match_dir=tag,
            bundle_id=f"_UNSORTED_{tag}",
            bundle_kind="unsorted",
            drive_approval="local_only",
        )

    def ensure_test_run_bundle(
        self, captured_at: datetime | None = None
    ) -> tuple[Path, MatchManifest]:
        """Return or create a local-only Test Run bundle under the Active Event."""
        ts = captured_at or utc_now()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        ev = self.active_event.event_code
        if ev in _SPECIAL_EVENT_DIRS:
            ev = (
                self.config.default_event_code
                if self.config.default_event_code not in _SPECIAL_EVENT_DIRS
                else "LOCAL"
            )
        yr = self.active_event.season_year
        tag = f"Test_{ts.strftime('%Y%m%d_%H%M%S')}"
        disp = f"Test {ts.strftime('%m-%d %H:%M')}"
        return self.store.ensure_bundle(
            event_code=ev,
            season_year=yr,
            match_type=None,
            match_number=None,
            display_name=disp,
            event_dir=f"{yr}_{ev}",
            match_dir=tag,
            bundle_id=f"{yr}_{ev}_{tag}",
            bundle_kind="test",
            drive_approval="local_only",
        )

    def ensure_active_match_bundle(self) -> tuple[Path, MatchManifest]:
        """Return or create the bundle for the currently selected Active Match."""
        if (
            self.session.mode != "active"
            or self.session.match_type is None
            or self.session.match_number is None
        ):
            raise RuntimeError("No active match set")
        ev = (
            self.session.event_code
            if self.session.event_code and self.session.event_code not in _SPECIAL_EVENT_DIRS
            else self.active_event.event_code
        )
        yr = self.session.season_year or self.active_event.season_year
        disp = f"{self.session.match_type}{self.session.match_number}"
        return self.store.ensure_bundle(
            event_code=ev,
            season_year=yr,
            match_type=self.session.match_type,
            match_number=self.session.match_number,
            display_name=disp,
            event_dir=f"{yr}_{ev}",
            match_dir=disp,
            bundle_id=self.session.bundle_id or f"{yr}_{ev}_{disp}",
            bundle_kind="match",
        )

    def _collect_recent_active_files(
        self,
        window_seconds: int = 300,
        *,
        all_manifests: list[MatchManifest] | None = None,
    ) -> list[RecentMatchFileRef]:
        """Return files ingested into the current Active Match within `window_seconds`."""
        label = self.active_match_label
        if not label:
            return []
        bid = self.session.bundle_id or f"{self.active_event.season_year}_{self.active_event.event_code}_{label}"
        manifest: MatchManifest | None = None
        if all_manifests is not None:
            manifest = next((m for m in all_manifests if m.bundle_id == bid), None)
        else:
            found = self.store.get_bundle(bid)
            if found is not None:
                manifest = found[1]
        if manifest is None:
            return []
        cutoff = utc_now() - timedelta(seconds=window_seconds)
        refs: list[RecentMatchFileRef] = []
        for f in manifest.files:
            ing = f.ingested_at if f.ingested_at.tzinfo else f.ingested_at.replace(tzinfo=timezone.utc)
            if ing >= cutoff:
                refs.append(
                    RecentMatchFileRef(
                        bundle_id=manifest.bundle_id,
                        bundle_display_name=manifest.display_name,
                        relative_path=f.relative_path,
                        original_filename=f.original_filename,
                        category=f.category,
                        ingested_at=ing,
                    )
                )
        return refs

    def recover_interrupted_staging_files(self) -> int:
        """Rewrite orphaned 'Staging for routing' entries left by a crash/restart."""
        found = self.store.get_bundle(STAGING_BUNDLE_ID)
        if found is None or not found[1].files:
            return 0
        bdir, manifest = found
        updated_files: list[BundleFileEntry] = []
        recovered = 0
        for entry in manifest.files:
            if entry.sort_reason == "Staging for routing":
                updated_files.append(
                    entry.model_copy(update={"sort_reason": "Interrupted batch — review match"})
                )
                recovered += 1
            else:
                updated_files.append(entry)
        if recovered:
            manifest.files = updated_files
            manifest.updated_at = utc_now()
            self.store.save_manifest(bdir, manifest)
        return recovered

    def has_unresolved_staged_files(self) -> bool:
        """Return True when `_STAGING_INBOX` holds files awaiting operator triage.

        Ignores files momentarily parked by `RobotLogWorker` ONLY while an in-memory
        batch download is actively running (`_robot_batch_in_progress`).
        """
        found = self.store.get_bundle(STAGING_BUNDLE_ID)
        if found is None or not found[1].files:
            return False
        if getattr(self, "_robot_batch_in_progress", False):
            return any(f.sort_reason != "Staging for routing" for f in found[1].files)
        return True

    def is_file_pending_transcode(self, bundle_id: str, relative_path: str) -> bool:
        """Return True if a specific file is currently queued or actively transcoding."""
        norm_rel = relative_path.replace("\\", "/")
        return (bundle_id, norm_rel) in self.ffmpeg_pending_files

    def list_staged_runs(
        self,
        *,
        all_manifests: list[MatchManifest] | None = None,
    ) -> list[StagedRunGroup]:
        """Group files currently in `_STAGING_INBOX` into clean Run Cards."""
        manifest: MatchManifest | None = None
        if all_manifests is not None:
            manifest = next((m for m in all_manifests if m.bundle_id == STAGING_BUNDLE_ID), None)
        else:
            found = self.store.get_bundle(STAGING_BUNDLE_ID)
            if found is not None:
                manifest = found[1]
        if manifest is None or not manifest.files:
            return []
        items = [
            StagedFileItem(
                relative_path=f.relative_path,
                original_filename=f.original_filename,
                category=f.category,
                source_device=f.source_device,
                size_bytes=f.size_bytes,
                captured_at=f.captured_at,
                ingested_at=f.ingested_at,
                fms_match_label=f.fms_match_label,
                fms_event_code=f.fms_event_code,
                wpilog_was_enabled=f.wpilog_was_enabled,
                wpilog_enabled_seconds=f.wpilog_enabled_seconds,
                wpilog_had_auto=f.wpilog_had_auto,
                wpilog_had_teleop=f.wpilog_had_teleop,
                sort_reason=f.sort_reason,
                fms_replay_number=f.fms_replay_number,
                wpilog_segment=f.wpilog_segment,
                has_disabled_fms=f.has_disabled_fms,
                suggested_match_label=f.suggested_match_label,
            )
            for f in manifest.files
        ]
        return group_staged_runs(
            items,
            active_match_label=self.active_match_label,
            recent_active_files=self._collect_recent_active_files(all_manifests=all_manifests),
        )

    async def assign_staged_files(
        self,
        relative_paths: list[str],
        *,
        target_mode: Literal["active", "match", "test", "unsorted"],
        match_label: str | None = None,
        event_code: str | None = None,
        switch_active_match: bool = False,
        also_move_recent_from_bundle_id: str | None = None,
        also_move_recent_paths: list[str] | None = None,
        on_limelight_moved: Callable[[str, BundleFileEntry], Awaitable[Any]] | None = None,
    ) -> MatchManifest | None:
        """Route selected files out of `_STAGING_INBOX` into their final bundle."""
        if not relative_paths:
            return None

        async with self.session_lock:
            yr = self.active_event.season_year
            if target_mode == "unsorted":
                _, tm = self.ensure_unsorted_bundle()
                t_ev, t_type, t_num, t_disp, t_kind = (
                    tm.event_code,
                    None,
                    None,
                    tm.display_name,
                    "unsorted",
                )
                t_ev_dir, t_m_dir = tm.event_dir, tm.match_dir
                sort_reason = "Parked in Unsorted vault"
            elif target_mode == "test":
                _, tm = self.ensure_test_run_bundle()
                t_ev, t_type, t_num, t_disp, t_kind = (
                    tm.event_code,
                    None,
                    None,
                    tm.display_name,
                    "test",
                )
                t_ev_dir, t_m_dir = tm.event_dir, tm.match_dir
                sort_reason = "Saved as Test Run"
            else:
                if target_mode == "active":
                    lbl = self.active_match_label
                    if not lbl:
                        raise ValueError("No Active Match is currently set")
                    parsed_m = parse_manual_match_label(lbl)
                else:
                    if not match_label:
                        raise ValueError("match_label is required")
                    parsed_m = parse_manual_match_label(match_label)
                if parsed_m is None:
                    raise ValueError(f"Invalid match label: {match_label!r}")
                t_type, t_num = parsed_m
                raw_ev = (event_code or "").strip() or None
                explicit_ev: str | None = None
                if raw_ev is not None:
                    norm_req = normalize_event_name(raw_ev, season_year=yr)
                    if norm_req not in _SPECIAL_EVENT_DIRS:
                        explicit_ev = norm_req
                active_ev = (
                    self.active_event.event_code
                    if self.active_event.event_code not in _SPECIAL_EVENT_DIRS
                    else None
                )
                default_ev = (
                    self.config.default_event_code
                    if self.config.default_event_code not in _SPECIAL_EVENT_DIRS
                    else None
                )
                t_ev = normalize_event_name(
                    explicit_ev or active_ev or default_ev or "LOCAL",
                    season_year=yr,
                )
                if t_ev in _SPECIAL_EVENT_DIRS:
                    t_ev = "LOCAL"
                t_disp = f"{t_type}{t_num}"
                t_ev_dir = f"{yr}_{t_ev}"
                t_m_dir = t_disp
                t_kind = "match"
                sort_reason = "Assigned by operator"

            _, target_manifest, moved_pairs = self.store.move_files_batch(
                STAGING_BUNDLE_ID,
                relative_paths,
                target_event_code=t_ev,
                target_season_year=yr,
                target_match_type=t_type,
                target_match_number=t_num,
                target_display_name=t_disp,
                target_bundle_kind=t_kind,  # type: ignore[arg-type]
                target_event_dir=t_ev_dir,
                target_match_dir=t_m_dir,
                sort_confidence="verified",
                sort_reason=sort_reason,
                include_limelight_siblings=True,
            )
            for src_rel, dst_rel in moved_pairs:
                await self.ledger.move_file_records(
                    STAGING_BUNDLE_ID, src_rel, target_manifest.bundle_id, dst_rel
                )

            if target_mode == "match" and switch_active_match and t_type and t_num is not None:
                moved_dst_set = {dst for _, dst in moved_pairs}
                assigned_replays = {
                    f.fms_replay_number
                    for f in target_manifest.files
                    if f.relative_path in moved_dst_set
                    and f.fms_replay_number is not None
                    and f.fms_replay_number > 0
                }
                session_replay = next(iter(assigned_replays)) if len(assigned_replays) == 1 else None
                self.session = ActiveMatchSession(
                    mode="active",
                    bundle_id=target_manifest.bundle_id,
                    event_code=t_ev,
                    season_year=yr,
                    match_type=t_type,
                    match_number=t_num,
                    display_name=t_disp,
                    started_at=utc_now(),
                    provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                    manual_override=True,
                    source="manual",
                    replay_number=session_replay,
                )

            rescued_pairs: list[tuple[str, str]] = []
            if (
                also_move_recent_from_bundle_id
                and also_move_recent_paths
                and also_move_recent_from_bundle_id != target_manifest.bundle_id
            ):
                src_sha_by_rel: dict[str, str] = {}
                src_found = self.store.get_bundle(also_move_recent_from_bundle_id)
                if src_found is not None:
                    src_sha_by_rel = {f.relative_path: f.sha256 for f in src_found[1].files}
                _, target_manifest, rescued_pairs = self.store.move_files_batch(
                    also_move_recent_from_bundle_id,
                    also_move_recent_paths,
                    target_event_code=t_ev,
                    target_season_year=yr,
                    target_match_type=t_type,
                    target_match_number=t_num,
                    target_display_name=t_disp,
                    target_bundle_kind=t_kind,  # type: ignore[arg-type]
                    target_event_dir=t_ev_dir,
                    target_match_dir=t_m_dir,
                    sort_confidence="verified",
                    sort_reason="Moved with match switch",
                    include_limelight_siblings=True,
                )
                dst_sha_by_rel = {f.relative_path: f.sha256 for f in target_manifest.files}
                for src_rel, dst_rel in rescued_pairs:
                    await self.ledger.move_file_records(
                        also_move_recent_from_bundle_id,
                        src_rel,
                        target_manifest.bundle_id,
                        dst_rel,
                    )
                    await self.ledger.record_edit(
                        BundleEditOp(
                            op_id=uuid.uuid4().hex,
                            origin="cart",
                            op_type="move_file",
                            src_bundle_id=also_move_recent_from_bundle_id,
                            src_relative_path=src_rel,
                            file_sha256=src_sha_by_rel.get(src_rel) or dst_sha_by_rel.get(dst_rel),
                            target_bundle_id=target_manifest.bundle_id,
                            target_event_code=t_ev,
                            target_season_year=yr,
                            target_match_type=t_type,
                            target_match_number=t_num,
                            target_display_name=t_disp,
                            target_event_dir=t_ev_dir,
                            target_match_dir=t_m_dir,
                            target_bundle_kind=t_kind,  # type: ignore[arg-type]
                        )
                    )

            self.shuttle_sync_event.set()

        if on_limelight_moved is not None and t_kind in ("match", "test"):
            moved_dsts = {dst for _, dst in moved_pairs} | {dst for _, dst in rescued_pairs}
            for entry in target_manifest.files:
                if entry.relative_path not in moved_dsts:
                    continue
                is_ll_avi = (
                    entry.category == "limelight_video"
                    and entry.original_filename.lower().endswith(".avi")
                )
                is_field_vid = (
                    entry.category == "field_video"
                    and not entry.source_device.endswith(":ffmpeg")
                )
                if is_ll_avi or is_field_vid:
                    await on_limelight_moved(target_manifest.bundle_id, entry)

        await self.notify(force=True)
        return target_manifest

    async def park_all_staged_to_unsorted(self) -> int:
        """Move every remaining file in `_STAGING_INBOX` into `_UNSORTED`."""
        found = self.store.get_bundle(STAGING_BUNDLE_ID)
        if found is None or not found[1].files:
            return 0
        rels = [f.relative_path for f in found[1].files]
        await self.assign_staged_files(rels, target_mode="unsorted")
        return len(rels)

    async def record_arrival(
        self,
        *,
        manifest: MatchManifest,
        relative_path: str,
        filename: str,
        category: FileCategory,
        sort_confidence: SortConfidence,
        sort_reason: str | None = None,
        suggested_match_label: str | None = None,
        captured_at: datetime | None = None,
    ) -> None:
        item = RecentArrival(
            id=uuid.uuid4().hex[:12],
            bundle_id=manifest.bundle_id,
            bundle_display_name=manifest.display_name,
            event_code=manifest.event_code,
            relative_path=relative_path,
            filename=filename,
            category=category,
            sort_confidence=sort_confidence,
            sort_reason=sort_reason,
            suggested_match_label=suggested_match_label,
            captured_at=captured_at,
        )
        self.recent_arrivals = [
            a
            for a in self.recent_arrivals
            if not (a.bundle_id == item.bundle_id and a.relative_path == item.relative_path)
        ]
        self.recent_arrivals.insert(0, item)
        self.recent_arrivals = self.recent_arrivals[:10]
        await self.notify(force=True)

    async def dismiss_arrival(self, arrival_id: str) -> bool:
        before = len(self.recent_arrivals)
        self.recent_arrivals = [a for a in self.recent_arrivals if a.id != arrival_id]
        if len(self.recent_arrivals) != before:
            await self.notify(force=True)
            return True
        return False
