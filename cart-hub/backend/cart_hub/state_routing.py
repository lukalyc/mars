"""Bundle routing, edit-op application, and active match session transitions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from frc_match_core import (
    BundleEditOp,
    FileCategory,
    MatchManifest,
    ParsedMatchHint,
    ParsedWpilog,
    SortDecision,
    compute_drive_approval,
    decide_file_bundle,
    extract_anchor_windows,
    is_plausible_capture_time,
    normalize_event_name,
    resolve_edit_op_target_dirs,
    validate_event_code,
)
from frc_match_core.models import BundleKind, utc_now
from frc_match_core.parser import MatchType
from frc_match_core.storage import _SPECIAL_EVENT_DIRS

from .state_models import ActiveMatchSession


class _CartRoutingMixin:
    """Automatic match routing, idempotent edit application, and session lifecycle."""

    async def _sweep_pending_into_match_locked(self, target_manifest: MatchManifest) -> None:
        """Move any matching `pending` (PROV_*) files into a newly arrived FMS match bundle."""
        windows = extract_anchor_windows([target_manifest])
        if not windows:
            return
        win = windows[0]
        lo = win.start_utc - timedelta(seconds=180)
        hi = win.end_utc + timedelta(seconds=360)
        now_utc = utc_now()

        for m in self.store.list_bundles():
            if m.bundle_kind != "pending" or not m.match_dir.startswith("PROV_"):
                continue
            for entry in list(m.files):
                ts = entry.captured_at
                in_window = False
                if ts is not None:
                    ts_utc = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
                    in_window = lo <= ts_utc <= hi
                    if (
                        not in_window
                        and not is_plausible_capture_time(win.start_utc, reference_now=now_utc)
                        and (now_utc - m.created_at)
                        <= timedelta(minutes=self.session.provisional_timeout_minutes)
                    ):
                        in_window = True
                elif (now_utc - m.created_at) <= timedelta(minutes=self.session.provisional_timeout_minutes):
                    in_window = True
                if not in_window:
                    continue

                _, updated_target, moved_pairs = self.store.move_file(
                    m.bundle_id,
                    entry.relative_path,
                    target_event_code=target_manifest.event_code,
                    target_season_year=target_manifest.season_year,
                    target_match_type=target_manifest.match_type,
                    target_match_number=target_manifest.match_number,
                    target_display_name=target_manifest.display_name,
                    target_bundle_kind="match",
                    target_event_dir=target_manifest.event_dir,
                    target_match_dir=target_manifest.match_dir,
                    sort_confidence="auto",
                    sort_reason=f"Matched {target_manifest.display_name} window",
                    include_limelight_siblings=False,
                )
                for src_rel, dst_rel in moved_pairs:
                    await self.ledger.move_file_records(
                        m.bundle_id, src_rel, updated_target.bundle_id, dst_rel
                    )
                    for arr in self.recent_arrivals:
                        if arr.bundle_id == m.bundle_id and arr.relative_path == src_rel:
                            arr.bundle_id = updated_target.bundle_id
                            arr.bundle_display_name = updated_target.display_name
                            arr.event_code = updated_target.event_code
                            arr.relative_path = dst_rel
                            arr.sort_confidence = "auto"
                            arr.sort_reason = f"Matched {updated_target.display_name} window"

    async def resolve_bundle_for_file(
        self,
        *,
        category: FileCategory,
        filename: str,
        captured_at: datetime | None,
        capture_source: str = "mtime",
        explicit_hint: ParsedMatchHint | None = None,
        parsed_wpilog: ParsedWpilog | None = None,
        activate_session: bool = True,
    ) -> tuple[Path, MatchManifest, SortDecision]:
        """Determine target bundle using FMS anchors, capture timestamp, schedule, and overrides."""
        async with self.session_lock:
            manifests = self.store.list_bundles()
            manual_override: tuple[str, int, MatchType, int] | None = None
            if (
                self.session.manual_override
                and self.session.match_type is not None
                and self.session.match_number is not None
            ):
                manual_override = (
                    self.session.event_code or self.config.default_event_code,
                    self.session.season_year,
                    self.session.match_type,
                    self.session.match_number,
                )

            decision = decide_file_bundle(
                category=category,
                filename=filename,
                captured_at=captured_at,
                capture_source=capture_source,
                manifests=manifests,
                active_event_code=self.session.event_code or self.config.default_event_code,
                season_year=self.session.season_year,
                schedule=self.schedule,
                manual_override=manual_override,
                explicit_hint=explicit_hint,
                parsed_wpilog=parsed_wpilog,
            )

            # Fallback for live ingest_time clips (e.g. Limelight without timestamp) or unsynced RIO clocks
            if (
                decision.target_kind == "pending"
                and self.session.mode == "active"
                and self.session.bundle_id is not None
                and self.session.started_at is not None
                and (utc_now() - self.session.started_at)
                <= timedelta(minutes=self.session.provisional_timeout_minutes)
            ):
                active_found = self.store.get_bundle(self.session.bundle_id)
                if active_found is not None:
                    active_m = active_found[1]
                    active_wins = extract_anchor_windows([active_m])
                    unsynced_rio = bool(
                        active_wins and not is_plausible_capture_time(active_wins[0].start_utc)
                    )
                    if capture_source == "ingest_time" or unsynced_rio:
                        decision = SortDecision(
                            target_kind="match",
                            event_code=active_m.event_code,
                            season_year=active_m.season_year,
                            match_type=active_m.match_type,
                            match_number=active_m.match_number,
                            display_name=active_m.display_name,
                            event_dir=active_m.event_dir,
                            match_dir=active_m.match_dir,
                            bundle_id=active_m.bundle_id,
                            confidence="auto",
                            reason=f"Active session ({active_m.display_name})",
                        )

            target_dir, manifest = self.store.ensure_bundle(
                event_code=decision.event_code,
                season_year=decision.season_year,
                match_type=decision.match_type,
                match_number=decision.match_number,
                display_name=decision.display_name,
                event_dir=decision.event_dir,
                match_dir=decision.match_dir,
                bundle_id=decision.bundle_id,
                bundle_kind=decision.target_kind,
            )

            if parsed_wpilog is not None and parsed_wpilog.is_fms:
                started = parsed_wpilog.started_at_utc
                if manifest.match_started_at is None or started < manifest.match_started_at:
                    manifest.match_started_at = started
                ended = started + timedelta(seconds=180)
                if manifest.match_ended_at is None or ended > manifest.match_ended_at:
                    manifest.match_ended_at = ended
                manifest.bundle_kind = "match"
                manifest.drive_approval = compute_drive_approval(manifest)
                self.store.save_manifest(target_dir, manifest)

                if not self._event_manually_set and not self.session.manual_override:
                    self.session.event_code = manifest.event_code
                    self.session.season_year = manifest.season_year

                if activate_session and not self.session.manual_override:
                    self.session = ActiveMatchSession(
                        mode="active",
                        bundle_id=manifest.bundle_id,
                        event_code=manifest.event_code,
                        season_year=manifest.season_year,
                        match_type=manifest.match_type,
                        match_number=manifest.match_number,
                        display_name=manifest.display_name,
                        started_at=utc_now(),
                        provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                        manual_override=False,
                    )
                await self._sweep_pending_into_match_locked(manifest)
            elif decision.target_kind == "pending" and decision.match_dir and decision.match_dir.startswith("PROV_"):
                if not self.session.manual_override and self.session.mode == "idle":
                    self.session = ActiveMatchSession(
                        mode="provisional",
                        bundle_id=manifest.bundle_id,
                        event_code=self.session.event_code or self.config.default_event_code,
                        season_year=manifest.season_year,
                        match_type=None,
                        match_number=None,
                        display_name="PENDING",
                        started_at=utc_now(),
                        provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                        manual_override=False,
                        source="provisional",
                        replay_number=None,
                    )

            self.shuttle_sync_event.set()
            return target_dir, manifest, decision

    async def apply_edit_op(self, op: BundleEditOp, *, record: bool = True) -> bool:
        """Apply a BundleEditOp idempotently to Cart store + ledger."""
        async with self.session_lock:
            if await self.ledger.has_edit(op.op_id):
                return False

            resolved_target: tuple[int, str, str, BundleKind] | None = None
            if op.op_type in ("move_file", "reassign_bundle"):
                if op.target_event_code and op.target_event_code not in _SPECIAL_EVENT_DIRS:
                    validate_event_code(op.target_event_code)
                if (
                    (op.target_event_code and op.target_display_name)
                    or op.target_event_dir
                    or op.target_match_dir
                ):
                    resolved_target = resolve_edit_op_target_dirs(
                        op,
                        fallback_season_year=self.session.season_year,
                        store=self.store,
                    )

            if op.op_type == "move_file" and op.src_relative_path:
                found = self.store.get_bundle(op.src_bundle_id)
                if (
                    found is not None
                    and op.target_event_code
                    and op.target_display_name
                    and resolved_target is not None
                ):
                    yr, ev_dir, m_dir, t_kind = resolved_target
                    try:
                        _, target_manifest, moved_pairs = self.store.move_file(
                            op.src_bundle_id,
                            op.src_relative_path,
                            target_event_code=op.target_event_code,
                            target_season_year=yr,
                            target_match_type=op.target_match_type,
                            target_match_number=op.target_match_number,
                            target_display_name=op.target_display_name,
                            target_bundle_kind=t_kind,
                            target_event_dir=ev_dir,
                            target_match_dir=m_dir,
                            sort_confidence="verified",
                            sort_reason="Moved by operator",
                        )
                        for src_rel, dst_rel in moved_pairs:
                            await self.ledger.move_file_records(
                                op.src_bundle_id, src_rel, target_manifest.bundle_id, dst_rel
                            )
                            for arr in self.recent_arrivals:
                                if arr.bundle_id == op.src_bundle_id and arr.relative_path == src_rel:
                                    arr.bundle_id = target_manifest.bundle_id
                                    arr.bundle_display_name = target_manifest.display_name
                                    arr.event_code = target_manifest.event_code
                                    arr.relative_path = dst_rel
                                    arr.sort_confidence = "verified"
                                    arr.sort_reason = "Moved by operator"
                    except FileNotFoundError:
                        pass

            elif op.op_type == "reassign_bundle":
                found = self.store.get_bundle(op.src_bundle_id)
                if (
                    found is not None
                    and op.target_event_code
                    and op.target_display_name
                    and resolved_target is not None
                ):
                    yr, ev_dir, m_dir, t_kind = resolved_target
                    _, target_manifest = self.store.merge_bundle(
                        op.src_bundle_id,
                        target_event_code=op.target_event_code,
                        target_season_year=yr,
                        target_match_type=op.target_match_type,
                        target_match_number=op.target_match_number,
                        target_display_name=op.target_display_name,
                        target_event_dir=ev_dir,
                        target_match_dir=m_dir,
                        target_bundle_kind=t_kind,
                        target_drive_approval=op.drive_approval,
                        custom_label=op.custom_label,
                        upgrade_confidence="verified",
                    )
                    await self.ledger.reassign_bundle_records(
                        op.src_bundle_id, target_manifest.bundle_id
                    )
                    for arr in self.recent_arrivals:
                        if arr.bundle_id == op.src_bundle_id:
                            arr.bundle_id = target_manifest.bundle_id
                            arr.bundle_display_name = target_manifest.display_name
                            arr.event_code = target_manifest.event_code
                            arr.sort_confidence = "verified"

            elif op.op_type == "delete_bundle":
                self.store.delete_bundle(op.src_bundle_id)
                await self.ledger.delete_bundle_records(op.src_bundle_id)
                self.recent_arrivals = [
                    a for a in self.recent_arrivals if a.bundle_id != op.src_bundle_id
                ]

            elif op.op_type == "delete_file" and op.src_relative_path:
                if self.store.delete_file(op.src_bundle_id, op.src_relative_path):
                    if self.store.get_bundle(op.src_bundle_id) is None:
                        await self.ledger.delete_bundle_records(op.src_bundle_id)
                    else:
                        await self.ledger.delete_file_records(
                            op.src_bundle_id, op.src_relative_path
                        )
                norm_rel = op.src_relative_path.replace("\\", "/")
                self.recent_arrivals = [
                    a
                    for a in self.recent_arrivals
                    if not (
                        a.bundle_id == op.src_bundle_id
                        and a.relative_path == norm_rel
                    )
                ]

            elif op.op_type == "set_drive_approval":
                found = self.store.get_bundle(op.src_bundle_id)
                if found is not None:
                    bdir, manifest = found
                    manifest.files = [
                        f.model_copy(
                            update={
                                "sort_confidence": "verified",
                                "suggested_match_label": None,
                                "suggested_event_code": None,
                            }
                        )
                        if f.sort_confidence == "needs_review"
                        else f
                        for f in manifest.files
                    ]
                    if op.drive_approval is not None:
                        manifest.drive_approval = op.drive_approval
                    else:
                        manifest.drive_approval = compute_drive_approval(manifest)
                    self.store.save_manifest(bdir, manifest)

            if record:
                await self.ledger.record_edit(op)
            self.shuttle_sync_event.set()
        await self.notify(force=True)
        return True

    async def get_or_create_active_bundle(self) -> tuple[Path, MatchManifest]:
        """Return the active match bundle, creating a provisional session if idle."""
        async with self.session_lock:
            if self.session.mode in ("active", "provisional") and self.session.bundle_id:
                found = self.store.get_bundle(self.session.bundle_id)
                if found is not None:
                    return found

            now = utc_now()
            prov_tag = f"PROV_{now.strftime('%Y%m%d_%H%M%S')}"
            bdir, manifest = self.store.ensure_bundle(
                event_code="UNMATCHED",
                season_year=now.year,
                match_type=None,
                match_number=None,
                display_name="PENDING",
                event_dir="UNMATCHED",
                match_dir=prov_tag,
                bundle_id=f"UNMATCHED_{prov_tag}",
                bundle_kind="pending",
            )
            self.session = ActiveMatchSession(
                mode="provisional",
                bundle_id=manifest.bundle_id,
                event_code=self.session.event_code or self.config.default_event_code,
                season_year=now.year,
                match_type=None,
                match_number=None,
                display_name="PENDING",
                started_at=now,
                provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                source="provisional",
                replay_number=None,
            )
            return bdir, manifest

    async def set_manual_match(
        self,
        *,
        event_code: str | None,
        match_type: MatchType,
        match_number: int,
        season_year: int | None = None,
    ) -> tuple[Path, MatchManifest]:
        """Set or rename the active match override without creating empty folders on disk."""
        async with self.session_lock:
            resolved_year = season_year or self.active_event.season_year or datetime.now(timezone.utc).year
            resolved_event = (
                normalize_event_name(event_code, season_year=resolved_year)
                if event_code
                else self.active_event.event_code
            )
            display = f"{match_type}{match_number}"
            event_dir = f"{resolved_year}_{resolved_event}"
            target_bundle_id = f"{event_dir}_{display}"

            bdir: Path
            manifest: MatchManifest | None = None
            if self.session.mode == "provisional" and self.session.bundle_id:
                prov = self.store.get_bundle(self.session.bundle_id)
                if prov is not None and prov[1].files:
                    old_id = self.session.bundle_id
                    bdir, manifest = self.store.merge_bundle(
                        old_id,
                        target_event_code=resolved_event,
                        target_season_year=resolved_year,
                        target_match_type=match_type,
                        target_match_number=match_number,
                        target_display_name=display,
                        target_event_dir=event_dir,
                        target_match_dir=display,
                        target_bundle_kind="match",
                        upgrade_confidence="verified",
                    )
                    await self.ledger.reassign_bundle_records(old_id, manifest.bundle_id)
                elif prov is not None:
                    self.store.delete_bundle(self.session.bundle_id)

            if manifest is None:
                found = self.store.get_bundle(target_bundle_id)
                if found is not None:
                    bdir, manifest = found
                else:
                    bdir = self.store.bundle_path(event_dir, display)
                    manifest = MatchManifest(
                        bundle_id=target_bundle_id,
                        event_code=resolved_event,
                        season_year=resolved_year,
                        match_type=match_type,
                        match_number=match_number,
                        display_name=display,
                        event_dir=event_dir,
                        match_dir=display,
                    )

            self.session = ActiveMatchSession(
                mode="active",
                bundle_id=manifest.bundle_id,
                event_code=resolved_event,
                season_year=resolved_year,
                match_type=match_type,
                match_number=match_number,
                display_name=display,
                started_at=utc_now(),
                provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                manual_override=True,
                source="manual",
                replay_number=None,
            )
            self.shuttle_sync_event.set()
        await self.notify(force=True)
        return bdir, manifest

    async def start_new_session(self) -> None:
        async with self.session_lock:
            self.session = ActiveMatchSession(
                mode="idle",
                event_code=self.active_event.event_code,
                season_year=self.active_event.season_year,
                display_name="UNSET",
                provisional_timeout_minutes=self.session.provisional_timeout_minutes,
            )
            if not self.roborio_state.connected:
                self.roborio_state.status = "idle"
                self.roborio_state.files_completed = 0
                self.roborio_state.current_file = None
                self.roborio_state.progress_pct = 0.0
                self.roborio_state.detail = "Waiting for robot tether"
            for ll in self.limelight_states.values():
                if not ll.connected:
                    ll.status = "idle"
                    ll.files_completed = 0
                    ll.current_file = None
                    ll.progress_pct = 0.0
                    ll.detail = "Waiting for robot tether"
            if not self.media_state.connected:
                self.media_state.status = "idle"
                self.media_state.files_completed = 0
                self.media_state.current_file = None
                self.media_state.progress_pct = 0.0
                self.media_state.detail = "Plug in tablet / SD / SSD"
        await self.notify(force=True)
