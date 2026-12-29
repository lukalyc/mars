"""Match browsing, editing, sync, upload retry, and desktop launcher routes for Pit Agent."""

from __future__ import annotations

import sys
import uuid
from collections.abc import Callable, Sequence
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from frc_match_core import (
    BundleEditOp,
    BundleKind,
    MatchManifest,
    normalize_event_name,
    parse_manual_match_label,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import _SPECIAL_EVENT_DIRS, UnsafePathError, safe_join

from ..launcher import (
    open_folder_in_explorer,
    open_wpilog_in_advantagescope,
    open_wpilog_in_doglog_studio,
)
from ..schemas import (
    ManualCartSyncRequest,
    OpenAdvantageScopeRequest,
    PitApproveDriveRequest,
    PitMoveFileRequest,
    PitMoveFilesBatchRequest,
    PitReassignRequest,
)

if TYPE_CHECKING:
    from ..app import PitAgentController


def _app_attr(name: str, default: Any) -> Any:
    """Resolve launcher symbols through pit_agent.app so monkeypatches on pit_agent.app.* apply."""
    app_mod = sys.modules.get("pit_agent.app")
    return getattr(app_mod, name, default) if app_mod is not None else default


def _has_log_ext(rel_path: str, allowed_exts: tuple[str, ...]) -> bool:
    """Return True only when rel_path has a real file suffix in allowed_exts (rejects dotfiles like '.wpilog')."""
    return PurePosixPath(rel_path.replace("\\", "/")).suffix.lower() in allowed_exts


def build_matches_router(
    controller: PitAgentController,
    local_pit_only: Sequence[Any],
    require_local_pit: Callable[[Request], None],
) -> APIRouter:
    ctrl = controller
    router = APIRouter()

    @router.get("/api/matches")
    async def list_matches(request: Request, include_unsorted: bool = False) -> list[dict[str, Any]]:
        if include_unsorted:
            require_local_pit(request)
        return [
            m.model_dump(mode="json")
            for m in ctrl.store.list_bundles()
            if m.files
            and m.bundle_kind != "staged"
            and (include_unsorted or m.bundle_kind != "unsorted")
        ]

    @router.get("/api/unsorted", dependencies=local_pit_only)
    async def list_unsorted() -> list[dict[str, Any]]:
        return [
            m.model_dump(mode="json")
            for m in ctrl.store.list_bundles()
            if m.files and m.bundle_kind == "unsorted"
        ]

    def _resolve_pit_target(
        src_manifest: MatchManifest,
        *,
        match_label: str | None,
        event_code: str | None,
        bundle_kind: BundleKind | None,
        custom_label: str | None = None,
    ) -> tuple[str, int, Literal["P", "Q", "E"] | None, int | None, str, BundleKind, str, str]:
        yr = src_manifest.season_year or ctrl.get_active_event().season_year
        if bundle_kind == "unsorted":
            ts = utc_now()
            ev = "_UNSORTED"
            ev_dir = "_UNSORTED"
            base_tag = f"Run_{ts.strftime('%Y%m%d_%H%M%S')}"
            m_dir = base_tag
            counter = 2
            while (
                ctrl.store.get_bundle(f"{ev_dir}_{m_dir}") is not None
                or f"{ev_dir}_{m_dir}" == src_manifest.bundle_id
            ):
                m_dir = f"{base_tag}_{counter}"
                counter += 1
            disp = (custom_label or "").strip() or f"Unsorted {ts.strftime('%m-%d %H:%M')}"
            return ev, yr, None, None, disp, "unsorted", ev_dir, m_dir

        def _resolve_non_special_event() -> str:
            raw_ev = (event_code or "").strip() or None
            explicit_ev: str | None = None
            if raw_ev is not None:
                norm_req = normalize_event_name(raw_ev, season_year=yr)
                if norm_req not in _SPECIAL_EVENT_DIRS:
                    explicit_ev = norm_req
            src_ev = (
                src_manifest.event_code
                if src_manifest.event_code not in _SPECIAL_EVENT_DIRS
                else None
            )
            active_ev_raw = ctrl.get_active_event().event_code
            active_ev = active_ev_raw if active_ev_raw not in _SPECIAL_EVENT_DIRS else None
            status_ev_raw = ctrl.status.active_event_code
            status_ev = status_ev_raw if status_ev_raw not in _SPECIAL_EVENT_DIRS else None
            resolved_ev = normalize_event_name(
                explicit_ev or src_ev or active_ev or status_ev or "TEST",
                season_year=yr,
            )
            return "TEST" if resolved_ev in _SPECIAL_EVENT_DIRS else resolved_ev

        if bundle_kind == "test":
            ts = utc_now()
            ev = _resolve_non_special_event()
            ev_dir = f"{yr}_{ev}"
            base_tag = f"Test_{ts.strftime('%Y%m%d_%H%M%S')}"
            m_dir = base_tag
            counter = 2
            while (
                ctrl.store.get_bundle(f"{ev_dir}_{m_dir}") is not None
                or f"{ev_dir}_{m_dir}" == src_manifest.bundle_id
            ):
                m_dir = f"{base_tag}_{counter}"
                counter += 1
            disp = (custom_label or "").strip() or f"Test {ts.strftime('%m-%d %H:%M')}"
            return ev, yr, None, None, disp, "test", ev_dir, m_dir
        if not match_label:
            raise HTTPException(
                status_code=400, detail="Match label must be P, Q, E, or F1-F3 (e.g. Q42, F1)"
            )
        parsed = parse_manual_match_label(match_label)
        if parsed is None:
            raise HTTPException(
                status_code=400, detail="Match label must be P, Q, E, or F1-F3 (e.g. Q42, F1)"
            )
        mtype, mnum = parsed
        ev = _resolve_non_special_event()
        m_dir = f"{mtype}{mnum}"
        return ev, yr, mtype, mnum, m_dir, "match", f"{yr}_{ev}", m_dir

    @router.post("/api/matches/{bundle_id}/reassign", dependencies=local_pit_only)
    async def reassign_match(bundle_id: str, body: PitReassignRequest) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        src_manifest = found[1]
        if body.target_bundle_id:
            target_found = ctrl.store.get_bundle(body.target_bundle_id)
            if target_found is None:
                raise HTTPException(status_code=404, detail="Target bundle not found")
            tm = target_found[1]
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = (
                tm.event_code,
                tm.season_year,
                tm.match_type,
                tm.match_number,
                tm.display_name,
                tm.bundle_kind,
                tm.event_dir,
                tm.match_dir,
            )
            target_id = tm.bundle_id
        else:
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = _resolve_pit_target(
                src_manifest,
                match_label=body.match_label,
                event_code=body.event_code,
                bundle_kind=body.bundle_kind,
                custom_label=body.custom_label,
            )
            target_id = f"{ev_dir}_{m_dir}"
        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="pit",
            op_type="reassign_bundle",
            src_bundle_id=bundle_id,
            target_bundle_id=target_id,
            target_event_code=ev,
            target_season_year=yr,
            target_match_type=mtype,
            target_match_number=mnum,
            target_display_name=display,
            target_event_dir=ev_dir,
            target_match_dir=m_dir,
            target_bundle_kind=t_kind,
            custom_label=body.custom_label,
        )
        await ctrl.apply_edit_op(op)
        refreshed = ctrl.store.get_bundle(target_id)
        if refreshed is not None:
            return refreshed[1].model_dump(mode="json")
        return {"status": "reassigned", "target_bundle_id": target_id}

    @router.post("/api/matches/{bundle_id}/move-file", dependencies=local_pit_only)
    async def move_match_file(bundle_id: str, body: PitMoveFileRequest) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        src_manifest = found[1]
        norm_rel = body.relative_path.replace("\\", "/")
        entry = next((f for f in src_manifest.files if f.relative_path == norm_rel), None)
        if entry is None:
            raise HTTPException(status_code=404, detail="File not found in bundle")
        if body.target_bundle_id:
            target_found = ctrl.store.get_bundle(body.target_bundle_id)
            if target_found is None:
                raise HTTPException(status_code=404, detail="Target bundle not found")
            tm = target_found[1]
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = (
                tm.event_code,
                tm.season_year,
                tm.match_type,
                tm.match_number,
                tm.display_name,
                tm.bundle_kind,
                tm.event_dir,
                tm.match_dir,
            )
            target_id = tm.bundle_id
        else:
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = _resolve_pit_target(
                src_manifest,
                match_label=body.match_label,
                event_code=body.event_code,
                bundle_kind=body.bundle_kind,
            )
            target_id = f"{ev_dir}_{m_dir}"

        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="pit",
            op_type="move_file",
            src_bundle_id=bundle_id,
            src_relative_path=norm_rel,
            file_sha256=entry.sha256,
            target_bundle_id=target_id,
            target_event_code=ev,
            target_season_year=yr,
            target_match_type=mtype,
            target_match_number=mnum,
            target_display_name=display,
            target_event_dir=ev_dir,
            target_match_dir=m_dir,
            target_bundle_kind=t_kind,
        )
        await ctrl.apply_edit_op(op)
        refreshed = ctrl.store.get_bundle(target_id)
        if refreshed is not None:
            return refreshed[1].model_dump(mode="json")
        return {"status": "moved", "target_bundle_id": target_id}

    @router.post("/api/matches/{bundle_id}/move-files", dependencies=local_pit_only)
    async def move_match_files_batch(
        bundle_id: str, body: PitMoveFilesBatchRequest
    ) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        src_manifest = found[1]
        if body.target_bundle_id:
            target_found = ctrl.store.get_bundle(body.target_bundle_id)
            if target_found is None:
                raise HTTPException(status_code=404, detail="Target bundle not found")
            tm = target_found[1]
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = (
                tm.event_code,
                tm.season_year,
                tm.match_type,
                tm.match_number,
                tm.display_name,
                tm.bundle_kind,
                tm.event_dir,
                tm.match_dir,
            )
            target_id = tm.bundle_id
        else:
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = _resolve_pit_target(
                src_manifest,
                match_label=body.match_label,
                event_code=body.event_code,
                bundle_kind=body.bundle_kind,
            )
            target_id = f"{ev_dir}_{m_dir}"

        for rel in body.relative_paths:
            norm_rel = rel.replace("\\", "/")
            cur_found = ctrl.store.get_bundle(bundle_id)
            if cur_found is None:
                break
            entry = next((f for f in cur_found[1].files if f.relative_path == norm_rel), None)
            if entry is None:
                continue
            op = BundleEditOp(
                op_id=uuid.uuid4().hex,
                origin="pit",
                op_type="move_file",
                src_bundle_id=bundle_id,
                src_relative_path=norm_rel,
                file_sha256=entry.sha256,
                target_bundle_id=target_id,
                target_event_code=ev,
                target_season_year=yr,
                target_match_type=mtype,
                target_match_number=mnum,
                target_display_name=display,
                target_event_dir=ev_dir,
                target_match_dir=m_dir,
                target_bundle_kind=t_kind,
            )
            await ctrl.apply_edit_op(op)

        refreshed = ctrl.store.get_bundle(target_id)
        if refreshed is not None:
            return refreshed[1].model_dump(mode="json")
        return {"status": "moved", "target_bundle_id": target_id}

    @router.post("/api/matches/{bundle_id}/approve-drive", dependencies=local_pit_only)
    async def approve_drive_upload(
        bundle_id: str, body: PitApproveDriveRequest | None = None
    ) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="pit",
            op_type="set_drive_approval",
            src_bundle_id=bundle_id,
            drive_approval=body.drive_approval if body else "approved",
        )
        await ctrl.apply_edit_op(op)
        refreshed = ctrl.store.get_bundle(bundle_id)
        if refreshed is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        return refreshed[1].model_dump(mode="json")

    @router.delete("/api/matches/{bundle_id}", dependencies=local_pit_only)
    async def delete_match_bundle(bundle_id: str) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="pit",
            op_type="delete_bundle",
            src_bundle_id=bundle_id,
        )
        await ctrl.apply_edit_op(op)
        return {"status": "deleted", "bundle_id": bundle_id}

    @router.post("/api/sync/cart", dependencies=local_pit_only)
    async def sync_cart_now(body: ManualCartSyncRequest | None = None) -> dict[str, int]:
        explicit_url = body.cart_url.strip() if body and body.cart_url and body.cart_url.strip() else None
        if not explicit_url:
            pulled = await ctrl.cart_discovery.poll_once()
            return {"pulled": pulled}
        try:
            pulled = await ctrl.sync_engine.sync_from_cart_http(explicit_url)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except httpx.HTTPError as exc:
            ctrl.sync_engine.status.cart_connected = False
            ctrl.sync_engine.status.cart_url = None
            ctrl.sync_engine.status.cart_detail = "Waiting for Cart Ethernet"
            await ctrl.sync_engine._notify()
            raise HTTPException(
                status_code=503,
                detail=f"Could not reach Cart Hub at {explicit_url}: {exc}",
            ) from exc
        return {"pulled": pulled}

    @router.post("/api/sync/shuttle", dependencies=local_pit_only)
    async def sync_shuttle_now() -> dict[str, int]:
        pulled = await ctrl.shuttle_watcher.scan_once()
        return {"pulled": pulled}

    @router.post("/api/upload/retry", dependencies=local_pit_only)
    async def retry_uploads() -> dict[str, int]:
        added = await ctrl.cloud_uploader.enqueue_all_pending()
        return {"queued": added}

    @router.post("/api/matches/{bundle_id}/open-folder", dependencies=local_pit_only)
    async def open_match_folder(bundle_id: str) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        open_folder_in_explorer(found[0])
        return {"status": "opened", "path": str(found[0])}

    @router.post("/api/matches/{bundle_id}/open-advantagescope", dependencies=local_pit_only)
    async def open_advantagescope(
        bundle_id: str,
        body: OpenAdvantageScopeRequest | None = None,
    ) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        bdir, manifest = found
        chosen_entry = None
        if body and body.relative_path:
            norm_rel = body.relative_path.replace("\\", "/")
            chosen_entry = next((f for f in manifest.files if f.relative_path == norm_rel), None)
            if chosen_entry is None:
                raise HTTPException(status_code=404, detail="Requested log file not found in bundle")
            lower_rel = norm_rel.lower()
            is_allowed_robot_or_hoot = (
                chosen_entry.category in ("robot_log", "hoot_log")
                and lower_rel.endswith((".wpilog", ".wpilogxz", ".hoot"))
            )
            is_allowed_ds_wpilog = (
                chosen_entry.category == "ds_log"
                and lower_rel.endswith((".wpilog", ".wpilogxz"))
            )
            if not (is_allowed_robot_or_hoot or is_allowed_ds_wpilog):
                if chosen_entry.category == "ds_log" and lower_rel.endswith((".dslog", ".dsevents")):
                    raise HTTPException(
                        status_code=400,
                        detail="Legacy Driver Station .dslog and .dsevents files cannot be opened in AdvantageScope; only .wpilog, .wpilogxz, and .hoot files are supported",
                    )
                raise HTTPException(
                    status_code=400,
                    detail="Only .wpilog, .wpilogxz, and .hoot files can be opened in AdvantageScope",
                )
        else:
            candidates = [
                f
                for f in manifest.files
                if f.category == "robot_log"
                and _has_log_ext(f.relative_path, (".wpilog", ".wpilogxz"))
            ]
            if not candidates:
                candidates = [
                    f
                    for f in manifest.files
                    if f.category == "hoot_log"
                    and _has_log_ext(f.relative_path, (".hoot",))
                ]
            if not candidates:
                candidates = [
                    f
                    for f in manifest.files
                    if f.category == "ds_log"
                    and _has_log_ext(f.relative_path, (".wpilog", ".wpilogxz"))
                ]
            if not candidates:
                raise HTTPException(status_code=404, detail="No .wpilog, .wpilogxz, or .hoot file in this bundle")
            chosen_entry = max(candidates, key=lambda f: (f.size_bytes, f.relative_path))
        try:
            target_log = safe_join(bdir, chosen_entry.relative_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=400, detail="Unsafe log path in bundle") from exc
        resolved_log = target_log.resolve()
        allowed_suffixes = (
            (".wpilog", ".wpilogxz")
            if chosen_entry.category == "ds_log"
            else (".wpilog", ".wpilogxz", ".hoot")
        )
        if resolved_log.suffix.lower() not in allowed_suffixes:
            raise HTTPException(
                status_code=400,
                detail="Only .wpilog, .wpilogxz, and .hoot files can be opened in AdvantageScope",
            )
        if not target_log.is_file():
            raise HTTPException(status_code=404, detail=f"Log file missing on disk: {target_log.name}")
        open_ascope = _app_attr("open_wpilog_in_advantagescope", open_wpilog_in_advantagescope)
        launched = open_ascope(target_log, ctrl.config.advantagescope_exe)
        if not launched:
            raise HTTPException(
                status_code=500,
                detail="AdvantageScope executable not found. Configure the path in Pit Settings.",
            )
        return {"status": "launched", "file": str(target_log), "filename": target_log.name}

    @router.post("/api/matches/{bundle_id}/open-doglog", dependencies=local_pit_only)
    async def open_doglog(
        bundle_id: str,
        body: OpenAdvantageScopeRequest | None = None,
    ) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        bdir, manifest = found
        chosen_entry = None
        if body and body.relative_path:
            norm_rel = body.relative_path.replace("\\", "/")
            chosen_entry = next((f for f in manifest.files if f.relative_path == norm_rel), None)
            if chosen_entry is None:
                raise HTTPException(status_code=404, detail="Requested log file not found in bundle")
            lower_rel = norm_rel.lower()
            if (
                chosen_entry.category not in ("robot_log", "ds_log")
                or not lower_rel.endswith((".wpilog", ".wpilogxz"))
            ):
                if chosen_entry.category == "ds_log" and lower_rel.endswith((".dslog", ".dsevents")):
                    raise HTTPException(
                        status_code=400,
                        detail="Legacy Driver Station .dslog and .dsevents files cannot be opened in DogLog Studio; only .wpilog and .wpilogxz files are supported",
                    )
                raise HTTPException(
                    status_code=400,
                    detail="Only .wpilog and .wpilogxz files can be opened in DogLog Studio",
                )
        else:
            candidates = [
                f
                for f in manifest.files
                if f.category == "robot_log"
                and _has_log_ext(f.relative_path, (".wpilog", ".wpilogxz"))
            ]
            if not candidates:
                candidates = [
                    f
                    for f in manifest.files
                    if f.category == "ds_log"
                    and _has_log_ext(f.relative_path, (".wpilog", ".wpilogxz"))
                ]
            if not candidates:
                raise HTTPException(status_code=404, detail="No .wpilog or .wpilogxz file in this bundle")
            chosen_entry = max(candidates, key=lambda f: (f.size_bytes, f.relative_path))
        try:
            target_log = safe_join(bdir, chosen_entry.relative_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=400, detail="Unsafe log path in bundle") from exc
        resolved_log = target_log.resolve()
        if resolved_log.suffix.lower() not in (".wpilog", ".wpilogxz"):
            raise HTTPException(
                status_code=400,
                detail="Only .wpilog and .wpilogxz files can be opened in DogLog Studio",
            )
        if not target_log.is_file():
            raise HTTPException(status_code=404, detail=f"Log file missing on disk: {target_log.name}")
        open_doglog_fn = _app_attr("open_wpilog_in_doglog_studio", open_wpilog_in_doglog_studio)
        launched = open_doglog_fn(target_log, ctrl.config.doglog_studio_exe)
        if not launched:
            raise HTTPException(
                status_code=500,
                detail="DogLog Studio executable not found. Configure the path in Pit Settings.",
            )
        return {"status": "launched", "file": str(target_log), "filename": target_log.name}

    return router
