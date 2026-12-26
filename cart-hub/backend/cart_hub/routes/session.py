"""Active match session, event, schedule, arrival dismissal, and staging triage routes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from frc_match_core import (
    ActiveEventState,
    EventScheduleSnapshot,
    normalize_event_name,
    parse_manual_match_label,
)

from ..schemas import AssignStagedRequest, SetEventRequest, SetMatchRequest
from . import CartAuthDeps

if TYPE_CHECKING:
    from ..app import CartHubController


def build_session_router(controller: CartHubController, deps: CartAuthDeps) -> APIRouter:
    """Register session, event, schedule, recent arrival, and staging inbox routes."""
    ctrl = controller
    router = APIRouter()

    @router.post("/api/session/match", dependencies=deps.kiosk_only)
    async def set_active_match(body: SetMatchRequest) -> dict[str, Any]:
        parsed = parse_manual_match_label(body.match_label)
        if parsed is None:
            raise HTTPException(
                status_code=400, detail="Match label must be P, Q, E, or F1-F3 (e.g. Q42, F1)"
            )
        mtype, mnum = parsed
        _, manifest = await ctrl.state.set_manual_match(
            event_code=body.event_code,
            match_type=mtype,
            match_number=mnum,
        )
        return manifest.model_dump(mode="json")

    @router.post("/api/session/new", dependencies=deps.kiosk_only)
    async def new_session() -> dict[str, str]:
        await ctrl.state.start_new_session()
        return {"status": "ok"}

    @router.post("/api/session/event", dependencies=deps.kiosk_only)
    async def set_active_event(body: SetEventRequest) -> dict[str, Any]:
        ev = normalize_event_name(body.event_code, season_year=body.season_year)
        await ctrl.state.set_active_event(ev, season_year=body.season_year, source="cart")
        return ctrl.state.active_event.model_dump(mode="json")

    @router.get("/api/event")
    async def get_active_event() -> dict[str, Any]:
        return ctrl.state.active_event.model_dump(mode="json")

    @router.post("/api/event", dependencies=deps.paired_pit_only)
    async def push_active_event(body: ActiveEventState) -> dict[str, Any]:
        await ctrl.state.apply_pit_active_event(body)
        return ctrl.state.active_event.model_dump(mode="json")

    @router.post("/api/session/override/clear", dependencies=deps.kiosk_only)
    async def clear_manual_override() -> dict[str, str]:
        await ctrl.state.clear_manual_override()
        return {"status": "ok"}

    @router.get("/api/schedule")
    async def get_schedule() -> dict[str, Any]:
        if ctrl.state.schedule is None:
            return EventScheduleSnapshot(
                team_number=ctrl.config.team_number,
                active_event_code=ctrl.state.session.event_code or ctrl.config.default_event_code,
            ).model_dump(mode="json")
        return ctrl.state.schedule.model_dump(mode="json")

    @router.post("/api/schedule", dependencies=deps.paired_pit_only)
    async def set_schedule(body: EventScheduleSnapshot) -> dict[str, str]:
        await ctrl.state.set_schedule_snapshot(body)
        return {"status": "ok"}

    @router.post("/api/arrivals/{arrival_id}/dismiss", dependencies=deps.kiosk_only)
    async def dismiss_arrival(arrival_id: str) -> dict[str, bool]:
        dismissed = await ctrl.state.dismiss_arrival(arrival_id)
        return {"dismissed": dismissed}

    @router.get("/api/staging", dependencies=deps.kiosk_only)
    async def get_staging() -> dict[str, Any]:
        runs = ctrl.state.list_staged_runs()
        return {
            "runs": [r.model_dump(mode="json") for r in runs],
            "file_count": sum(len(r.files) for r in runs),
        }

    @router.post("/api/staging/assign", dependencies=deps.kiosk_only)
    async def assign_staged(body: AssignStagedRequest) -> dict[str, Any]:
        try:
            manifest = await ctrl.state.assign_staged_files(
                body.relative_paths,
                target_mode=body.target_mode,
                match_label=body.match_label,
                event_code=body.event_code,
                switch_active_match=body.switch_active_match,
                also_move_recent_from_bundle_id=body.also_move_recent_from_bundle_id,
                also_move_recent_paths=body.also_move_recent_paths,
                on_limelight_moved=ctrl.transcode_worker.enqueue_bundle_entry,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if manifest is None:
            raise HTTPException(status_code=400, detail="No staged files selected")
        return manifest.model_dump(mode="json")

    @router.post("/api/staging/park-remaining", dependencies=deps.kiosk_only)
    async def park_remaining_staged() -> dict[str, int]:
        count = await ctrl.state.park_all_staged_to_unsorted()
        return {"parked": count}

    return router
