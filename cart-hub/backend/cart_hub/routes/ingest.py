"""Robot log, field media, Driver Station upload, and debrief tablet ingest routes."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import time
from datetime import timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from frc_match_core import (
    BundleFileEntry,
    SortDecision,
    StreamingAtomicWriter,
    extract_capture_timestamp,
    is_ds_log,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import (
    MIN_FREE_LOG_BYTES,
    DiskSpaceError,
    ensure_disk_space,
    safe_join,
    safe_path_segment,
)

from ..middleware import (
    DEFAULT_MAX_DS_LOG_BYTES,
    DEFAULT_MAX_MEDIA_PUSH_BYTES,
    _app_attr,
    _measure_upload_size,
)
from ..schemas import (
    DebriefAckRequest,
    DebriefHeartbeatRequest,
    DownloadClipsRequest,
    DownloadPathsRequest,
)
from ..state import DEBRIEF_ONLINE_TTL_SECONDS
from ..workers.media_worker import PUSH_VIDEO_EXTENSIONS
from . import CartAuthDeps

if TYPE_CHECKING:
    from ..app import CartHubController

logger = logging.getLogger(__name__)


def build_ingest_router(controller: CartHubController, deps: CartAuthDeps) -> APIRouter:
    """Register robot log, field video, Driver Station upload, and debrief tablet routes."""
    ctrl = controller
    router = APIRouter()

    @router.get("/api/robot/logs", dependencies=deps.kiosk_only)
    async def list_robot_logs() -> list[dict[str, Any]]:
        try:
            logs = await ctrl.robot_worker.list_remote_logs()
        except Exception:
            logger.warning("Failed to list roboRIO logs", exc_info=True)
            raise HTTPException(
                status_code=503,
                detail="No roboRIO found. Connect the robot over Ethernet and retry.",
            ) from None
        return [
            {
                "filename": item.filename,
                "remote_path": item.remote_path,
                "size_bytes": item.size_bytes,
                "mtime_epoch": item.mtime_epoch,
                "is_fms": item.is_fms,
                "is_stub": item.is_stub,
                "event_code": item.event_code,
                "match_id": item.match_id,
                "on_cart": item.on_cart,
                "log_kind": item.log_kind,
            }
            for item in logs
        ]

    @router.post("/api/robot/download", dependencies=deps.kiosk_only)
    async def download_robot_logs(body: DownloadPathsRequest) -> dict[str, int]:
        try:
            count = await ctrl.robot_worker.sync_once(force_manual_paths=body.remote_paths)
        except Exception:
            logger.warning("Failed to download roboRIO logs", exc_info=True)
            raise HTTPException(
                status_code=503,
                detail="Could not copy logs from the roboRIO. Check the Cart logs.",
            ) from None
        return {"downloaded": count}

    @router.get("/api/media/clips", dependencies=deps.kiosk_only)
    async def list_media_clips() -> list[dict[str, Any]]:
        clips = await ctrl.media_worker.list_all_clips()
        return [
            {
                "clip_id": c.clip_id,
                "adapter_name": c.adapter_name,
                "device_id": c.device_id,
                "device_label": c.device_label,
                "filename": c.filename,
                "size_bytes": c.size_bytes,
                "mtime_epoch": c.mtime_epoch,
                "on_cart": c.on_cart,
            }
            for c in clips
        ]

    @router.post("/api/media/download", dependencies=deps.kiosk_only)
    async def download_media_clips(body: DownloadClipsRequest) -> dict[str, int]:
        count = await ctrl.media_worker.sync_once(force_clip_ids=body.clip_ids)
        return {"downloaded": count}

    @router.post("/api/media/upload", dependencies=deps.kiosk_only)
    async def upload_media_clip(file: UploadFile = File(...)) -> dict[str, Any]:
        filename = file.filename or "field_upload.mp4"
        upload_size = (
            file.size
            if file.size is not None
            else await asyncio.to_thread(_measure_upload_size, file.file)
        )
        try:
            entry = await ctrl.media_worker.ingest_uploaded_stream(
                filename, file.file, expected_size=upload_size
            )
        except DiskSpaceError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise HTTPException(status_code=507, detail=f"Disk full on Cart NVMe: {exc}") from exc
            raise
        return entry.model_dump(mode="json")

    @router.post("/api/media/push", dependencies=deps.pairing_preflight_only)
    async def push_media_clip(
        request: Request,
        file: UploadFile = File(...),
        metadata: str | None = Form(default=None),
        expected_sha256: str | None = Form(default=None),
        device_id: str | None = Form(default=None),
    ) -> dict[str, Any]:
        """LAN field-recorder ingest endpoint with SHA-256 verification and structured ACK."""
        await deps.require_paired_client_after_body(request)
        safe_name = safe_path_segment(
            Path((file.filename or "field_upload.mp4").replace("\\", "/")).name
        )
        if Path(safe_name).suffix.lower() not in PUSH_VIDEO_EXTENSIONS:
            allowed = ", ".join(sorted(PUSH_VIDEO_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported video file type. Allowed: {allowed}.",
            )

        max_media_bytes = _app_attr("MAX_MEDIA_PUSH_BYTES", DEFAULT_MAX_MEDIA_PUSH_BYTES)
        upload_size = (
            file.size
            if file.size is not None
            else await asyncio.to_thread(_measure_upload_size, file.file)
        )
        if upload_size is not None and upload_size > max_media_bytes:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Field video exceeds maximum allowed size "
                    f"({max_media_bytes // (1024 * 1024 * 1024)} GB)."
                ),
            )

        parsed_meta: dict[str, Any] = {}
        if metadata is not None and metadata.strip():
            try:
                loaded = json.loads(metadata)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid metadata JSON: {exc}") from exc
            if not isinstance(loaded, dict):
                raise HTTPException(status_code=400, detail="metadata JSON must be an object.")
            parsed_meta = loaded

        client_ip = request.client.host if request.client else "field-recorder"
        source_dev = (
            (device_id or "").strip()
            or str(parsed_meta.get("device_id") or "").strip()
            or f"field-recorder:{client_ip}"
        )
        try:
            return await ctrl.media_worker.ingest_pushed_clip(
                safe_name,
                file.file,
                metadata=parsed_meta,
                expected_size=upload_size,
                expected_sha256=expected_sha256,
                source_device=source_dev,
            )
        except DiskSpaceError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise HTTPException(status_code=507, detail=f"Disk full on Cart NVMe: {exc}") from exc
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/ds/upload", dependencies=deps.pairing_preflight_only)
    async def upload_ds_log(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
        """Ingest a Driver Station log (.dslog / .dsevents) into the active bundle."""
        await deps.require_paired_client_after_body(request)

        class _DsUploadTooLarge(Exception):
            pass

        max_ds_bytes = _app_attr("MAX_DS_LOG_BYTES", DEFAULT_MAX_DS_LOG_BYTES)
        writer_cls = _app_attr("StreamingAtomicWriter", StreamingAtomicWriter)
        time_mod = _app_attr("time", time)

        raw_cl = request.headers.get("content-length")
        if raw_cl is not None:
            try:
                if int(raw_cl) > max_ds_bytes + 65_536:
                    raise HTTPException(
                        status_code=413,
                        detail=f"DS log exceeds maximum allowed size ({max_ds_bytes // (1024 * 1024)} MB).",
                    )
            except ValueError:
                pass

        safe_name = safe_path_segment(
            Path((file.filename or "driverstation.dslog").replace("\\", "/")).name
        )
        if not is_ds_log(safe_name):
            raise HTTPException(
                status_code=400,
                detail="Only .dslog and .dsevents files are accepted.",
            )

        upload_size = file.size if file.size is not None else await asyncio.to_thread(_measure_upload_size, file.file)
        if upload_size is not None and upload_size > max_ds_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"DS log exceeds maximum allowed size ({max_ds_bytes // (1024 * 1024)} MB).",
            )

        try:
            ensure_disk_space(
                ctrl.config.archive_dir,
                needed_bytes=upload_size or 0,
                min_free_bytes=MIN_FREE_LOG_BYTES,
                label="Cart NVMe",
            )
        except DiskSpaceError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc

        client_ip = request.client.host if request.client else "driver-station"
        was_ds = (
            (time_mod.monotonic() - ctrl.state.ds_last_seen_mono) < 20.0
            if ctrl.state.ds_last_seen_mono
            else False
        )
        ctrl.state.mark_ds_seen(client_ip)
        source_id = f"ds:{client_ip}"

        if upload_size is not None and await ctrl.ledger.is_ingested(
            source_id, safe_name, upload_size
        ):
            if not was_ds:
                await ctrl.state.notify(force=True)
            return {
                "status": "duplicate",
                "deduplicated": True,
                "bundle_id": None,
                "filename": safe_name,
                "size_bytes": upload_size,
            }

        captured_at, _ = extract_capture_timestamp(safe_name)
        if captured_at is None:
            captured_at = utc_now()

        try:
            async with ctrl.state.session_lock:
                active_lbl = ctrl.state.active_match_label
                has_staged = ctrl.state.has_unresolved_staged_files()
                stage_reason: str | None = None
                if active_lbl is None:
                    stage_reason = "No Active Match set"
                elif has_staged:
                    stage_reason = "Pending match triage"
                else:
                    bdir, manifest = ctrl.state.ensure_active_match_bundle()
                    now_utc = utc_now()
                    old_ds = any(
                        f.category == "ds_log"
                        and (now_utc - (f.ingested_at if f.ingested_at.tzinfo else f.ingested_at.replace(tzinfo=timezone.utc)))
                        > timedelta(minutes=5)
                        for f in manifest.files
                    )
                    if old_ds:
                        stage_reason = f"{active_lbl} already has DS log — verify match"

                if stage_reason is not None:
                    bdir, manifest = ctrl.state.ensure_staging_bundle()
                    decision = SortDecision(
                        target_kind="staged",
                        event_code=manifest.event_code,
                        season_year=manifest.season_year,
                        display_name=manifest.display_name,
                        event_dir=manifest.event_dir,
                        match_dir=manifest.match_dir,
                        bundle_id=manifest.bundle_id,
                        confidence="needs_review",
                        reason=stage_reason,
                    )
                else:
                    bdir, manifest = ctrl.state.ensure_active_match_bundle()
                    decision = SortDecision(
                        target_kind="match",
                        event_code=manifest.event_code,
                        season_year=manifest.season_year,
                        match_type=manifest.match_type,
                        match_number=manifest.match_number,
                        display_name=manifest.display_name,
                        event_dir=manifest.event_dir,
                        match_dir=manifest.match_dir,
                        bundle_id=manifest.bundle_id,
                        confidence="verified",
                        reason=f"Active match ({active_lbl})",
                    )
        except DiskSpaceError as exc:
            ctrl.state.invalidate_disk_usage_cache()
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                ctrl.state.invalidate_disk_usage_cache()
                raise HTTPException(status_code=507, detail=f"Disk full on Cart NVMe: {exc}") from exc
            raise
        rel_path = f"driverstation/{safe_name}"
        dest = safe_join(bdir, rel_path)

        def _copy_and_hash_sync() -> tuple[int, str]:
            total_written = 0
            try:
                file.file.seek(0)
            except Exception:
                pass
            with writer_cls(dest) as writer:
                while True:
                    chunk = file.file.read(256 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_ds_bytes:
                        raise _DsUploadTooLarge(
                            f"DS log exceeds maximum allowed size ({max_ds_bytes // (1024 * 1024)} MB)."
                        )
                    writer.write(chunk)
            return writer.bytes_written, writer.sha256

        try:
            bytes_written, sha256 = await asyncio.to_thread(_copy_and_hash_sync)
        except _DsUploadTooLarge as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except DiskSpaceError as exc:
            ctrl.state.invalidate_disk_usage_cache()
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                ctrl.state.invalidate_disk_usage_cache()
                raise HTTPException(status_code=507, detail=f"Disk full on Cart NVMe: {exc}") from exc
            raise

        entry = BundleFileEntry(
            relative_path=rel_path,
            category="ds_log",
            source_device=f"ds-{client_ip}",
            original_filename=safe_name,
            size_bytes=bytes_written,
            sha256=sha256,
            ingested_at=utc_now(),
            captured_at=captured_at,
            sort_confidence=decision.confidence,
            sort_reason=decision.reason,
            suggested_match_label=decision.suggested_match_label,
            suggested_event_code=decision.suggested_event_code,
        )
        try:
            await asyncio.to_thread(ctrl.store.record_file, bdir, entry)
        except DiskSpaceError as exc:
            dest.unlink(missing_ok=True)
            ctrl.state.invalidate_disk_usage_cache()
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                dest.unlink(missing_ok=True)
                ctrl.state.invalidate_disk_usage_cache()
                raise HTTPException(status_code=507, detail=f"Disk full on Cart NVMe: {exc}") from exc
            raise
        await ctrl.ledger.mark_ingested(
            source_id=source_id,
            original_name=safe_name,
            size_bytes=bytes_written,
            mtime_epoch=time_mod.time(),
            sha256=sha256,
            bundle_id=manifest.bundle_id,
            relative_path=rel_path,
        )
        ctrl.state.ds_logs_ingested += 1
        ctrl.state.shuttle_sync_event.set()
        logger.info(
            "Ingested DS log %s (%.1f KB) from %s -> %s",
            safe_name,
            bytes_written / 1024,
            client_ip,
            manifest.bundle_id,
        )
        await ctrl.state.notify(force=True)
        return {
            "bundle_id": manifest.bundle_id,
            "display_name": manifest.display_name,
            "file": entry.model_dump(mode="json"),
        }

    @router.post("/api/debrief/heartbeat", dependencies=deps.paired_client_only)
    async def debrief_heartbeat(request: Request, body: DebriefHeartbeatRequest) -> dict[str, Any]:
        """Receive live sync status from a cart-docked flight crew debrief tablet."""
        client_ip = request.client.host if request.client else None
        valid_status = body.status if body.status in ("idle", "syncing", "ready", "error", "unplugged") else "idle"
        now_mono = _app_attr("time", time).monotonic()
        prev_dev = ctrl.state.debrief_devices.get(body.device_id)
        prev_seen = ctrl.state.debrief_last_seen_mono.get(body.device_id, 0.0)
        was_online = (now_mono - prev_seen) < DEBRIEF_ONLINE_TTL_SECONDS if prev_seen else False
        prev_status = prev_dev.status if prev_dev is not None else None
        dev = ctrl.state.update_debrief_device(
            device_id=body.device_id,
            label=body.label or body.device_id,
            ip=client_ip,
            status=valid_status,  # type: ignore[arg-type]
            synced_bundle_id=body.synced_bundle_id,
            synced_display_name=body.synced_display_name,
            progress_pct=body.progress_pct,
            files_synced=body.files_synced,
            detail=body.detail,
            disk_free_bytes=body.disk_free_bytes,
            disk_total_bytes=body.disk_total_bytes,
            evicted_count=body.evicted_count,
            agent_version=body.agent_version,
        )
        await ctrl.state.notify(force=(not was_online or prev_status != dev.status))
        return dev.model_dump(mode="json")

    @router.post("/api/debrief/ack", dependencies=deps.paired_client_only)
    async def debrief_ack(request: Request, body: DebriefAckRequest) -> dict[str, Any]:
        """Mark a debrief tablet ready to unplug once it finishes pulling a match bundle."""
        client_ip = request.client.host if request.client else None
        found = ctrl.store.get_bundle(body.bundle_id)
        display_name = found[1].display_name if found else body.bundle_id
        if (
            found is not None
            and found[1].season_year is not None
            and found[1].season_year >= 2023
            and found[1].match_type == "E"
            and found[1].match_number is not None
            and 14 <= found[1].match_number <= 16
        ):
            formatted_name = f"F{found[1].match_number - 13}"
        else:
            formatted_name = display_name
        if found is not None:
            ctrl.store.update_sync_state(body.bundle_id, debrief_devices="complete")
        dev = ctrl.state.update_debrief_device(
            device_id=body.device_id,
            label=body.label or body.device_id,
            ip=client_ip,
            status="ready",
            synced_bundle_id=body.bundle_id,
            synced_display_name=display_name,
            progress_pct=100.0,
            files_synced=body.files_synced,
            detail=body.detail.strip() or f"{formatted_name} synced · Ready to grab",
            disk_free_bytes=body.disk_free_bytes,
            disk_total_bytes=body.disk_total_bytes,
            evicted_count=body.evicted_count,
            agent_version=body.agent_version,
        )
        logger.info("Debrief device '%s' (%s) ready for %s", dev.label, client_ip, body.bundle_id)
        await ctrl.state.notify(force=True)
        return dev.model_dump(mode="json")

    return router
