"""System health, OTA update, live status/WebSocket, config, and diagnostics routes."""

from __future__ import annotations

import asyncio
import errno
import json
import platform
import re
import shutil
import socket
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from frc_match_core import (
    NodeVersionResponse,
    StreamingAtomicWriter,
    UpdateOfferPayload,
    is_newer_version,
    launch_detached_deploy,
    normalize_version,
    parse_semver,
    read_ota_log_tail,
    read_ota_progress,
    tail_log_file,
    validate_cart_config_overrides,
    verify_release_signature,
)
from frc_match_core.http_security import compute_cart_challenge_proof, is_loopback_client
from frc_match_core.storage import MIN_FREE_LOG_BYTES, DiskSpaceError, ensure_disk_space

from ..config import save_cart_config
from ..middleware import DEFAULT_MAX_OTA_PACKAGE_BYTES, _app_attr
from ..schemas import ConfigUpdateRequest
from . import CartAuthDeps

if TYPE_CHECKING:
    from ..app import CartHubController


def build_system_router(controller: CartHubController, deps: CartAuthDeps) -> APIRouter:
    """Register health, pairing nonce, OTA update, status/WS, control, config, and diagnostic routes."""
    ctrl = controller
    router = APIRouter()

    @router.get("/api/health")
    async def health(challenge: str | None = None) -> dict[str, Any]:
        # mdns info is included so "the Pit cannot see the cart" can be diagnosed from
        # another machine over HTTP, without logging into the cart.
        payload: dict[str, Any] = {
            "status": "ok",
            "team_number": ctrl.config.team_number,
            "version": ctrl.state.app_version,
            "pairing_required": bool(ctrl.config.pairing_token.strip()),
            "mdns_enabled": bool(ctrl.config.enable_mdns),
            "mdns": ctrl.mdns.status(),
            "active_event_code": ctrl.state.active_event.event_code,
            "active_event_year": ctrl.state.active_event.season_year,
            "active_match_label": ctrl.state.active_match_label,
            "active_match_source": ctrl.state.session.source,
            "active_match_replay": ctrl.state.session.replay_number,
            "media_push_supported": True,
        }
        # Answer a Pit challenge so it can tell this Cart from a rogue one without sending the token
        proof = compute_cart_challenge_proof(ctrl.config.pairing_token, challenge or "")
        if proof:
            payload["pairing_proof"] = proof
        return payload

    @router.get("/api/pairing/nonce")
    async def pairing_nonce() -> dict[str, str]:
        """Single-use nonce the Pit signs for its next protected request (stateless; see PairingNonceStore)."""
        return {"nonce": deps.pairing_nonces.issue()}

    async def _build_version_payload(*, include_logs: bool) -> dict[str, Any]:
        live = await ctrl.state.build_live_status()
        log_tail = (
            read_ota_log_tail(ctrl.config.data_root_dir, "Cart", max_lines=80)
            if include_logs and live.update_state in ("installing", "restarting", "error")
            else []
        )
        resp = NodeVersionResponse(
            role="Cart",
            version=ctrl.state.app_version,
            install_managed=ctrl.state.install_managed or ctrl.deploy_executor is not None,
            update_state=live.update_state,
            update_available_version=live.update_available_version,
            update_requested_version=(
                ctrl.state.update_requested_version if live.update_state == "requested" else None
            ),
            update_detail=live.update_detail,
            update_error=live.update_error,
            update_progress_pct=live.update_progress_pct,
            update_log_tail=log_tail,
        )
        return resp.model_dump(mode="json")

    @router.get("/api/version")
    async def get_version(request: Request, role: str | None = None) -> dict[str, Any]:
        client_host = request.client.host if request.client else None
        is_kiosk = is_loopback_client(client_host, ctrl.config.control_allowed_ips)
        pit_verified = False
        if role == "pit":
            if ctrl.config.pairing_token.strip():
                await deps.require_paired_pit(request)
                pit_verified = True
            if is_kiosk or pit_verified or not ctrl.config.pairing_token.strip():
                ctrl.state.mark_pit_seen(sync_completed=False)
        can_read_logs = is_kiosk or pit_verified
        return await _build_version_payload(include_logs=can_read_logs)

    @router.post("/api/update/notify", dependencies=deps.paired_pit_only)
    async def notify_update_available(offer: UpdateOfferPayload, request: Request) -> dict[str, Any]:
        """Called by connected Pit PC to advertise whether a newer release is available."""
        ctrl.state.mark_pit_seen(sync_completed=False)
        sender_ip = request.client.host if request.client else None
        latest = normalize_version(offer.latest_version)

        # Never let another host cancel or mutate an active/confirmed update handshake
        if ctrl.state.update_state in ("requested", "transferring", "installing", "restarting"):
            if sender_ip != ctrl.state.update_confirmed_ip:
                raise HTTPException(status_code=409, detail="Update already confirmed for another Pit host.")
            return await _build_version_payload(include_logs=True)

        if is_newer_version(latest, ctrl.state.app_version):
            ctrl.state.update_offer_ip = sender_ip
            ctrl.state.update_available_version = latest
            ctrl.state.update_release_notes = offer.release_notes
            ctrl.state.update_asset_size_mb = offer.asset_size_mb
            if ctrl.state.update_state in ("idle", "up_to_date", "error"):
                ctrl.state.update_state = "available"
                ctrl.state.update_detail = f"v{latest} ready via Pit PC"
                ctrl.state.update_error = None
        else:
            if ctrl.state.update_state == "available":
                ctrl.state.update_state = "idle"
                ctrl.state.update_available_version = None
                ctrl.state.update_requested_version = None
                ctrl.state.update_offer_ip = None
                ctrl.state.update_detail = ""
        await ctrl.state.notify(force=True)
        return await _build_version_payload(include_logs=True)

    @router.post("/api/update/request", dependencies=deps.kiosk_only)
    async def request_update_from_pit() -> dict[str, Any]:
        """Triggered from the Cart touchscreen to ask the connected Pit PC to push the update."""
        live = await ctrl.state.build_live_status()
        if not live.pit_connected:
            raise HTTPException(status_code=409, detail="Connect Cart to Pit Ethernet to update.")
        target_ver = ctrl.state.update_available_version
        if not target_ver or not is_newer_version(target_ver, ctrl.state.app_version):
            raise HTTPException(status_code=400, detail="No newer update is currently available.")
        ctrl.state.update_state = "requested"
        ctrl.state.update_requested_version = target_ver
        # Only the Pit whose offer the operator just confirmed may deliver the package
        ctrl.state.update_confirmed_ip = ctrl.state.update_offer_ip
        ctrl.state.update_detail = f"Requesting v{target_ver} from Pit PC…"
        ctrl.state.update_error = None
        await ctrl.state.notify(force=True)
        return {"status": "requested", "version": target_ver}

    @router.post("/api/update/dismiss", dependencies=deps.kiosk_only)
    async def dismiss_update() -> dict[str, Any]:
        ctrl.state.update_dismissed_version = ctrl.state.update_available_version
        await ctrl.state.notify(force=True)
        return {"status": "dismissed", "version": ctrl.state.update_dismissed_version}

    @router.post("/api/update/apply", status_code=202, dependencies=deps.pairing_preflight_only)
    async def apply_update_package(
        request: Request,
        package: UploadFile = File(...),
        version: str = Form("unknown"),
        sha256: str = Form(""),
        signature: str = Form(""),
        config_overrides: str = Form(""),
    ) -> dict[str, Any]:
        """Receive a signed release zip from the Pit PC and launch atomic Cart deployment.

        Enforces three independent layers before running `deploy/deploy.ps1`:
        1. Valid semver + SHA-256 + Ed25519 release signature verified against the maintainer public key.
        2. Explicit operator confirmation on the Cart touchscreen (`/api/update/request`, loopback-only)
           bound to the offering Pit IP (and optional shared `pairing_token`).
        3. Server-generated archive path (client filename is never used on disk).
        """
        await deps.require_paired_client_after_body(request)
        clean_ver = normalize_version(version)
        expected = sha256.strip().split()[0].lower() if sha256.strip() else ""
        if parse_semver(clean_ver) is None or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise HTTPException(status_code=400, detail="A valid version and SHA-256 are required.")
        verify_sig = _app_attr("verify_release_signature", verify_release_signature)
        if not verify_sig(
            clean_ver,
            expected,
            signature,
            public_key_b64=ctrl.config.release_signing_public_key,
        ):
            raise HTTPException(
                status_code=400,
                detail="Release package failed Ed25519 signature verification.",
            )
        sender_ip = request.client.host if request.client else None
        if (
            ctrl.state.update_state != "requested"
            or ctrl.state.update_requested_version != clean_ver
            or sender_ip is None
            or sender_ip != ctrl.state.update_confirmed_ip
        ):
            if clean_ver == ctrl.state.update_available_version and ctrl.state.update_state != "requested":
                ctrl.state.update_detail = f"v{clean_ver} ready · tap Update on the Cart to install"
                await ctrl.state.notify(force=True)
            raise HTTPException(
                status_code=409,
                detail="Confirm this update on the Cart touchscreen first.",
            )

        validated_overrides: dict[str, Any] = {}
        if config_overrides and config_overrides.strip():
            try:
                raw_ovr = json.loads(config_overrides)
                if not isinstance(raw_ovr, dict):
                    raise ValueError("config_overrides must be a JSON object")
                validated_overrides = validate_cart_config_overrides(raw_ovr)
            except (json.JSONDecodeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"Invalid config_overrides: {exc}") from exc

        if ctrl.deploy_executor is None and not ctrl.state.install_managed:
            raise HTTPException(
                status_code=409,
                detail="Cart Hub is not running from a managed C:\\Team118 install. Run install.ps1 first.",
            )

        ctrl.state.mark_pit_seen(sync_completed=False)
        ctrl.state.update_state = "transferring"
        ctrl.state.update_detail = f"Receiving v{clean_ver} from Pit PC…"
        ctrl.state.update_error = None
        await ctrl.state.notify(force=True)

        updates_dir = ctrl.config.data_root_dir / "updates" / "incoming"
        try:
            ensure_disk_space(
                updates_dir,
                needed_bytes=package.size or 0,
                min_free_bytes=MIN_FREE_LOG_BYTES,
                label="Cart NVMe",
            )
        except DiskSpaceError as exc:
            ctrl.state.update_state = "error"
            ctrl.state.update_error = str(exc)
            ctrl.state.update_detail = ctrl.state.update_error
            await ctrl.state.notify(force=True)
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        dest_zip = updates_dir / f"team118-mars-{clean_ver}.zip"

        class _UploadTooLarge(Exception):
            pass

        max_ota_bytes = _app_attr("MAX_OTA_PACKAGE_BYTES", DEFAULT_MAX_OTA_PACKAGE_BYTES)
        writer_cls = _app_attr("StreamingAtomicWriter", StreamingAtomicWriter)
        total_written = 0
        try:
            updates_dir.mkdir(parents=True, exist_ok=True)
            with writer_cls(dest_zip) as writer:
                while True:
                    chunk = await package.read(1024 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_ota_bytes:
                        raise _UploadTooLarge(
                            f"Release package exceeds maximum allowed size "
                            f"({max_ota_bytes // (1024 * 1024)} MB)."
                        )
                    writer.write(chunk)
            actual_sha = writer.sha256.lower()
        except _UploadTooLarge as exc:
            dest_zip.unlink(missing_ok=True)
            ctrl.state.update_state = "error"
            ctrl.state.update_error = str(exc)
            ctrl.state.update_detail = ctrl.state.update_error
            await ctrl.state.notify(force=True)
            raise HTTPException(status_code=413, detail=ctrl.state.update_error) from exc
        except OSError as exc:
            dest_zip.unlink(missing_ok=True)
            if exc.errno == errno.ENOSPC or isinstance(exc, DiskSpaceError):
                ctrl.state.update_state = "error"
                ctrl.state.update_error = f"Not enough disk space receiving package: {exc}"
                ctrl.state.update_detail = ctrl.state.update_error
                await ctrl.state.notify(force=True)
                raise HTTPException(status_code=507, detail=ctrl.state.update_error) from exc
            ctrl.state.update_state = "error"
            ctrl.state.update_error = f"Failed receiving package: {exc}"
            ctrl.state.update_detail = ctrl.state.update_error
            await ctrl.state.notify(force=True)
            raise HTTPException(status_code=500, detail=ctrl.state.update_error) from exc
        except Exception as exc:
            dest_zip.unlink(missing_ok=True)
            ctrl.state.update_state = "error"
            ctrl.state.update_error = f"Failed receiving package: {exc}"
            ctrl.state.update_detail = ctrl.state.update_error
            await ctrl.state.notify(force=True)
            raise HTTPException(status_code=500, detail=ctrl.state.update_error) from exc

        if actual_sha != expected:
            dest_zip.unlink(missing_ok=True)
            ctrl.state.update_state = "error"
            ctrl.state.update_error = f"SHA-256 mismatch (expected {expected[:12]}, got {actual_sha[:12]})"
            ctrl.state.update_detail = ctrl.state.update_error
            await ctrl.state.notify(force=True)
            raise HTTPException(status_code=400, detail=ctrl.state.update_error)

        ctrl.state.update_state = "installing"
        ctrl.state.update_detail = f"Installing v{clean_ver} & restarting Cart Hub…"
        await ctrl.state.notify(force=True)

        executor = ctrl.deploy_executor or launch_detached_deploy
        try:
            deploy_kwargs: dict[str, Any] = {
                "role": "Cart",
                "package_path": dest_zip,
                "expected_sha256": actual_sha,
                "install_root": Path(ctrl.config.install_root),
                "data_root": ctrl.config.data_root_dir,
            }
            if validated_overrides:
                deploy_kwargs["config_overrides"] = validated_overrides
            log_path = executor(**deploy_kwargs)
        except Exception as exc:
            ctrl.state.update_state = "error"
            ctrl.state.update_error = str(exc)
            ctrl.state.update_detail = f"Install failed: {exc}"
            await ctrl.state.notify(force=True)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        ctrl.state.update_state = "restarting"
        ctrl.state.update_requested_version = None
        ctrl.state.update_detail = f"Applying v{clean_ver} — Cart Hub will restart shortly…"
        await ctrl.state.notify(force=True)
        return {
            "status": "installing",
            "version": clean_ver,
            "sha256": actual_sha,
            "log_file": str(log_path),
        }

    @router.get("/api/update/log", dependencies=deps.kiosk_only)
    async def get_cart_update_log() -> dict[str, Any]:
        prog = read_ota_progress(ctrl.config.data_root_dir, "Cart")
        lines = read_ota_log_tail(ctrl.config.data_root_dir, "Cart", max_lines=120)
        live = await ctrl.state.build_live_status()
        return {
            "state": live.update_state,
            "progress_pct": live.update_progress_pct,
            "stage": prog.stage if prog else live.update_state,
            "detail": live.update_detail,
            "error": live.update_error,
            "lines": lines,
        }

    @router.get("/api/status")
    async def get_status() -> dict[str, Any]:
        snapshot = await ctrl.state.build_live_status()
        return snapshot.model_dump(mode="json")

    @router.websocket("/ws/status")
    async def ws_status(ws: WebSocket) -> None:
        await ctrl.ws_hub.connect(ws)
        try:
            snapshot = await ctrl.state.build_live_status()
            await ws.send_json(snapshot.model_dump(mode="json"))
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text("pong")
        except WebSocketDisconnect:
            pass
        finally:
            await ctrl.ws_hub.disconnect(ws)

    @router.post("/api/pit/recheck", dependencies=deps.kiosk_only)
    async def recheck_pit_connection() -> dict[str, Any]:
        if ctrl.config.enable_mdns:
            if ctrl.mdns.registered:
                try:
                    await ctrl.mdns.stop()
                except Exception:
                    pass
            await ctrl.mdns.start()
        live = await ctrl.state.build_live_status()
        await ctrl.state.notify(force=True)
        return live.model_dump(mode="json")

    @router.post("/api/shuttle/eject", dependencies=deps.kiosk_only)
    async def eject_shuttle() -> dict[str, str]:
        return await ctrl.shuttle_worker.safe_eject()

    @router.post("/api/system/restart", status_code=202, dependencies=deps.kiosk_only)
    async def restart_system() -> dict[str, str]:
        try:
            ctrl.restart_executor("Cart", ctrl.config.install_root)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "restarting", "role": "Cart"}

    @router.get("/api/config")
    async def get_config(request: Request, role: str | None = None) -> dict[str, Any]:
        client_role = role or request.headers.get("x-client-role")
        if client_role == "pit":
            await deps.require_kiosk_or_paired_pit(request)
        else:
            deps.require_kiosk(request)
        return ctrl.config.to_public_dict()

    @router.put("/api/config", dependencies=deps.kiosk_only)
    async def update_config(body: ConfigUpdateRequest) -> dict[str, Any]:
        updates = body.model_dump(exclude_none=True)
        for key, value in updates.items():
            setattr(ctrl.config, key, value)
        if "default_event_code" in updates:
            await ctrl.state.set_active_event(updates["default_event_code"], source="manual")
        ctrl.state.rebuild_limelight_states()
        ctrl.state.ffmpeg_available = ctrl.transcode_worker.is_ffmpeg_available()
        if updates.get("ffmpeg_enabled") is True:
            scan_task = asyncio.create_task(
                ctrl.transcode_worker.enqueue_existing_pending(),
                name="transcode_enqueue_scan",
            )
            ctrl._ad_hoc_tasks.add(scan_task)
            scan_task.add_done_callback(ctrl._ad_hoc_tasks.discard)
        if ctrl.config_path:
            save_cart_config(ctrl.config_path, ctrl.config)
        await ctrl.state.notify(force=True)
        return ctrl.config.to_public_dict()

    @router.get("/api/diagnostics", dependencies=deps.kiosk_only)
    async def diagnostics() -> dict[str, Any]:
        rio_ok = await ctrl.robot_worker.adapter.is_reachable(ctrl.config)
        ll_results: dict[str, bool] = {}
        async with httpx.AsyncClient(timeout=1.5) as client:
            for ll in ctrl.config.limelights:
                try:
                    resp = await client.get(f"http://{ll.host}:{ll.port}/recording-list")
                    ll_results[ll.name] = resp.status_code == 200
                except Exception:
                    ll_results[ll.name] = False

        adb_devices: list[str] = []
        if shutil.which("adb"):
            try:
                proc = await asyncio.create_subprocess_exec(
                    "adb", "devices", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                )
                out_b, _ = await proc.communicate()
                adb_devices = [
                    line.split()[0]
                    for line in out_b.decode(errors="replace").splitlines()[1:]
                    if len(line.split()) >= 2 and line.split()[1] == "device"
                ]
            except Exception:
                pass

        ffmpeg_path = shutil.which(ctrl.config.ffmpeg_executable)
        return {
            "hostname": socket.gethostname(),
            "roborio_reachable": rio_ok,
            "limelights": ll_results,
            "adb_installed": shutil.which("adb") is not None,
            "adb_devices": adb_devices,
            "ifuse_installed": shutil.which("ifuse") is not None,
            "ffmpeg_installed": ffmpeg_path is not None,
            "ffmpeg_path": ffmpeg_path,
            "shuttle_mount": str(ctrl.state.shuttle_mount_root)
            if ctrl.state.shuttle_mount_root
            else None,
        }

    @router.get("/api/diagnostics/bundle", dependencies=deps.kiosk_only)
    async def diagnostics_bundle() -> dict[str, Any]:
        diag = await diagnostics()
        live = await ctrl.state.build_live_status()
        ledger_summary = await ctrl.ledger.summary()
        log_file = (Path(ctrl.config.log_dir) / "cart-hub.log") if ctrl.config.log_dir else None
        return {
            "service": "cart-hub",
            "platform": platform.platform(),
            "hostname": socket.gethostname(),
            "config": ctrl.config.to_public_dict(),
            "live_status": live.model_dump(mode="json"),
            "diagnostics": diag,
            "ledger_summary": ledger_summary,
            "log_tail": tail_log_file(log_file, lines=200),
        }

    return router
