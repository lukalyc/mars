"""Bundle listing, file streaming (HTTP Range), transcode, edit, and unsorted routes."""

from __future__ import annotations

import json
import mimetypes
import time
import uuid
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from frc_match_core import (
    BundleEditOp,
    BundleKind,
    normalize_event_name,
    parse_manual_match_label,
)
from frc_match_core.http_security import (
    PAIRING_CHALLENGE_HEADER,
    PAIRING_RESPONSE_HEADER,
    build_cart_response_signed_headers,
    compute_cart_response_mac,
    is_loopback_client,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import _SPECIAL_EVENT_DIRS, UnsafePathError

from ..middleware import _app_attr, _parse_byte_range
from ..schemas import (
    ConfirmBundleRequest,
    MoveFileRequest,
    MoveFilesBatchRequest,
    ReassignBundleRequest,
    TranscodeRequest,
)
from ..state import DEBRIEF_ONLINE_TTL_SECONDS, STAGING_BUNDLE_ID
from . import CartAuthDeps

if TYPE_CHECKING:
    from ..app import CartHubController


def build_bundles_router(controller: CartHubController, deps: CartAuthDeps) -> APIRouter:
    """Register bundle query, streaming download, edit sync, transcode, and unsorted routes."""
    ctrl = controller
    router = APIRouter()

    def _resolve_target_fields(
        src_manifest: Any,
        *,
        match_label: str | None,
        event_code: str | None,
        bundle_kind: BundleKind | None,
        custom_label: str | None = None,
    ) -> tuple[str, int, Literal["P", "Q", "E"] | None, int | None, str, BundleKind, str, str]:
        yr = src_manifest.season_year or ctrl.state.active_event.season_year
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
            active_ev = (
                ctrl.state.active_event.event_code
                if ctrl.state.active_event.event_code not in _SPECIAL_EVENT_DIRS
                else None
            )
            default_ev = (
                ctrl.config.default_event_code
                if ctrl.config.default_event_code not in _SPECIAL_EVENT_DIRS
                else None
            )
            resolved_ev = normalize_event_name(
                explicit_ev or src_ev or active_ev or default_ev or "LOCAL",
                season_year=yr,
            )
            return "LOCAL" if resolved_ev in _SPECIAL_EVENT_DIRS else resolved_ev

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

    @router.get("/api/bundles")
    async def list_bundles(
        request: Request,
        role: str | None = None,
        include_unsorted: bool = False,
        include_test_runs: bool = False,
    ) -> Response:
        time_mod = _app_attr("time", time)
        client_role = role or request.headers.get("x-client-role")
        client_host = request.client.host if request.client else None
        is_kiosk = is_loopback_client(client_host, ctrl.config.control_allowed_ips)
        if client_role == "pit":
            await deps.require_paired_pit(request)
            can_see_unsorted = is_kiosk or bool(ctrl.config.pairing_token.strip())
            now_mono = time_mod.monotonic()
            was_connected = (
                (now_mono - ctrl.state.pit_last_seen_mono) < 20.0
                if ctrl.state.pit_last_seen_mono
                else False
            )
            ctrl.state.mark_pit_seen(sync_completed=False)
            await ctrl.state.notify(force=not was_connected)
        elif client_role == "ds":
            host = request.client.host if request.client else "10.1.18.5"
            now_mono = time_mod.monotonic()
            was_ds = (
                (now_mono - ctrl.state.ds_last_seen_mono) < 20.0
                if ctrl.state.ds_last_seen_mono
                else False
            )
            ctrl.state.mark_ds_seen(host)
            if not was_ds:
                await ctrl.state.notify(force=True)
            can_see_unsorted = False
        elif client_role == "debrief":
            await deps.require_paired_client(request)
            debrief_device_id = (
                request.headers.get("x-debrief-device-id") or request.query_params.get("device_id") or ""
            ).strip()
            if debrief_device_id and debrief_device_id in ctrl.state.debrief_devices:
                now_mono = time_mod.monotonic()
                prev_seen = ctrl.state.debrief_last_seen_mono.get(debrief_device_id, 0.0)
                was_online = (now_mono - prev_seen) < DEBRIEF_ONLINE_TTL_SECONDS if prev_seen else False
                ctrl.state.touch_debrief_seen(debrief_device_id)
                if not was_online:
                    await ctrl.state.notify(force=True)
            can_see_unsorted = False
        elif include_unsorted:
            await deps.require_kiosk_or_paired_pit(request)
            can_see_unsorted = True
        else:
            can_see_unsorted = False
        all_bundles = ctrl.store.list_bundles()
        filtered = []
        for m in all_bundles:
            if not m.files or m.bundle_kind == "staged":
                continue
            if m.bundle_kind == "unsorted" and not can_see_unsorted:
                continue
            if client_role == "debrief":
                allowed_kinds = ("match", "test") if include_test_runs else ("match",)
                if m.bundle_kind not in allowed_kinds:
                    continue
            filtered.append(m)
        payload = [m.model_dump(mode="json") for m in filtered]
        pending_ll = ctrl.transcode_worker.pending_limelight_bundle_ids()
        pending_field_files = ctrl.transcode_worker.pending_field_file_refs()
        headers: dict[str, str] = {}
        if pending_ll:
            headers["X-Cart-Transcode-Pending-Bundles"] = ",".join(pending_ll)
        if pending_field_files:
            active_bid = ctrl.state.session.bundle_id
            filtered_order = {m.bundle_id: idx for idx, m in enumerate(filtered)}
            ordered_refs = sorted(
                pending_field_files,
                key=lambda pair: (
                    0 if active_bid and pair[0] == active_bid else 1,
                    filtered_order.get(pair[0], len(filtered_order)),
                    pair[0],
                    pair[1],
                ),
            )
            max_header_bytes = 4096
            selected_pairs: list[list[str]] = []
            for bid, rel in ordered_refs:
                candidate = selected_pairs + [[bid, rel]]
                if len(json.dumps(candidate, separators=(",", ":")).encode("utf-8")) > max_header_bytes:
                    break
                selected_pairs.append([bid, rel])
            if selected_pairs:
                headers["X-Cart-Transcode-Pending-Files"] = json.dumps(
                    selected_pairs, separators=(",", ":")
                )
        active_ev = ctrl.state.active_event
        if active_ev and active_ev.event_code:
            headers["X-Cart-Active-Event"] = f"{active_ev.season_year}_{active_ev.event_code}"
        response = JSONResponse(content=payload, headers=headers)
        if client_role in ("pit", "debrief") and ctrl.config.pairing_token.strip():
            mac = compute_cart_response_mac(
                ctrl.config.pairing_token,
                request.headers.get(PAIRING_CHALLENGE_HEADER, ""),
                response.status_code,
                bytes(response.body),
                build_cart_response_signed_headers(
                    headers.get("X-Cart-Transcode-Pending-Bundles", ""),
                    headers.get("X-Cart-Transcode-Pending-Files", ""),
                    headers.get("X-Cart-Active-Event", ""),
                ),
            )
            if mac:
                response.headers[PAIRING_RESPONSE_HEADER] = mac
        return response

    @router.get("/api/bundles/{bundle_id}")
    async def get_bundle(bundle_id: str, request: Request) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        if found[1].bundle_kind in ("staged", "unsorted"):
            await deps.require_kiosk_or_paired_pit(request)
        return found[1].model_dump(mode="json")

    @router.post("/api/bundles/{bundle_id}/ack-pit-sync", dependencies=deps.paired_pit_only)
    async def ack_pit_sync(bundle_id: str) -> dict[str, Any]:
        updated = ctrl.store.update_sync_state(bundle_id, pit_pc="complete")
        if updated is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        ctrl.state.mark_pit_seen(sync_completed=True)
        await ctrl.state.notify(force=True)
        return updated.model_dump(mode="json")

    @router.get("/api/bundles/{bundle_id}/files/{file_path:path}")
    async def download_bundle_file(bundle_id: str, file_path: str, request: Request) -> Response:
        client_role = request.query_params.get("role") or request.headers.get("x-client-role")
        debrief_device_id = (
            request.headers.get("x-debrief-device-id") or request.query_params.get("device_id") or ""
        ).strip()
        pit_verified = False
        pairing_configured = bool(ctrl.config.pairing_token.strip())
        if client_role == "pit":
            if pairing_configured:
                await deps.require_paired_pit(request)
                pit_verified = True
            if pit_verified or not pairing_configured:
                ctrl.state.mark_pit_seen(sync_completed=False)
        elif client_role == "ds":
            host = request.client.host if request.client else "10.1.18.5"
            ctrl.state.mark_ds_seen(host)
        elif client_role == "debrief":
            if pairing_configured:
                await deps.require_paired_client(request)
            if debrief_device_id:
                ctrl.state.touch_debrief_seen(debrief_device_id)

        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        bundle_dir, manifest = found
        if manifest.bundle_kind in ("staged", "unsorted") and not pit_verified:
            await deps.require_kiosk_or_paired_pit(request)
        try:
            target = ctrl.store.file_path(bundle_dir, file_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=404, detail="File not found") from exc
        norm_rel = file_path.replace("\\", "/").strip("/")
        allowed_rels = {entry.relative_path.replace("\\", "/").strip("/") for entry in manifest.files}
        if norm_rel not in allowed_rels or not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")

        file_size = target.stat().st_size
        media_type, _ = mimetypes.guess_type(target.name)
        mime = media_type or "application/octet-stream"
        range_hdr = request.headers.get("range")
        time_mod = _app_attr("time", time)

        def _iter_file(start_pos: int, total_length: int):
            last_seen_tick = time_mod.monotonic()
            with open(target, "rb") as handle:
                handle.seek(start_pos)
                remaining = total_length
                while remaining > 0:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    now_tick = time_mod.monotonic()
                    if now_tick - last_seen_tick >= 2.5:
                        if client_role == "pit" and (pit_verified or not pairing_configured):
                            ctrl.state.mark_pit_seen(sync_completed=False)
                        elif client_role == "ds":
                            host = request.client.host if request.client else "10.1.18.5"
                            ctrl.state.mark_ds_seen(host)
                        elif client_role == "debrief" and debrief_device_id:
                            ctrl.state.touch_debrief_seen(debrief_device_id)
                        last_seen_tick = now_tick
                    yield chunk

        if range_hdr:
            try:
                start, end = _parse_byte_range(range_hdr, file_size)
            except ValueError as exc:
                raise HTTPException(status_code=416, detail=str(exc)) from exc
            length = (end - start) + 1

            return StreamingResponse(
                _iter_file(start, length),
                status_code=206,
                media_type=mime,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Content-Length": str(length),
                    "Content-Disposition": f'attachment; filename="{target.name}"',
                },
            )

        if client_role in ("pit", "ds", "debrief"):
            return StreamingResponse(
                _iter_file(0, file_size),
                status_code=200,
                media_type=mime,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(file_size),
                    "Content-Disposition": f'attachment; filename="{target.name}"',
                },
            )

        return FileResponse(
            target,
            media_type=mime,
            filename=target.name,
            headers={"Accept-Ranges": "bytes"},
        )

    @router.post("/api/bundles/{bundle_id}/transcode", dependencies=deps.kiosk_only, status_code=202)
    async def transcode_bundle_file(bundle_id: str, body: TranscodeRequest) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        entry = next((f for f in found[1].files if f.relative_path == body.relative_path), None)
        if entry is None:
            raise HTTPException(status_code=404, detail="File not found")

        # The worker owns the conversion policy; this route only maps its verdict onto HTTP.
        outcome = ctrl.transcode_worker.classify_entry(bundle_id, entry)
        if outcome == "not_convertible":
            raise HTTPException(
                status_code=400, detail="Only Limelight .avi or field video clips can be converted"
            )
        if outcome == "ffmpeg_unavailable":
            raise HTTPException(status_code=503, detail="FFmpeg is not installed on the Cart.")
        if outcome == "bundle_missing":
            # e.g. a provisional bundle merged between the archive render and this tap.
            raise HTTPException(
                status_code=409,
                detail="Could not queue the conversion. Retry from the archive.",
            )
        if outcome == "already_converted":
            return {
                "queued": False,
                "already_converted": True,
                "bundle_id": bundle_id,
                "relative_path": body.relative_path,
            }
        if outcome == "already_queued":
            return {
                "queued": False,
                "already_queued": True,
                "bundle_id": bundle_id,
                "relative_path": body.relative_path,
            }

        if not await ctrl.transcode_worker.enqueue_bundle_entry(bundle_id, entry):
            if ctrl.transcode_worker.classify_entry(bundle_id, entry) == "already_converted":
                return {
                    "queued": False,
                    "already_converted": True,
                    "bundle_id": bundle_id,
                    "relative_path": body.relative_path,
                }
            raise HTTPException(
                status_code=409,
                detail="Could not queue the conversion. Retry from the archive.",
            )
        return {"queued": True, "bundle_id": bundle_id, "relative_path": body.relative_path}

    @router.post("/api/bundles/{bundle_id}/reassign", dependencies=deps.kiosk_only)
    async def reassign_bundle(bundle_id: str, body: ReassignBundleRequest) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Source bundle not found")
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
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = _resolve_target_fields(
                src_manifest,
                match_label=body.match_label,
                event_code=body.event_code,
                bundle_kind=body.bundle_kind,
                custom_label=body.custom_label,
            )
            target_id = f"{ev_dir}_{m_dir}"
        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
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
        await ctrl.state.apply_edit_op(op)
        refreshed = ctrl.store.get_bundle(target_id)
        if refreshed is None:
            for m in ctrl.store.list_bundles():
                if m.event_dir == ev_dir and m.match_dir == m_dir:
                    return m.model_dump(mode="json")
            raise HTTPException(status_code=500, detail="Reassigned bundle missing")
        return refreshed[1].model_dump(mode="json")

    @router.post("/api/bundles/{bundle_id}/move-file", dependencies=deps.kiosk_only)
    async def move_bundle_file(bundle_id: str, body: MoveFileRequest) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Source bundle not found")
        src_manifest = found[1]
        norm_rel = body.relative_path.replace("\\", "/")
        file_entry = next((f for f in src_manifest.files if f.relative_path == norm_rel), None)
        if file_entry is None:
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
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = _resolve_target_fields(
                src_manifest,
                match_label=body.match_label,
                event_code=body.event_code,
                bundle_kind=body.bundle_kind,
            )
            target_id = f"{ev_dir}_{m_dir}"

        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            op_type="move_file",
            src_bundle_id=bundle_id,
            src_relative_path=norm_rel,
            file_sha256=file_entry.sha256,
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
        await ctrl.state.apply_edit_op(op)
        refreshed = ctrl.store.get_bundle(target_id)
        if refreshed is not None:
            return refreshed[1].model_dump(mode="json")
        return {"status": "moved", "target_bundle_id": target_id}

    @router.post("/api/bundles/{bundle_id}/move-files", dependencies=deps.kiosk_only)
    async def move_bundle_files_batch(
        bundle_id: str, body: MoveFilesBatchRequest
    ) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Source bundle not found")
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
            ev, yr, mtype, mnum, display, t_kind, ev_dir, m_dir = _resolve_target_fields(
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
            file_entry = next((f for f in cur_found[1].files if f.relative_path == norm_rel), None)
            if file_entry is None:
                continue
            op = BundleEditOp(
                op_id=uuid.uuid4().hex,
                origin="cart",
                op_type="move_file",
                src_bundle_id=bundle_id,
                src_relative_path=norm_rel,
                file_sha256=file_entry.sha256,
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
            await ctrl.state.apply_edit_op(op)

        refreshed = ctrl.store.get_bundle(target_id)
        if refreshed is not None:
            return refreshed[1].model_dump(mode="json")
        return {"status": "moved", "target_bundle_id": target_id}

    @router.get("/api/unsorted", dependencies=deps.kiosk_only)
    async def list_unsorted() -> list[dict[str, Any]]:
        return [
            m.model_dump(mode="json")
            for m in ctrl.store.list_bundles()
            if m.files and m.bundle_kind == "unsorted"
        ]

    @router.post("/api/bundles/{bundle_id}/confirm", dependencies=deps.kiosk_only)
    async def confirm_bundle(
        bundle_id: str, body: ConfirmBundleRequest | None = None
    ) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            op_type="set_drive_approval",
            src_bundle_id=bundle_id,
            drive_approval=body.drive_approval if body else None,
        )
        await ctrl.state.apply_edit_op(op)
        refreshed = ctrl.store.get_bundle(bundle_id)
        if refreshed is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        return refreshed[1].model_dump(mode="json")

    @router.delete("/api/bundles/{bundle_id}", dependencies=deps.kiosk_only)
    async def delete_bundle_endpoint(bundle_id: str) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        op = BundleEditOp(
            op_id=uuid.uuid4().hex,
            origin="cart",
            op_type="delete_bundle",
            src_bundle_id=bundle_id,
        )
        await ctrl.state.apply_edit_op(op)
        return {"status": "deleted", "bundle_id": bundle_id}

    @router.get("/api/edits")
    async def get_edits(
        request: Request,
        role: str | None = None,
        since: str | None = None,
        limit: int | None = None,
    ) -> Response:
        client_role = role or request.headers.get("x-client-role")
        if client_role == "pit":
            await deps.require_kiosk_or_paired_pit(request)
        elif client_role == "debrief":
            await deps.require_paired_client(request)
            debrief_device_id = (
                request.headers.get("x-debrief-device-id") or request.query_params.get("device_id") or ""
            ).strip()
            if debrief_device_id and debrief_device_id in ctrl.state.debrief_devices:
                now_mono = _app_attr("time", time).monotonic()
                prev_seen = ctrl.state.debrief_last_seen_mono.get(debrief_device_id, 0.0)
                was_online = (now_mono - prev_seen) < DEBRIEF_ONLINE_TTL_SECONDS if prev_seen else False
                ctrl.state.touch_debrief_seen(debrief_device_id)
                if not was_online:
                    await ctrl.state.notify(force=True)
        else:
            deps.require_kiosk(request)
        ops = await ctrl.ledger.list_edits(since=since)
        if client_role == "debrief":
            def _is_internal_bundle(bid: str | None) -> bool:
                if not bid:
                    return False
                return (
                    bid == STAGING_BUNDLE_ID
                    or bid.startswith("_STAGING")
                    or bid.startswith("_UNSORTED")
                )

            allowed_debrief_ops = (
                "delete_bundle",
                "reassign_bundle",
                "delete_file",
                "move_file",
            )
            ops = [
                op
                for op in ops
                if op.op_type in allowed_debrief_ops
                and not _is_internal_bundle(op.src_bundle_id)
                and not _is_internal_bundle(op.target_bundle_id)
                and op.target_bundle_kind not in ("staged", "unsorted")
                and op.target_event_code not in ("_STAGING", "_UNSORTED")
            ]
        if limit is not None:
            ops = [] if limit <= 0 else ops[-limit:]
        response = JSONResponse(content=[op.model_dump(mode="json") for op in ops])
        if client_role in ("pit", "debrief") and ctrl.config.pairing_token.strip():
            mac = compute_cart_response_mac(
                ctrl.config.pairing_token,
                request.headers.get(PAIRING_CHALLENGE_HEADER, ""),
                response.status_code,
                bytes(response.body),
                build_cart_response_signed_headers(),
            )
            if mac:
                response.headers[PAIRING_RESPONSE_HEADER] = mac
        return response

    @router.post("/api/edits", dependencies=deps.paired_pit_only)
    async def post_edits(ops: list[BundleEditOp]) -> dict[str, int]:
        applied = 0
        for op in ops:
            if await ctrl.state.apply_edit_op(op, record=True):
                applied += 1
        return {"applied": applied}

    return router
