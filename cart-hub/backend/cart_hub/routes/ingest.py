"""Robot log, field media, Driver Station upload, and debrief tablet ingest routes."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from frc_match_core import (
    ActiveEventState,
    BundleFileEntry,
    SortDecision,
    StreamingAtomicWriter,
    UnsafePathError,
    extract_capture_timestamp,
    extract_test_windows,
    inspect_wpilog,
    is_ds_log,
    is_wpilog_filename,
    normalize_event_name,
    parse_ds_wpilog_filename,
    parse_wpilog_filename,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import (
    _SPECIAL_EVENT_DIRS,
    MIN_FREE_LOG_BYTES,
    DiskSpaceError,
    _replace_with_retry,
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
    DsHeartbeatRequest,
)
from ..state import DEBRIEF_ONLINE_TTL_SECONDS, STAGING_BUNDLE_ID, ActiveMatchSession
from ..workers.media_worker import PUSH_VIDEO_EXTENSIONS
from . import CartAuthDeps

if TYPE_CHECKING:
    from ..app import CartHubController

logger = logging.getLogger(__name__)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_batch_remaining(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        val = int(raw.strip())
    except ValueError:
        return None
    return val if 0 <= val <= 10_000 else None


def _extract_staged_fms_label(entry: BundleFileEntry) -> str | None:
    if entry.fms_match_label:
        cleaned = entry.fms_match_label.strip().upper()
        if cleaned:
            return cleaned
    if entry.category == "ds_log":
        parsed_ds = parse_ds_wpilog_filename(entry.original_filename)
        if parsed_ds is not None and parsed_ds.is_fms and parsed_ds.match_id:
            return parsed_ds.match_id
    elif entry.category == "robot_log":
        parsed = parse_wpilog_filename(entry.original_filename)
        if parsed is not None and parsed.is_fms and parsed.match_id:
            return parsed.match_id
    return None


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

    @router.post("/api/ds/heartbeat", dependencies=deps.paired_client_only)
    async def ds_heartbeat(request: Request, body: DsHeartbeatRequest) -> dict[str, Any]:
        """Receive live sync status from the Driver Station log pusher."""
        client_ip = request.client.host if request.client else "driver-station"
        time_mod = _app_attr("time", time)
        now_mono = time_mod.monotonic()
        was_online = (
            (now_mono - ctrl.state.ds_last_seen_mono) < 20.0
            if ctrl.state.ds_last_seen_mono
            else False
        )
        prev_status = ctrl.state.ds_status
        prev_pending = ctrl.state.ds_pending_files
        prev_batch = ctrl.state.ds_batch_in_progress
        prev_latest = ctrl.state.ds_latest_fms_match
        result = ctrl.state.update_ds_heartbeat(
            client_ip=client_ip,
            status=body.status,
            pending_files=body.pending_files,
            latest_fms_match=body.latest_fms_match,
            batch_in_progress=body.batch_in_progress,
        )
        changed = (
            not was_online
            or prev_status != ctrl.state.ds_status
            or prev_pending != ctrl.state.ds_pending_files
            or prev_batch != ctrl.state.ds_batch_in_progress
            or prev_latest != ctrl.state.ds_latest_fms_match
        )
        await ctrl.state.notify(force=changed)
        return result

    @router.post("/api/ds/upload", dependencies=deps.pairing_preflight_only)
    async def upload_ds_log(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
        """Ingest a Driver Station log (.wpilog, .wpilogxz, .dslog, .dsevents)."""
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
                detail="Only .wpilog, .wpilogxz, .dslog, and .dsevents files are accepted.",
            )

        upload_size = (
            file.size
            if file.size is not None
            else await asyncio.to_thread(_measure_upload_size, file.file)
        )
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
        batch_remaining = _parse_batch_remaining(request.headers.get("x-team118-batch-remaining"))
        ctrl.state.mark_ds_seen(client_ip)
        source_id = f"ds:{client_ip}"

        def _apply_batch_remaining() -> bool:
            if batch_remaining is None:
                return False
            prev_batch = ctrl.state.ds_batch_in_progress
            prev_pending = ctrl.state.ds_pending_files
            ctrl.state.ds_batch_in_progress = batch_remaining > 0
            ctrl.state.ds_pending_files = batch_remaining
            return (
                prev_batch != ctrl.state.ds_batch_in_progress
                or prev_pending != ctrl.state.ds_pending_files
            )

        if upload_size is not None and await ctrl.ledger.is_ingested(
            source_id, safe_name, upload_size
        ):
            batch_changed = _apply_batch_remaining()
            if not was_ds or batch_changed:
                await ctrl.state.notify(force=True)
            return {
                "status": "duplicate",
                "deduplicated": True,
                "bundle_id": None,
                "filename": safe_name,
                "size_bytes": upload_size,
            }

        def _copy_and_hash_sync(target_dest: Path) -> tuple[int, str]:
            total_written = 0
            try:
                file.file.seek(0)
            except Exception:
                pass
            with writer_cls(target_dest) as writer:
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

        tmp_dir = ctrl.config.archive_dir / ".ds_tmp"
        temp_path = tmp_dir / f"{uuid.uuid4().hex}_{safe_name}"
        should_record_arrival = False
        swept_moved_pairs: list[tuple[str, str]] = []
        swept_target_bundle_id: str | None = None
        swept_manifest_files: list[BundleFileEntry] = []

        try:
            try:
                bytes_written, sha256 = await asyncio.to_thread(_copy_and_hash_sync, temp_path)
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

            if upload_size is None and await ctrl.ledger.is_ingested(
                source_id, safe_name, bytes_written
            ):
                batch_changed = _apply_batch_remaining()
                if not was_ds or batch_changed:
                    await ctrl.state.notify(force=True)
                return {
                    "status": "duplicate",
                    "deduplicated": True,
                    "bundle_id": None,
                    "filename": safe_name,
                    "size_bytes": bytes_written,
                }

            is_wpilog_ds = is_wpilog_filename(safe_name)
            fms_label: str | None = None
            fms_event_code: str | None = None
            replay_number: int | None = None
            wpilog_segment: int | None = None
            has_disabled_fms: bool | None = None
            insp = None
            is_fms = False
            is_timed = False
            parsed_ds = None

            if is_wpilog_ds:
                parsed_ds = parse_ds_wpilog_filename(safe_name)
                insp = await asyncio.to_thread(inspect_wpilog, temp_path)

                explicit_non_fms = bool(
                    parsed_ds is not None
                    and (
                        parsed_ds.is_timed
                        or (parsed_ds.match_number is not None and not parsed_ds.is_fms)
                    )
                )
                is_timed = bool(parsed_ds is not None and parsed_ds.is_timed)
                is_fms = bool(
                    parsed_ds is not None
                    and parsed_ds.is_fms
                    and parsed_ds.match_type in ("P", "Q", "E")
                    and parsed_ds.match_number is not None
                    and parsed_ds.match_number > 0
                )
                # Corroborate _FMS_ filename against in-log fms_attached flag.
                if is_fms and insp.fms_attached is False:
                    is_fms = False

                if parsed_ds is not None:
                    captured_at = _ensure_utc(parsed_ds.started_at_utc)
                else:
                    extracted_ts, _ = extract_capture_timestamp(safe_name)
                    captured_at = _ensure_utc(extracted_ts) if extracted_ts is not None else utc_now()

                fms_label = (
                    (parsed_ds.match_id or insp.fms_match_label)
                    if (is_fms and parsed_ds is not None)
                    else None
                )
                if fms_label:
                    fms_label = fms_label.strip().upper()
                fms_event_code = parsed_ds.event_code if (is_fms and parsed_ds is not None) else None
                replay_number = (
                    parsed_ds.replay_number
                    if (is_fms and parsed_ds is not None and parsed_ds.replay_number > 0)
                    else None
                )
                wpilog_segment = (
                    parsed_ds.segment_number
                    if (parsed_ds is not None and parsed_ds.segment_number >= 2)
                    else None
                )
                has_disabled_fms = bool(
                    (is_fms and insp.was_enabled is False)
                    or (not explicit_non_fms and insp.has_disabled_fms)
                )
            else:
                extracted_ts, _ = extract_capture_timestamp(safe_name)
                captured_at = _ensure_utc(extracted_ts) if extracted_ts is not None else utc_now()

            rel_path = f"driverstation/{safe_name}"
            pending_active_event: ActiveEventState | None = None
            pending_session: ActiveMatchSession | None = None
            pending_replay_bump: int | None = None
            pending_sweep: list[BundleFileEntry] = []
            pending_sweep_meta: tuple[str, int, Any, int, str, str] | None = None
            should_record_fms_window = False
            created_bundle_id: str | None = None

            try:
                async with ctrl.state.session_lock:
                    now_utc = utc_now()
                    active_lbl = ctrl.state.active_match_label

                    if is_wpilog_ds:
                        assert insp is not None
                        if not is_fms and not has_disabled_fms and insp.was_enabled is False:
                            # Case 1: Non-FMS + 0s enabled -> _UNSORTED (no triage modal).
                            bdir, manifest = ctrl.state.ensure_unsorted_bundle()
                            decision = SortDecision(
                                target_kind="unsorted",
                                event_code=manifest.event_code,
                                season_year=manifest.season_year,
                                display_name=manifest.display_name,
                                event_dir=manifest.event_dir,
                                match_dir=manifest.match_dir,
                                bundle_id=manifest.bundle_id,
                                confidence="auto",
                                reason="DS idle / disabled only (0s enabled) — parked in Unsorted",
                            )
                        elif not is_fms and not has_disabled_fms and insp.was_enabled is True:
                            # Case 2: Non-FMS + enabled (incl. TIMED) -> nearby Test_* or new Test_* (local only).
                            best_test: tuple[float, Any] | None = None
                            for tm, t_start, t_end in extract_test_windows(ctrl.store.list_bundles()):
                                lo = t_start - timedelta(seconds=180)
                                hi = t_end + timedelta(seconds=240)
                                if lo <= captured_at <= hi:
                                    if t_start <= captured_at <= t_end:
                                        dist = 0.0
                                    elif captured_at < t_start:
                                        dist = (t_start - captured_at).total_seconds()
                                    else:
                                        dist = (captured_at - t_end).total_seconds()
                                    if best_test is None or dist < best_test[0]:
                                        best_test = (dist, tm)
                            if best_test is not None:
                                found_test = ctrl.store.get_bundle(best_test[1].bundle_id)
                                if found_test is not None:
                                    bdir, manifest = found_test
                                else:
                                    bdir, manifest = ctrl.state.ensure_test_run_bundle(
                                        captured_at=captured_at
                                    )
                            else:
                                bdir, manifest = ctrl.state.ensure_test_run_bundle(
                                    captured_at=captured_at
                                )
                            decision = SortDecision(
                                target_kind="test",
                                event_code=manifest.event_code,
                                season_year=manifest.season_year,
                                display_name=manifest.display_name,
                                event_dir=manifest.event_dir,
                                match_dir=manifest.match_dir,
                                bundle_id=manifest.bundle_id,
                                confidence="auto",
                                reason=(
                                    "Timed practice run (local only)"
                                    if is_timed
                                    else "Non-FMS DS run (local only)"
                                ),
                            )
                            should_record_arrival = True
                        elif (
                            is_fms
                            and fms_label
                            and parsed_ds is not None
                            and parsed_ds.match_type is not None
                            and parsed_ds.match_number is not None
                        ):
                            # Case 3: Genuine corroborated FMS log (including 0s bypassed).
                            should_record_fms_window = True
                            if ctrl.state.session.mode == "idle" and active_lbl is None:
                                # Case A: Active Match UNSET -> verify 4 safety gates + staging contents.
                                age_s = (now_utc - captured_at).total_seconds()
                                recency_ok = -600.0 <= age_s <= 1800.0
                                staged_found = ctrl.store.get_bundle(STAGING_BUNDLE_ID)
                                staged_all = list(staged_found[1].files) if staged_found is not None else []
                                if getattr(ctrl.state, "_robot_batch_in_progress", False):
                                    staged_to_check = [
                                        sf for sf in staged_all if sf.sort_reason != "Staging for routing"
                                    ]
                                else:
                                    staged_to_check = staged_all
                                conflicting_fms = {
                                    lbl
                                    for sf in staged_to_check
                                    if (lbl := _extract_staged_fms_label(sf)) is not None
                                    and lbl != fms_label
                                }

                                def _can_auto_sweep(sf: BundleFileEntry) -> bool:
                                    if sf.ingested_at is None:
                                        return False
                                    if (now_utc - _ensure_utc(sf.ingested_at)).total_seconds() > 120.0:
                                        return False
                                    if not (sf.sort_reason or "").startswith("No Active Match set"):
                                        return False
                                    if _extract_staged_fms_label(sf) == fms_label:
                                        return True
                                    if sf.captured_at is None:
                                        return False
                                    sf_cap = _ensure_utc(sf.captured_at)
                                    if sf_cap.year < 2020:
                                        return False
                                    return -180.0 <= (sf_cap - captured_at).total_seconds() <= 360.0

                                sweep_ok = all(_can_auto_sweep(sf) for sf in staged_to_check)
                                if recency_ok and not conflicting_fms and sweep_ok:
                                    if (
                                        ctrl.state.active_event.source in ("pit", "cart")
                                        or ctrl.state._event_manually_set
                                    ):
                                        ev = ctrl.state.active_event.event_code
                                        yr = ctrl.state.active_event.season_year
                                    else:
                                        yr = captured_at.year
                                        ev = ctrl.state.active_event.event_code
                                        if fms_event_code and fms_event_code not in _SPECIAL_EVENT_DIRS:
                                            try:
                                                cand_ev = normalize_event_name(
                                                    fms_event_code, season_year=yr
                                                )
                                                if cand_ev not in _SPECIAL_EVENT_DIRS:
                                                    ev = cand_ev
                                            except UnsafePathError:
                                                pass
                                        if (
                                            ev != ctrl.state.active_event.event_code
                                            or yr != ctrl.state.active_event.season_year
                                        ):
                                            pending_active_event = ActiveEventState(
                                                event_code=ev,
                                                season_year=yr,
                                                updated_at=now_utc,
                                                source="default",
                                            )
                                    event_dir = f"{yr}_{ev}"
                                    bundle_id = f"{event_dir}_{fms_label}"
                                    bundle_existed_before = ctrl.store.get_bundle(bundle_id) is not None
                                    bdir, manifest = ctrl.store.ensure_bundle(
                                        event_code=ev,
                                        season_year=yr,
                                        match_type=parsed_ds.match_type,
                                        match_number=parsed_ds.match_number,
                                        display_name=fms_label,
                                        event_dir=event_dir,
                                        match_dir=fms_label,
                                        bundle_id=bundle_id,
                                        bundle_kind="match",
                                    )
                                    if not bundle_existed_before:
                                        created_bundle_id = manifest.bundle_id
                                    pending_session = ActiveMatchSession(
                                        mode="active",
                                        bundle_id=manifest.bundle_id,
                                        event_code=ev,
                                        season_year=yr,
                                        match_type=parsed_ds.match_type,
                                        match_number=parsed_ds.match_number,
                                        display_name=fms_label,
                                        started_at=now_utc,
                                        provisional_timeout_minutes=ctrl.state.session.provisional_timeout_minutes,
                                        manual_override=False,
                                        source="ds_fms",
                                        replay_number=replay_number,
                                    )
                                    pending_sweep = staged_to_check
                                    pending_sweep_meta = (
                                        ev,
                                        yr,
                                        parsed_ds.match_type,
                                        parsed_ds.match_number,
                                        event_dir,
                                        fms_label,
                                    )
                                    auto_reason = f"Active match set to {fms_label} from DS FMS"
                                    if has_disabled_fms:
                                        auto_reason = f"{auto_reason} — warning: 0s enabled"
                                    decision = SortDecision(
                                        target_kind="match",
                                        event_code=ev,
                                        season_year=yr,
                                        match_type=parsed_ds.match_type,
                                        match_number=parsed_ds.match_number,
                                        display_name=fms_label,
                                        event_dir=event_dir,
                                        match_dir=fms_label,
                                        bundle_id=manifest.bundle_id,
                                        confidence="verified",
                                        reason=auto_reason,
                                    )
                                    should_record_arrival = True
                                else:
                                    if not recency_ok:
                                        st_reason = f"Older DS FMS log ({fms_label}) — confirm match"
                                    elif conflicting_fms:
                                        st_reason = f"DS FMS log says {fms_label} — review staged matches"
                                    elif not sweep_ok:
                                        st_reason = f"DS FMS log says {fms_label} — review staged files"
                                    else:
                                        st_reason = "No Active Match set"
                                    if has_disabled_fms:
                                        st_reason = f"{st_reason} (0s enabled)"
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
                                        reason=st_reason,
                                    )
                            elif active_lbl == fms_label:
                                # Case A2: Matches Active Match -> route directly, bypass old_ds > 5m guard.
                                bdir, manifest = ctrl.state.ensure_active_match_bundle()
                                if replay_number is not None and replay_number > 0:
                                    pending_replay_bump = replay_number
                                match_reason = (
                                    f"Active match ({active_lbl}) — warning: 0s enabled"
                                    if has_disabled_fms
                                    else f"Active match ({active_lbl})"
                                )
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
                                    reason=match_reason,
                                )
                                should_record_arrival = True
                            else:
                                # Case B: Active Match differs (or provisional) -> stage for 1-tap triage.
                                if active_lbl is not None:
                                    st_reason = f"DS FMS log says {fms_label}, Active Match is {active_lbl}"
                                else:
                                    st_reason = f"DS FMS log says {fms_label} — confirm match"
                                if has_disabled_fms:
                                    st_reason = f"{st_reason} (0s enabled)"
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
                                    reason=st_reason,
                                )
                        else:
                            # Fallback: bare disabled-FMS or unknown enabled state -> stage for review.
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
                                reason=(
                                    "FMS match log (0s enabled) — review and assign"
                                    if has_disabled_fms
                                    else "Non-FMS DS log (enabled state unknown) — review match"
                                ),
                            )
                    else:
                        # Legacy .dslog / .dsevents routing (with snapshot-replacement bypass for matching filename).
                        has_staged = ctrl.state.has_unresolved_staged_files()
                        stage_reason: str | None = None
                        if active_lbl is None:
                            stage_reason = "No Active Match set"
                        elif has_staged:
                            stage_reason = "Pending match triage"
                        else:
                            bdir, manifest = ctrl.state.ensure_active_match_bundle()
                            same_name = any(
                                f.category == "ds_log" and f.original_filename == safe_name
                                for f in manifest.files
                            )
                            old_ds = (not same_name) and any(
                                f.category == "ds_log"
                                and (now_utc - _ensure_utc(f.ingested_at)) > timedelta(minutes=5)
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

                    dest = safe_join(bdir, rel_path)
                    existed_before = dest.exists()
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    await asyncio.to_thread(_replace_with_retry, temp_path, dest)

                    entry_kwargs: dict[str, Any] = {
                        "relative_path": rel_path,
                        "category": "ds_log",
                        "source_device": f"ds-{client_ip}",
                        "original_filename": safe_name,
                        "size_bytes": bytes_written,
                        "sha256": sha256,
                        "ingested_at": utc_now(),
                        "captured_at": captured_at,
                        "sort_confidence": decision.confidence,
                        "sort_reason": decision.reason,
                        "suggested_match_label": decision.suggested_match_label,
                        "suggested_event_code": decision.suggested_event_code,
                    }
                    if is_wpilog_ds and insp is not None:
                        entry_kwargs.update(
                            {
                                "fms_event_code": fms_event_code,
                                "fms_match_label": fms_label,
                                "fms_replay_number": replay_number,
                                "wpilog_segment": wpilog_segment,
                                "has_disabled_fms": has_disabled_fms,
                                "wpilog_was_enabled": insp.was_enabled,
                                "wpilog_enabled_seconds": insp.enabled_duration_seconds,
                                "wpilog_had_auto": insp.had_autonomous,
                                "wpilog_had_teleop": insp.had_teleop,
                                "wpilog_duration_seconds": insp.duration_seconds,
                            }
                        )
                    entry = BundleFileEntry(**entry_kwargs)
                    try:
                        await asyncio.to_thread(ctrl.store.record_file, bdir, entry)
                    except BaseException:
                        if not existed_before:
                            dest.unlink(missing_ok=True)
                        if created_bundle_id is not None:
                            cur = ctrl.store.get_bundle(created_bundle_id)
                            if cur is not None and not cur[1].files:
                                ctrl.store.delete_bundle(created_bundle_id)
                        raise

                    # Commit state transitions & staging sweep only after dest replace + record_file succeed.
                    if pending_active_event is not None:
                        ctrl.state.active_event = pending_active_event
                        ctrl.state._save_active_event_to_disk()
                    if pending_session is not None:
                        ctrl.state.session = pending_session
                    if pending_replay_bump is not None and pending_replay_bump > (
                        ctrl.state.session.replay_number or 0
                    ):
                        ctrl.state.session.replay_number = pending_replay_bump
                    if should_record_fms_window and fms_label is not None:
                        ctrl.state.record_ds_fms_window(fms_label, captured_at, replay_number)
                    if pending_sweep and pending_sweep_meta is not None:
                        ev, yr, m_type, m_num, event_dir, sweep_label = pending_sweep_meta
                        non_dup_sweep = [sf for sf in pending_sweep if sf.relative_path != rel_path]
                        if any(sf.relative_path == rel_path for sf in pending_sweep):
                            ctrl.store.delete_file(STAGING_BUNDLE_ID, rel_path)
                            await ctrl.ledger.delete_file_records(STAGING_BUNDLE_ID, rel_path)
                        if non_dup_sweep:
                            _, manifest, swept_moved_pairs = ctrl.store.move_files_batch(
                                STAGING_BUNDLE_ID,
                                [sf.relative_path for sf in non_dup_sweep],
                                target_event_code=ev,
                                target_season_year=yr,
                                target_match_type=m_type,
                                target_match_number=m_num,
                                target_display_name=sweep_label,
                                target_bundle_kind="match",
                                target_event_dir=event_dir,
                                target_match_dir=sweep_label,
                                sort_confidence="auto",
                                sort_reason=f"Active match set to {sweep_label} from DS FMS",
                                include_limelight_siblings=True,
                            )
                            swept_target_bundle_id = manifest.bundle_id
                            swept_manifest_files = list(manifest.files)
                            for s_rel, d_rel in swept_moved_pairs:
                                await ctrl.ledger.move_file_records(
                                    STAGING_BUNDLE_ID, s_rel, manifest.bundle_id, d_rel
                                )
            except DiskSpaceError as exc:
                ctrl.state.invalidate_disk_usage_cache()
                raise HTTPException(status_code=507, detail=str(exc)) from exc
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    ctrl.state.invalidate_disk_usage_cache()
                    raise HTTPException(status_code=507, detail=f"Disk full on Cart NVMe: {exc}") from exc
                raise

            if swept_moved_pairs and swept_target_bundle_id is not None:
                moved_dsts = {dst for _, dst in swept_moved_pairs}
                for moved_entry in swept_manifest_files:
                    if moved_entry.relative_path not in moved_dsts:
                        continue
                    is_ll_avi = (
                        moved_entry.category == "limelight_video"
                        and moved_entry.original_filename.lower().endswith(".avi")
                    )
                    is_field_vid = (
                        moved_entry.category == "field_video"
                        and not moved_entry.source_device.endswith(":ffmpeg")
                    )
                    if is_ll_avi or is_field_vid:
                        await ctrl.transcode_worker.enqueue_bundle_entry(
                            swept_target_bundle_id, moved_entry
                        )

            await ctrl.ledger.mark_ingested(
                source_id=source_id,
                original_name=safe_name,
                size_bytes=bytes_written,
                mtime_epoch=time_mod.time(),
                sha256=sha256,
                bundle_id=manifest.bundle_id,
                relative_path=rel_path,
            )
            _apply_batch_remaining()
            ctrl.state.ds_logs_ingested += 1
            ctrl.state.shuttle_sync_event.set()
            logger.info(
                "Ingested DS log %s (%.1f KB) from %s -> %s",
                safe_name,
                bytes_written / 1024,
                client_ip,
                manifest.bundle_id,
            )
            if should_record_arrival:
                await ctrl.state.record_arrival(
                    manifest=manifest,
                    relative_path=rel_path,
                    filename=safe_name,
                    category="ds_log",
                    sort_confidence=decision.confidence,
                    sort_reason=decision.reason,
                    suggested_match_label=decision.suggested_match_label,
                    captured_at=captured_at,
                )
            else:
                await ctrl.state.notify(force=True)
            return {
                "bundle_id": manifest.bundle_id,
                "display_name": manifest.display_name,
                "file": entry.model_dump(mode="json"),
            }
        finally:
            temp_path.unlink(missing_ok=True)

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
