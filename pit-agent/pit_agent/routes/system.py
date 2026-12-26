"""System, OTA update, status, config, schedule, and diagnostics routes for Pit Agent."""

from __future__ import annotations

import logging
import platform
import re
import shutil
import socket
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from frc_match_core import (
    ActiveEventState,
    atomic_write_json,
    normalize_event_name,
    read_ota_log_tail,
    read_ota_progress,
    tail_log_file,
    validate_event_code,
)
from frc_match_core.http_security import split_host
from frc_match_core.models import utc_now
from frc_match_core.storage import _SPECIAL_EVENT_DIRS, UnsafePathError, safe_path_segment

from ..config import save_pit_config
from ..schemas import (
    CartConfigOverridesRequest,
    PitConfigUpdateRequest,
    PitSetEventRequest,
    SetPitEventRequest,
)

if TYPE_CHECKING:
    from ..app import PitAgentController

logger = logging.getLogger(__name__)


def _app_shutil() -> Any:
    """Resolve shutil through pit_agent.app so test patches on pit_agent.app.shutil apply."""
    app_mod = sys.modules.get("pit_agent.app")
    return getattr(app_mod, "shutil", shutil) if app_mod is not None else shutil


def build_system_router(
    controller: PitAgentController,
    local_pit_only: Sequence[Any],
) -> APIRouter:
    ctrl = controller
    router = APIRouter()

    @router.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "team_number": ctrl.config.team_number,
            "version": ctrl.updater.pit_version,
        }

    @router.get("/api/updates")
    async def get_updates() -> dict[str, Any]:
        return ctrl.updater.build_snapshot().model_dump(mode="json")

    @router.post("/api/updates/check", dependencies=local_pit_only)
    async def check_updates_now() -> dict[str, Any]:
        snap = await ctrl.updater.check_for_updates()
        return snap.model_dump(mode="json")

    @router.post("/api/updates/dismiss", dependencies=local_pit_only)
    async def dismiss_updates() -> dict[str, Any]:
        snap = await ctrl.updater.dismiss_current_update()
        return snap.model_dump(mode="json")

    @router.post("/api/updates/apply-pit", status_code=202, dependencies=local_pit_only)
    async def apply_pit_update() -> dict[str, Any]:
        if ctrl.updater.latest is None:
            await ctrl.updater.check_for_updates()
        if ctrl.updater.latest is None:
            raise HTTPException(
                status_code=400,
                detail="No official release metadata available. Check Pit internet access.",
            )
        if ctrl.updater._deploy_executor is None and not ctrl.updater.pit_install_managed:
            raise HTTPException(
                status_code=400,
                detail="Pit Agent is not running from a managed C:\\Team118 install. Run install.ps1 first.",
            )

        async def _run() -> None:
            try:
                await ctrl.updater.apply_pit_update()
            except Exception as exc:
                logger.warning("Background Pit update failed: %s", exc)

        if not ctrl.updater.start_background_operation(_run):
            return {"status": "already_running", "version": ctrl.updater.latest.version}
        return {"status": "started", "version": ctrl.updater.latest.version}

    @router.post("/api/updates/apply-cart", status_code=202, dependencies=local_pit_only)
    async def apply_cart_update() -> dict[str, Any]:
        if not ctrl.status.cart_connected:
            raise HTTPException(
                status_code=400,
                detail="Cart Hub is not connected. Plug Cart into Pit Ethernet first.",
            )
        if ctrl.updater.latest is None:
            await ctrl.updater.check_for_updates()
        if ctrl.updater.latest is None:
            raise HTTPException(
                status_code=400,
                detail="No official release metadata available. Check Pit internet access.",
            )
        if ctrl.updater.cart_update_state != "requested":
            return {
                "status": "awaiting_cart_confirmation",
                "version": ctrl.updater.latest.version,
            }

        async def _run() -> None:
            try:
                await ctrl.updater.push_update_to_cart()
            except Exception as exc:
                logger.warning("Background Cart update failed: %s", exc)

        if not ctrl.updater.start_background_operation(_run):
            return {"status": "already_running", "version": ctrl.updater.latest.version}
        return {"status": "started", "version": ctrl.updater.latest.version}

    @router.post("/api/updates/apply-all", status_code=202, dependencies=local_pit_only)
    async def apply_all_updates() -> dict[str, Any]:
        if ctrl.updater.latest is None:
            await ctrl.updater.check_for_updates()
        if ctrl.updater.latest is None:
            raise HTTPException(
                status_code=400,
                detail="No official release metadata available. Check Pit internet access.",
            )
        if ctrl.updater._deploy_executor is None and not ctrl.updater.pit_install_managed:
            raise HTTPException(
                status_code=400,
                detail="Pit Agent is not running from a managed C:\\Team118 install. Run install.ps1 first.",
            )

        async def _run() -> None:
            try:
                await ctrl.updater.apply_both_updates()
            except Exception as exc:
                logger.warning("Background combined update failed: %s", exc)

        if not ctrl.updater.start_background_operation(_run):
            return {"status": "already_running", "version": ctrl.updater.latest.version}
        resp: dict[str, Any] = {"status": "started", "version": ctrl.updater.latest.version}
        if (
            ctrl.status.cart_connected
            and ctrl.updater.cart_update_available
            and ctrl.updater.cart_update_state != "requested"
        ):
            resp["cart"] = {
                "status": "awaiting_cart_confirmation",
                "version": ctrl.updater.latest.version,
            }
        return resp

    @router.get("/api/updates/log", dependencies=local_pit_only)
    async def get_update_log() -> dict[str, Any]:
        prog = read_ota_progress(ctrl.config.data_root_dir, "Pit")
        lines = read_ota_log_tail(ctrl.config.data_root_dir, "Pit", max_lines=120)
        snap = ctrl.updater.build_snapshot()
        return {
            "state": snap.state,
            "progress_pct": snap.progress_pct,
            "stage": prog.stage if prog else snap.state,
            "detail": snap.detail,
            "error": snap.error,
            "lines": lines or snap.log_tail,
        }

    @router.post("/api/updates/cart-config-overrides", dependencies=local_pit_only)
    async def set_cart_config_overrides(body: CartConfigOverridesRequest) -> dict[str, Any]:
        try:
            ctrl.updater.set_cart_config_overrides(body.overrides)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ctrl.updater.build_snapshot().model_dump(mode="json")

    @router.post("/api/system/restart", status_code=202, dependencies=local_pit_only)
    async def restart_system() -> dict[str, str]:
        try:
            ctrl.restart_executor("Pit", ctrl.config.install_root)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "restarting", "role": "Pit"}

    @router.get("/api/status")
    async def get_status() -> dict[str, Any]:
        ctrl.refresh_status_counts()
        await ctrl.sync_engine.refresh_disk_usage()
        ctrl.refresh_advantagescope_available()
        ctrl.refresh_doglog_studio_available()
        return ctrl.status.model_dump(mode="json")

    @router.websocket("/ws/status")
    async def ws_status(ws: WebSocket) -> None:
        await ctrl.ws_hub.connect(ws)
        try:
            ctrl.refresh_status_counts()
            await ctrl.sync_engine.refresh_disk_usage()
            ctrl.refresh_advantagescope_available()
            ctrl.refresh_doglog_studio_available()
            await ws.send_json(ctrl.status.model_dump(mode="json"))
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text("pong")
        except WebSocketDisconnect:
            pass
        finally:
            await ctrl.ws_hub.disconnect(ws)

    @router.get("/api/event")
    async def get_pit_event() -> dict[str, Any]:
        return ctrl.get_active_event().model_dump(mode="json")

    @router.post("/api/event", dependencies=local_pit_only)
    async def set_pit_event(body: PitSetEventRequest) -> dict[str, Any]:
        try:
            ev_state = await ctrl.set_active_event(
                body.event_code, season_year=body.season_year
            )
        except UnsafePathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ev_state.model_dump(mode="json")

    @router.get("/api/config", dependencies=local_pit_only)
    async def get_pit_config() -> dict[str, Any]:
        ascope_exe = ctrl.resolve_advantagescope_executable()
        doglog_exe = ctrl.resolve_doglog_studio_executable()
        return {
            **ctrl.config.to_public_dict(),
            "resolved_advantagescope_exe": str(ascope_exe) if ascope_exe else None,
            "resolved_doglog_studio_exe": str(doglog_exe) if doglog_exe else None,
        }

    @router.put("/api/config", dependencies=local_pit_only)
    async def update_pit_config(body: PitConfigUpdateRequest) -> dict[str, Any]:
        updates = body.model_dump(exclude_none=True)
        validated: dict[str, Any] = {}
        yr_hint = updates.get("active_event_year")
        yr_norm = (
            yr_hint
            if isinstance(yr_hint, int)
            else (ctrl.config.active_event_year or ctrl.active_event.season_year)
        )
        for key, value in updates.items():
            if key == "active_event_code" and isinstance(value, str):
                if not value.strip():
                    value = None
                else:
                    cleaned_ev = normalize_event_name(value, season_year=yr_norm)
                    if cleaned_ev in _SPECIAL_EVENT_DIRS:
                        raise HTTPException(
                            status_code=400, detail="Reserved event directory name"
                        )
                    value = cleaned_ev
            elif key == "advantagescope_exe" and isinstance(value, str):
                cleaned = value.strip().strip('"').strip("'").strip()
                if not cleaned:
                    value = None
                else:
                    if any(ord(ch) < 32 for ch in cleaned) or cleaned.startswith(("\\\\", "//")):
                        raise HTTPException(status_code=400, detail="Invalid AdvantageScope path")
                    cand = Path(cleaned)
                    if cand.is_dir():
                        resolved_exe = None
                        for candidate_name in ("AdvantageScope.exe", "advantagescope"):
                            if (cand / candidate_name).is_file():
                                resolved_exe = cand / candidate_name
                                break
                        if resolved_exe is None:
                            raise HTTPException(
                                status_code=400,
                                detail="AdvantageScope executable not found in directory",
                            )
                        cand = resolved_exe
                    elif not cand.is_file():
                        raise HTTPException(
                            status_code=400,
                            detail="AdvantageScope executable does not exist",
                        )
                    allowed_names = {"advantagescope.exe", "advantagescope"}
                    if (
                        cand.name.lower() not in allowed_names
                        or cand.resolve().name.lower() not in allowed_names
                    ):
                        raise HTTPException(
                            status_code=400,
                            detail="Executable must be AdvantageScope",
                        )
                    value = str(cand)
            elif key == "doglog_studio_exe" and isinstance(value, str):
                cleaned = value.strip().strip('"').strip("'").strip()
                if not cleaned:
                    value = None
                else:
                    if any(ord(ch) < 32 for ch in cleaned) or cleaned.startswith(("\\\\", "//")):
                        raise HTTPException(status_code=400, detail="Invalid DogLog Studio path")
                    cand = Path(cleaned)
                    if cand.is_dir():
                        resolved_exe = None
                        for candidate_name in (
                            "DogLog Studio.exe",
                            "doglog-studio.exe",
                            "doglog-studio",
                            "doglog",
                        ):
                            if (cand / candidate_name).is_file():
                                resolved_exe = cand / candidate_name
                                break
                        if resolved_exe is None:
                            raise HTTPException(
                                status_code=400,
                                detail="DogLog Studio executable not found in directory",
                            )
                        cand = resolved_exe
                    elif not cand.is_file():
                        raise HTTPException(
                            status_code=400,
                            detail="DogLog Studio executable does not exist",
                        )
                    allowed_names = {
                        "doglog studio.exe",
                        "doglog-studio.exe",
                        "doglog-studio",
                        "doglog",
                    }
                    if (
                        cand.name.lower() not in allowed_names
                        or cand.resolve().name.lower() not in allowed_names
                    ):
                        raise HTTPException(
                            status_code=400,
                            detail="Executable must be DogLog Studio",
                        )
                    value = str(cand)
            elif key == "cart_hub_url" and isinstance(value, str):
                cleaned = value.strip().rstrip("/")
                if not cleaned:
                    value = None
                else:
                    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
                        raise HTTPException(status_code=400, detail="Invalid Cart Hub URL")
                    parsed = urlsplit(cleaned)
                    try:
                        _ = parsed.port
                    except ValueError as exc:
                        raise HTTPException(status_code=400, detail="Invalid Cart Hub URL port") from exc
                    if (
                        parsed.scheme.lower() not in ("http", "https")
                        or not parsed.hostname
                        or parsed.username is not None
                        or parsed.password is not None
                        or parsed.path not in ("", "/")
                        or parsed.query != ""
                        or parsed.fragment != ""
                    ):
                        raise HTTPException(status_code=400, detail="Invalid Cart Hub URL")
                    allowed_hosts = {
                        split_host(h) for h in ctrl.config.allowed_cart_hosts if h.strip()
                    }
                    if allowed_hosts and split_host(parsed.netloc) not in allowed_hosts:
                        raise HTTPException(
                            status_code=400,
                            detail="Cart Hub URL host is not in allowed_cart_hosts",
                        )
                    value = cleaned
            elif key == "rclone_remote" and isinstance(value, str):
                cleaned = value.strip()
                if (
                    not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*:", cleaned)
                    or cleaned.lower() == "local:"
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="rclone_remote must be a named remote ending with ':' (e.g. 'team118drive:')",
                    )
                value = cleaned
            elif key == "rclone_root_folder" and isinstance(value, str):
                cleaned = value.strip()
                if (
                    not cleaned
                    or "\\" in cleaned
                    or cleaned.startswith("-")
                    or any(ord(ch) < 32 for ch in cleaned)
                ):
                    raise HTTPException(status_code=400, detail="Invalid rclone_root_folder")
                trimmed = cleaned.strip("/")
                if not trimmed:
                    raise HTTPException(status_code=400, detail="Invalid rclone_root_folder")
                for seg in trimmed.split("/"):
                    try:
                        safe_path_segment(seg)
                    except UnsafePathError as exc:
                        raise HTTPException(
                            status_code=400, detail="Invalid rclone_root_folder segment"
                        ) from exc
                value = trimmed
            validated[key] = value
        for key, value in validated.items():
            setattr(ctrl.config, key, value)
        if ctrl.config_path is not None:
            save_pit_config(ctrl.config_path, ctrl.config)
        if any(
            k in validated
            for k in ("tba_api_key", "tba_base_url", "tba_enabled", "active_event_code", "active_event_year")
        ):
            await ctrl.tba_worker.refresh_once()
        if validated.get("active_event_code"):
            await ctrl.set_active_event(
                validated["active_event_code"],
                season_year=validated.get("active_event_year") or ctrl.config.active_event_year,
            )
        elif "active_event_year" in validated and ctrl.config.active_event_code:
            await ctrl.set_active_event(
                ctrl.config.active_event_code,
                season_year=validated["active_event_year"],
            )
        elif "active_event_code" in validated and validated["active_event_code"] is None:
            fallback_code = ctrl.tba_worker.snapshot.active_event_code or "TEST"
            fallback_yr = (
                ctrl.tba_worker.snapshot.season_year
                or ctrl.config.active_event_year
                or ctrl.active_event.season_year
            )
            ctrl.active_event = ActiveEventState(
                event_code=fallback_code,
                season_year=fallback_yr,
                updated_at=utc_now(),
                source="pit",
            )
            ctrl._active_event_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(
                ctrl._active_event_path, ctrl.active_event.model_dump(mode="json")
            )
            ctrl.status.active_event_code = fallback_code
        if any(k in validated for k in ("rclone_enabled", "rclone_remote", "rclone_root_folder")):
            await ctrl.cloud_uploader.recheck_rclone(force_notify=True)
        ctrl.refresh_advantagescope_available(force=True)
        ctrl.refresh_doglog_studio_available(force=True)
        await ctrl.broadcast_status()
        ascope_exe = ctrl.resolve_advantagescope_executable()
        doglog_exe = ctrl.resolve_doglog_studio_executable()
        return {
            **ctrl.config.to_public_dict(),
            "resolved_advantagescope_exe": str(ascope_exe) if ascope_exe else None,
            "resolved_doglog_studio_exe": str(doglog_exe) if doglog_exe else None,
        }

    @router.get("/api/schedule")
    async def get_schedule() -> dict[str, Any]:
        return ctrl.tba_worker.get_snapshot().model_dump(mode="json")

    @router.post("/api/schedule/refresh", dependencies=local_pit_only)
    async def refresh_schedule() -> dict[str, Any]:
        snap = await ctrl.tba_worker.refresh_once()
        return snap.model_dump(mode="json")

    @router.post("/api/schedule/event", dependencies=local_pit_only)
    async def set_schedule_event(body: SetPitEventRequest) -> dict[str, Any]:
        ev = validate_event_code(body.event_code.upper()) if body.event_code else None
        snap = await ctrl.tba_worker.set_active_event(
            ev, season_year=body.season_year, mode=body.mode
        )
        return snap.model_dump(mode="json")

    @router.get("/api/diagnostics", dependencies=local_pit_only)
    async def diagnostics() -> dict[str, Any]:
        sh = _app_shutil()
        ascope_exe = ctrl.resolve_advantagescope_executable()
        doglog_exe = ctrl.resolve_doglog_studio_executable()
        return {
            "hostname": socket.gethostname(),
            "rclone_path": sh.which(ctrl.config.rclone_executable),
            "ffmpeg_path": sh.which(ctrl.config.ffmpeg_executable),
            "advantagescope_exe": str(ascope_exe) if ascope_exe else None,
            "doglog_studio_exe": str(doglog_exe) if doglog_exe else None,
            "archive_root": str(ctrl.config.archive_path.resolve()),
        }

    @router.post("/api/diagnostics/recheck", dependencies=local_pit_only)
    async def recheck_diagnostics() -> dict[str, Any]:
        await ctrl.cloud_uploader.recheck_rclone(force_notify=True)
        if hasattr(ctrl.postprocess, "is_ffmpeg_available"):
            ctrl.status.ffmpeg_available = ctrl.postprocess.is_ffmpeg_available()
        ctrl.refresh_advantagescope_available(force=True)
        ctrl.refresh_doglog_studio_available(force=True)
        await ctrl.broadcast_status()
        diag = await diagnostics()
        return {
            **diag,
            "rclone_path": ctrl.cloud_uploader.resolved_rclone_path(),
            "rclone_available": ctrl.status.rclone_available,
            "upload_pending_count": ctrl.status.upload_pending_count,
        }

    @router.get("/api/diagnostics/bundle", dependencies=local_pit_only)
    async def diagnostics_bundle() -> dict[str, Any]:
        sh = _app_shutil()
        ctrl.refresh_status_counts()
        ctrl.refresh_advantagescope_available()
        ctrl.refresh_doglog_studio_available()
        diag = await diagnostics()
        ledger_summary = await ctrl.ledger.summary()
        usage = sh.disk_usage(ctrl.config.archive_path)
        log_file = (Path(ctrl.config.log_dir) / "pit-agent.log") if ctrl.config.log_dir else None
        return {
            "service": "pit-agent",
            "platform": platform.platform(),
            "hostname": socket.gethostname(),
            "config": ctrl.config.to_public_dict(),
            "live_status": ctrl.status.model_dump(mode="json"),
            "diagnostics": diag,
            "disk_archive_free_gb": round(usage.free / (1024**3), 1),
            "ledger_summary": ledger_summary,
            "log_tail": tail_log_file(log_file, lines=200),
        }

    return router
