"""FastAPI server, WebSocket status broadcaster, and HTTP Range sync API for Cart Hub."""

from __future__ import annotations

import argparse
import asyncio
import errno
import hmac
import json
import logging
import mimetypes
import os
import platform
import re
import shutil
import socket
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from frc_match_core import (
    ActiveEventState,
    BundleEditOp,
    BundleFileEntry,
    BundleKind,
    BundleStore,
    DriveApprovalState,
    EventScheduleSnapshot,
    LimelightConfig,
    NodeVersionResponse,
    RestartExecutor,
    SortDecision,
    StreamingAtomicWriter,
    TransferLedger,
    UpdateOfferPayload,
    cleanup_part_files,
    configure_logging,
    extract_capture_timestamp,
    is_ds_log,
    is_newer_version,
    launch_detached_deploy,
    launch_detached_service_restart,
    normalize_event_name,
    normalize_version,
    parse_manual_match_label,
    parse_semver,
    read_ota_log_tail,
    read_ota_progress,
    tail_log_file,
    validate_cart_config_overrides,
    verify_release_signature,
)
from frc_match_core.http_security import (
    PAIRING_BODY_SHA256_HEADER,
    PAIRING_CHALLENGE_HEADER,
    PAIRING_NONCE_HEADER,
    PAIRING_RESPONSE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    PairingBodyDigestMiddleware,
    PairingNonceStore,
    RequestGuardMiddleware,
    build_cart_response_signed_headers,
    compute_cart_challenge_proof,
    compute_cart_response_mac,
    is_loopback_client,
    is_valid_sha256_hex,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import (
    _SPECIAL_EVENT_DIRS,
    MIN_FREE_LOG_BYTES,
    DiskSpaceError,
    UnsafePathError,
    ensure_disk_space,
    safe_join,
    safe_path_segment,
)
from pydantic import BaseModel, field_validator

from .config import CartConfig, load_cart_config, save_cart_config
from .mdns import CartMdnsAdvertiser
from .state import (
    DEBRIEF_ONLINE_TTL_SECONDS,
    STAGING_BUNDLE_ID,
    CartRuntimeState,
)
from .workers.limelight_worker import LimelightWorker
from .workers.media_worker import PUSH_VIDEO_EXTENSIONS, MediaIngestAdapter, MediaIngestWorker
from .workers.robot_worker import RobotLogAdapter, RobotLogWorker
from .workers.shuttle_worker import ShuttleMirrorWorker
from .workers.transcode_worker import CartTranscodeWorker, TranscodeExecutor

logger = logging.getLogger(__name__)
MAX_OTA_PACKAGE_BYTES = 512 * 1024 * 1024
MAX_DS_LOG_BYTES = 128 * 1024 * 1024
MAX_MEDIA_PUSH_BYTES = 8 * 1024 * 1024 * 1024


PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY = "team118.pairing_preflight_body_sha256"
_STREAMING_UPLOAD_PATHS = frozenset({"/api/ds/upload", "/api/media/push", "/api/update/apply"})


class _UploadBodyTooLarge(Exception):
    pass


async def _send_json_error(send: Any, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class DsUploadSizeLimitMiddleware:
    """Enforce upload size limits for POST /api/ds/upload, /api/media/push, and /api/update/apply."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("method", "").upper() == "POST":
            path = scope.get("path")
            limit: int | None = None
            label = "Upload"
            if path == "/api/ds/upload":
                limit = MAX_DS_LOG_BYTES + 65_536
                label = f"DS log exceeds maximum allowed size ({MAX_DS_LOG_BYTES // (1024 * 1024)} MB)."
            elif path == "/api/media/push":
                limit = MAX_MEDIA_PUSH_BYTES + 1_048_576
                label = f"Field video exceeds maximum allowed size ({MAX_MEDIA_PUSH_BYTES // (1024 * 1024 * 1024)} GB)."
            elif path == "/api/update/apply":
                limit = MAX_OTA_PACKAGE_BYTES + 1_048_576
                label = f"Release package exceeds maximum allowed size ({MAX_OTA_PACKAGE_BYTES // (1024 * 1024)} MB)."
            if limit is not None:
                parsed_lengths: list[int] = []
                for key, val in scope.get("headers", []):
                    if key.lower() == b"content-length":
                        raw_text = val.decode("latin-1").strip()
                        if not raw_text or not raw_text.isascii() or not raw_text.isdigit():
                            await _send_json_error(send, 400, "Invalid Content-Length header.")
                            return
                        content_length = int(raw_text)
                        if content_length < 0:
                            await _send_json_error(send, 400, "Invalid Content-Length header.")
                            return
                        parsed_lengths.append(content_length)
                if len(set(parsed_lengths)) > 1:
                    await _send_json_error(send, 400, "Conflicting Content-Length headers.")
                    return
                if any(length > limit for length in parsed_lengths):
                    await _send_json_error(send, 413, label)
                    return

                received_bytes = 0
                body_too_large_msg: str | None = None
                response_started = False
                sent_too_large = False

                async def limited_receive() -> Any:
                    nonlocal received_bytes, body_too_large_msg
                    message = await receive()
                    if message.get("type") == "http.request":
                        received_bytes += len(message.get("body", b""))
                        if received_bytes > limit:
                            body_too_large_msg = label
                            raise _UploadBodyTooLarge(label)
                    return message

                async def tracked_send(message: Any) -> None:
                    nonlocal response_started, sent_too_large
                    if body_too_large_msg is not None:
                        if not response_started and not sent_too_large:
                            sent_too_large = True
                            response_started = True
                            await _send_json_error(send, 413, body_too_large_msg)
                        return
                    if message.get("type") == "http.response.start":
                        response_started = True
                    await send(message)

                try:
                    await self.app(scope, limited_receive, tracked_send)
                except _UploadBodyTooLarge as exc:
                    if not response_started and not sent_too_large:
                        sent_too_large = True
                        response_started = True
                        await _send_json_error(send, 413, str(exc))
                        return
                    if not sent_too_large:
                        raise
                return
        await self.app(scope, receive, send)


class StreamingPairingPreflightMiddleware:
    """Verify pairing signature and burn the nonce before streaming upload bodies are read."""

    def __init__(
        self,
        app: Any,
        *,
        get_pairing_token: Callable[[], str],
        pairing_nonces: PairingNonceStore,
    ) -> None:
        self.app = app
        self._get_pairing_token = get_pairing_token
        self._pairing_nonces = pairing_nonces

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            scope.get("type") != "http"
            or scope.get("method", "").upper() != "POST"
            or scope.get("path") not in _STREAMING_UPLOAD_PATHS
        ):
            await self.app(scope, receive, send)
            return
        token = (self._get_pairing_token() or "").strip()
        if not token:
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        nonce = headers.get(PAIRING_NONCE_HEADER.lower())
        signature = headers.get(PAIRING_SIGNATURE_HEADER.lower())
        challenge = headers.get(PAIRING_CHALLENGE_HEADER.lower(), "")
        declared_sha = (headers.get(PAIRING_BODY_SHA256_HEADER.lower()) or "").strip().lower()
        method = scope.get("method", "POST")
        path = scope.get("path", "")
        query = scope.get("query_string", b"").decode("latin-1")
        if not is_valid_sha256_hex(declared_sha) or not self._pairing_nonces.verify_request(
            token,
            nonce,
            signature,
            method,
            path,
            query,
            body_sha256=declared_sha,
            challenge=challenge,
        ):
            await _send_json_error(send, 403, "Pairing signature required")
            return
        scope[PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY] = declared_sha
        await self.app(scope, receive, send)


def _measure_upload_size(file_obj: Any) -> int | None:
    try:
        pos = file_obj.tell()
        file_obj.seek(0, os.SEEK_END)
        size = int(file_obj.tell())
        file_obj.seek(pos)
        return size
    except Exception:
        return None


class WebSocketHub:
    """Tracks connected touchscreen/DS WebSocket clients and broadcasts state JSON."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        text = json.dumps(payload)

        async def _send(ws: WebSocket) -> WebSocket | None:
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=1.0)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send(ws) for ws in clients))
        stale = [ws for ws in results if ws is not None]
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


def _check_event_code(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return normalize_event_name(value)
    except UnsafePathError as exc:
        raise ValueError("Event name must be 1-24 letters, digits, hyphens, or underscores") from exc


class SetMatchRequest(BaseModel):
    match_label: str
    event_code: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class SetEventRequest(BaseModel):
    event_code: str
    season_year: int | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class ReassignBundleRequest(BaseModel):
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    custom_label: str | None = None
    target_bundle_id: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class MoveFileRequest(BaseModel):
    relative_path: str
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    target_bundle_id: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class MoveFilesBatchRequest(BaseModel):
    relative_paths: list[str]
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    target_bundle_id: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class AssignStagedRequest(BaseModel):
    relative_paths: list[str]
    target_mode: Literal["active", "match", "test", "unsorted"]
    match_label: str | None = None
    event_code: str | None = None
    switch_active_match: bool = False
    also_move_recent_from_bundle_id: str | None = None
    also_move_recent_paths: list[str] | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class ConfirmBundleRequest(BaseModel):
    drive_approval: DriveApprovalState | None = None


class DownloadPathsRequest(BaseModel):
    remote_paths: list[str]


class TranscodeRequest(BaseModel):
    relative_path: str


class DownloadClipsRequest(BaseModel):
    clip_ids: list[str]


class DebriefHeartbeatRequest(BaseModel):
    device_id: str
    label: str = ""
    status: str = "idle"
    synced_bundle_id: str | None = None
    synced_display_name: str | None = None
    progress_pct: float = 0.0
    files_synced: int = 0
    detail: str = ""
    disk_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    evicted_count: int = 0
    agent_version: str | None = None


class DebriefAckRequest(BaseModel):
    device_id: str
    label: str = ""
    bundle_id: str
    files_synced: int = 0
    disk_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    evicted_count: int = 0
    agent_version: str | None = None


class ConfigUpdateRequest(BaseModel):
    team_number: int | None = None
    default_event_code: str | None = None
    roborio_host: str | None = None
    roborio_port: int | None = None
    limelights: list[LimelightConfig] | None = None
    auto_pull_fms_logs: bool | None = None
    auto_pull_non_fms_logs: bool | None = None
    auto_pull_hoot_logs: bool | None = None
    auto_pull_limelights: bool | None = None
    auto_pull_media: bool | None = None
    audio_chimes: bool | None = None
    ffmpeg_enabled: bool | None = None
    video_encoder: Literal["auto", "software", "qsv", "mf"] | None = None

    _event_code_ok = field_validator("default_event_code")(_check_event_code)

    @field_validator("limelights")
    @classmethod
    def _limelight_names_ok(cls, value: list[LimelightConfig] | None) -> list[LimelightConfig] | None:
        for ll in value or []:
            try:
                safe_path_segment(ll.name)
            except UnsafePathError as exc:
                raise ValueError(f"Invalid Limelight name: {ll.name!r}") from exc
        return value


DeployExecutor = Callable[..., Path]


class CartHubController:
    """Bundles state, store, ledger, workers, and mDNS lifecycle."""

    def __init__(
        self,
        config: CartConfig,
        *,
        config_path: Path | None = None,
        robot_adapter: RobotLogAdapter | None = None,
        media_adapters: list[MediaIngestAdapter] | None = None,
        deploy_executor: DeployExecutor | None = None,
        transcode_executor: TranscodeExecutor | None = None,
        restart_executor: RestartExecutor | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.deploy_executor = deploy_executor
        self.restart_executor = restart_executor or (
            lambda role, root: launch_detached_service_restart(
                role, root, data_root=self.config.data_root_dir
            )
        )
        self.store = BundleStore(config.archive_dir)
        self.ledger = TransferLedger(config.ledger_db_path)
        self.state = CartRuntimeState(config, self.store, self.ledger, config_path=config_path)
        self.ws_hub = WebSocketHub()
        self.state.set_broadcast_callback(self.ws_hub.broadcast)

        self.transcode_worker = CartTranscodeWorker(
            self.state, transcode_executor=transcode_executor
        )
        self.robot_worker = RobotLogWorker(self.state, adapter=robot_adapter)
        self.limelight_worker = LimelightWorker(
            self.state, on_video_ingested=self.transcode_worker.enqueue_bundle_entry
        )
        self.media_worker = MediaIngestWorker(
            self.state,
            adapters=media_adapters,
            on_video_ingested=self.transcode_worker.enqueue_bundle_entry,
        )
        self.shuttle_worker = ShuttleMirrorWorker(self.state)
        self.mdns = CartMdnsAdvertiser(
            config.team_number,
            config.http_port,
        )
        self._tasks: list[asyncio.Task[Any]] = []
        self._ad_hoc_tasks: set[asyncio.Task[Any]] = set()
        self._initialized = False

    async def initialize(self) -> None:
        if self._initialized:
            return
        cleanup_part_files(self.config.archive_dir)
        self.store.prune_empty_bundles()
        self.state.recover_interrupted_staging_files()
        await self.ledger.init()
        self._initialized = True

    async def start_background_workers(self) -> None:
        await self.initialize()
        if not self._tasks:
            self._tasks = [
                asyncio.create_task(self.robot_worker.run(), name="robot_worker"),
                asyncio.create_task(self.limelight_worker.run(), name="limelight_worker"),
                asyncio.create_task(self.media_worker.run(), name="media_worker"),
                asyncio.create_task(self.shuttle_worker.run(), name="shuttle_worker"),
                asyncio.create_task(self.transcode_worker.run(), name="transcode_worker"),
            ]
        if self.config.enable_mdns:
            await self.mdns.start()
            # Registration can fail transiently (startup race for port 5353, an adapter added
            # after boot, ...). Without a retry the cart silently stays invisible to the Pit
            # for the whole session, so keep trying until it sticks.
            if not self.mdns.registered:
                self._tasks.append(asyncio.create_task(self._mdns_watchdog(), name="mdns_watchdog"))
        self._tasks.append(asyncio.create_task(self._status_expiry_loop(), name="status_expiry_loop"))

    async def _mdns_watchdog(self) -> None:
        """Retry mDNS registration until it succeeds (checked every 10s)."""
        while not self.mdns.registered:
            await asyncio.sleep(10)
            if self.mdns.registered:
                return
            logger.info("Retrying mDNS registration (previous error: %s)", self.mdns.last_error or "none")
            try:
                await self.mdns.stop()
            except Exception:
                pass
            await self.mdns.start()

    async def _status_expiry_loop(self) -> None:
        """Broadcast live status immediately when Pit, DS, or tablet TTLs expire."""
        def _snapshot_online() -> tuple[bool, bool, dict[str, bool]]:
            now_mono = time.monotonic()
            pit_on = (now_mono - self.state.pit_last_seen_mono) < 20.0 if self.state.pit_last_seen_mono else False
            ds_on = (now_mono - self.state.ds_last_seen_mono) < 20.0 if self.state.ds_last_seen_mono else False
            debrief_on = {
                dev_id: (
                    (now_mono - self.state.debrief_last_seen_mono.get(dev_id, 0.0)) < DEBRIEF_ONLINE_TTL_SECONDS
                    if self.state.debrief_last_seen_mono.get(dev_id, 0.0)
                    else False
                )
                for dev_id in self.state.debrief_devices
            }
            return pit_on, ds_on, debrief_on

        prev = _snapshot_online()
        while True:
            await asyncio.sleep(1.5)
            curr = _snapshot_online()
            if curr != prev:
                prev = curr
                await self.state.notify(force=True)

    async def stop_background_workers(self) -> None:
        self.robot_worker.stop()
        self.limelight_worker.stop()
        self.media_worker.stop()
        self.shuttle_worker.stop()
        self.transcode_worker.stop()
        for task in self._tasks:
            task.cancel()
        for task in list(self._ad_hoc_tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
        if self._ad_hoc_tasks:
            await asyncio.gather(*list(self._ad_hoc_tasks), return_exceptions=True)
            self._ad_hoc_tasks.clear()
        await self.mdns.stop()


def _parse_byte_range(range_header: str, file_size: int) -> tuple[int, int]:
    """Parse HTTP `Range: bytes=start-end` header."""
    if not range_header.startswith("bytes="):
        raise ValueError("Unsupported range unit")
    spec = range_header[len("bytes=") :].split(",")[0].strip()
    start_s, end_s = spec.split("-", 1)
    if start_s == "":
        length = int(end_s)
        start = max(0, file_size - length)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
    if start < 0 or end < start or start >= file_size:
        raise ValueError("Requested range not satisfiable")
    end = min(end, file_size - 1)
    return start, end


def _resolve_frontend_dist(config: CartConfig) -> Path | None:
    if config.frontend_dist_dir:
        candidate = Path(config.frontend_dist_dir)
        if (candidate / "index.html").is_file():
            return candidate
    repo_default = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if (repo_default / "index.html").is_file():
        return repo_default
    return None


def create_app(
    config: CartConfig | None = None,
    *,
    config_path: Path | None = None,
    start_workers: bool = True,
    controller: CartHubController | None = None,
) -> FastAPI:
    """Build the Cart Hub FastAPI application."""
    cfg = config or CartConfig()
    ctrl = controller or CartHubController(cfg, config_path=config_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if start_workers:
            await ctrl.start_background_workers()
        else:
            await ctrl.initialize()
        try:
            yield
        finally:
            if start_workers:
                await ctrl.stop_background_workers()
            await ctrl.state.cancel_pending_notify()
            await ctrl.ledger.close()

    app = FastAPI(title="Team 118 MARS Cart Hub API", version=ctrl.state.app_version, lifespan=lifespan)
    app.state.controller = ctrl

    @app.exception_handler(UnsafePathError)
    async def _unsafe_path(_: Request, exc: UnsafePathError) -> JSONResponse:
        logger.warning("Rejected unsafe path: %s", exc)
        return JSONResponse({"detail": "Invalid name or path"}, status_code=400)

    pairing_nonces = PairingNonceStore()
    app.state.pairing_nonces = pairing_nonces

    # No CORS: the touchscreen UI and DS page are same-origin. Block cross-site browser requests
    # and DNS-rebinding hosts; Pit/DS/tablet clients send no Origin and are unaffected.
    # Starlette runs middleware in LIFO order: RequestGuard -> DsUploadSizeLimit ->
    # StreamingPairingPreflight -> PairingBodyDigest -> router.
    app.add_middleware(PairingBodyDigestMiddleware)
    app.add_middleware(
        StreamingPairingPreflightMiddleware,
        get_pairing_token=lambda: ctrl.config.pairing_token,
        pairing_nonces=pairing_nonces,
    )
    app.add_middleware(DsUploadSizeLimitMiddleware)
    app.add_middleware(RequestGuardMiddleware, allowed_hosts=ctrl.config.allowed_hosts)

    def require_kiosk(request: Request) -> None:
        """Touchscreen-only actions: the kiosk browser runs on the Cart itself (loopback)."""
        client = request.client.host if request.client else None
        if not is_loopback_client(client, ctrl.config.control_allowed_ips):
            raise HTTPException(status_code=403, detail="Only available on the Cart touchscreen")

    async def require_paired_pit(request: Request) -> None:
        """When pairing_token is configured, require a client signature over a single-use Cart nonce
        covering the method, path, query and body."""
        if not ctrl.config.pairing_token.strip():
            return
        digest = request.scope.get(PairingBodyDigestMiddleware.SCOPE_KEY)
        if digest is None:
            raise HTTPException(status_code=403, detail="Pairing signature required")
        if not digest.complete:
            await request.body()  # endpoints without body params haven't read it yet
        if not pairing_nonces.verify_request(
            ctrl.config.pairing_token,
            request.headers.get(PAIRING_NONCE_HEADER),
            request.headers.get(PAIRING_SIGNATURE_HEADER),
            request.method,
            request.scope["path"],
            request.scope.get("query_string", b"").decode("latin-1"),
            digest.hexdigest(),
            request.headers.get(PAIRING_CHALLENGE_HEADER, ""),
        ):
            raise HTTPException(status_code=403, detail="Pairing signature required")

    require_paired_client = require_paired_pit

    async def require_pairing_preflight(request: Request) -> None:
        """Fail closed unless StreamingPairingPreflightMiddleware verified the request and digest tracking is active.

        Does not read the request body; the endpoint must call
        ``await require_paired_client_after_body(request)`` after FastAPI finishes parsing/draining it.
        """
        if not ctrl.config.pairing_token.strip():
            return
        if (
            not request.scope.get(PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY)
            or request.scope.get(PairingBodyDigestMiddleware.SCOPE_KEY) is None
        ):
            raise HTTPException(status_code=403, detail="Pairing signature required")

    async def require_paired_client_after_body(request: Request) -> None:
        """Verify the streamed body SHA-256 matches the preflight-verified declared digest."""
        if not ctrl.config.pairing_token.strip():
            return
        declared_sha = request.scope.get(PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY)
        digest = request.scope.get(PairingBodyDigestMiddleware.SCOPE_KEY)
        if not declared_sha or digest is None:
            raise HTTPException(status_code=403, detail="Pairing signature required")
        if not digest.complete:
            async for _ in request.stream():
                pass
        if not hmac.compare_digest(digest.hexdigest(), declared_sha):
            raise HTTPException(status_code=403, detail="Pairing signature required")

    async def require_kiosk_or_paired_pit(request: Request) -> None:
        """Allow the Cart touchscreen (loopback / control_allowed_ips) or a cryptographically paired Pit PC."""
        client = request.client.host if request.client else None
        if is_loopback_client(client, ctrl.config.control_allowed_ips):
            return
        if ctrl.config.pairing_token.strip():
            await require_paired_pit(request)
            return
        raise HTTPException(
            status_code=403,
            detail="Only available on the Cart touchscreen or from a paired Pit PC",
        )

    kiosk_only = [Depends(require_kiosk)]
    paired_pit_only = [Depends(require_paired_pit)]
    paired_client_only = [Depends(require_paired_client)]
    pairing_preflight_only = [Depends(require_pairing_preflight)]

    @app.get("/api/health")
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
            "media_push_supported": True,
        }
        # Answer a Pit challenge so it can tell this Cart from a rogue one without sending the token
        proof = compute_cart_challenge_proof(ctrl.config.pairing_token, challenge or "")
        if proof:
            payload["pairing_proof"] = proof
        return payload

    @app.get("/api/pairing/nonce")
    async def pairing_nonce() -> dict[str, str]:
        """Single-use nonce the Pit signs for its next protected request (stateless; see PairingNonceStore)."""
        return {"nonce": pairing_nonces.issue()}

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

    @app.get("/api/version")
    async def get_version(request: Request, role: str | None = None) -> dict[str, Any]:
        client_host = request.client.host if request.client else None
        is_kiosk = is_loopback_client(client_host, ctrl.config.control_allowed_ips)
        pit_verified = False
        if role == "pit":
            if ctrl.config.pairing_token.strip():
                await require_paired_pit(request)
                pit_verified = True
            if is_kiosk or pit_verified or not ctrl.config.pairing_token.strip():
                ctrl.state.mark_pit_seen(sync_completed=False)
        can_read_logs = is_kiosk or pit_verified
        return await _build_version_payload(include_logs=can_read_logs)

    @app.post("/api/update/notify", dependencies=paired_pit_only)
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

    @app.post("/api/update/request", dependencies=kiosk_only)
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

    @app.post("/api/update/dismiss", dependencies=kiosk_only)
    async def dismiss_update() -> dict[str, Any]:
        ctrl.state.update_dismissed_version = ctrl.state.update_available_version
        await ctrl.state.notify(force=True)
        return {"status": "dismissed", "version": ctrl.state.update_dismissed_version}

    @app.post("/api/update/apply", status_code=202, dependencies=pairing_preflight_only)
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
        await require_paired_client_after_body(request)
        clean_ver = normalize_version(version)
        expected = sha256.strip().split()[0].lower() if sha256.strip() else ""
        if parse_semver(clean_ver) is None or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise HTTPException(status_code=400, detail="A valid version and SHA-256 are required.")
        if not verify_release_signature(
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

        total_written = 0
        try:
            updates_dir.mkdir(parents=True, exist_ok=True)
            with StreamingAtomicWriter(dest_zip) as writer:
                while True:
                    chunk = await package.read(1024 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > MAX_OTA_PACKAGE_BYTES:
                        raise _UploadTooLarge(
                            f"Release package exceeds maximum allowed size ({MAX_OTA_PACKAGE_BYTES // (1024 * 1024)} MB)."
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

    @app.get("/api/update/log", dependencies=kiosk_only)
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

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        snapshot = await ctrl.state.build_live_status()
        return snapshot.model_dump(mode="json")

    @app.websocket("/ws/status")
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

    @app.get("/api/bundles")
    async def list_bundles(
        request: Request,
        role: str | None = None,
        include_unsorted: bool = False,
        include_test_runs: bool = False,
    ) -> Response:
        client_role = role or request.headers.get("x-client-role")
        client_host = request.client.host if request.client else None
        is_kiosk = is_loopback_client(client_host, ctrl.config.control_allowed_ips)
        if client_role == "pit":
            await require_paired_pit(request)
            can_see_unsorted = is_kiosk or bool(ctrl.config.pairing_token.strip())
            now_mono = time.monotonic()
            was_connected = (
                (now_mono - ctrl.state.pit_last_seen_mono) < 20.0
                if ctrl.state.pit_last_seen_mono
                else False
            )
            ctrl.state.mark_pit_seen(sync_completed=False)
            await ctrl.state.notify(force=not was_connected)
        elif client_role == "ds":
            host = request.client.host if request.client else "10.1.18.5"
            now_mono = time.monotonic()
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
            await require_paired_client(request)
            debrief_device_id = (
                request.headers.get("x-debrief-device-id") or request.query_params.get("device_id") or ""
            ).strip()
            if debrief_device_id and debrief_device_id in ctrl.state.debrief_devices:
                now_mono = time.monotonic()
                prev_seen = ctrl.state.debrief_last_seen_mono.get(debrief_device_id, 0.0)
                was_online = (now_mono - prev_seen) < DEBRIEF_ONLINE_TTL_SECONDS if prev_seen else False
                ctrl.state.touch_debrief_seen(debrief_device_id)
                if not was_online:
                    await ctrl.state.notify(force=True)
            can_see_unsorted = False
        elif include_unsorted:
            await require_kiosk_or_paired_pit(request)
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

    @app.get("/api/bundles/{bundle_id}")
    async def get_bundle(bundle_id: str, request: Request) -> dict[str, Any]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        if found[1].bundle_kind in ("staged", "unsorted"):
            await require_kiosk_or_paired_pit(request)
        return found[1].model_dump(mode="json")

    @app.post("/api/bundles/{bundle_id}/ack-pit-sync", dependencies=paired_pit_only)
    async def ack_pit_sync(bundle_id: str) -> dict[str, Any]:
        updated = ctrl.store.update_sync_state(bundle_id, pit_pc="complete")
        if updated is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        ctrl.state.mark_pit_seen(sync_completed=True)
        await ctrl.state.notify(force=True)
        return updated.model_dump(mode="json")

    @app.get("/api/bundles/{bundle_id}/files/{file_path:path}")
    async def download_bundle_file(bundle_id: str, file_path: str, request: Request) -> Response:
        client_role = request.query_params.get("role") or request.headers.get("x-client-role")
        debrief_device_id = (
            request.headers.get("x-debrief-device-id") or request.query_params.get("device_id") or ""
        ).strip()
        pit_verified = False
        pairing_configured = bool(ctrl.config.pairing_token.strip())
        if client_role == "pit":
            if pairing_configured:
                await require_paired_pit(request)
                pit_verified = True
            if pit_verified or not pairing_configured:
                ctrl.state.mark_pit_seen(sync_completed=False)
        elif client_role == "ds":
            host = request.client.host if request.client else "10.1.18.5"
            ctrl.state.mark_ds_seen(host)
        elif client_role == "debrief":
            if pairing_configured:
                await require_paired_client(request)
            if debrief_device_id:
                ctrl.state.touch_debrief_seen(debrief_device_id)

        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Bundle not found")
        bundle_dir, manifest = found
        if manifest.bundle_kind in ("staged", "unsorted") and not pit_verified:
            await require_kiosk_or_paired_pit(request)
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

        def _iter_file(start_pos: int, total_length: int):
            last_seen_tick = time.monotonic()
            with open(target, "rb") as handle:
                handle.seek(start_pos)
                remaining = total_length
                while remaining > 0:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    now_tick = time.monotonic()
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

    @app.post("/api/bundles/{bundle_id}/transcode", dependencies=kiosk_only, status_code=202)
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

    @app.post("/api/session/match", dependencies=kiosk_only)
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

    @app.post("/api/session/new", dependencies=kiosk_only)
    async def new_session() -> dict[str, str]:
        await ctrl.state.start_new_session()
        return {"status": "ok"}

    @app.post("/api/session/event", dependencies=kiosk_only)
    async def set_active_event(body: SetEventRequest) -> dict[str, Any]:
        ev = normalize_event_name(body.event_code, season_year=body.season_year)
        await ctrl.state.set_active_event(ev, season_year=body.season_year, source="cart")
        return ctrl.state.active_event.model_dump(mode="json")

    @app.get("/api/event")
    async def get_active_event() -> dict[str, Any]:
        return ctrl.state.active_event.model_dump(mode="json")

    @app.post("/api/event", dependencies=paired_pit_only)
    async def push_active_event(body: ActiveEventState) -> dict[str, Any]:
        await ctrl.state.apply_pit_active_event(body)
        return ctrl.state.active_event.model_dump(mode="json")

    @app.post("/api/session/override/clear", dependencies=kiosk_only)
    async def clear_manual_override() -> dict[str, str]:
        await ctrl.state.clear_manual_override()
        return {"status": "ok"}

    @app.get("/api/schedule")
    async def get_schedule() -> dict[str, Any]:
        if ctrl.state.schedule is None:
            return EventScheduleSnapshot(
                team_number=ctrl.config.team_number,
                active_event_code=ctrl.state.session.event_code or ctrl.config.default_event_code,
            ).model_dump(mode="json")
        return ctrl.state.schedule.model_dump(mode="json")

    @app.post("/api/schedule", dependencies=paired_pit_only)
    async def set_schedule(body: EventScheduleSnapshot) -> dict[str, str]:
        await ctrl.state.set_schedule_snapshot(body)
        return {"status": "ok"}

    @app.post("/api/arrivals/{arrival_id}/dismiss", dependencies=kiosk_only)
    async def dismiss_arrival(arrival_id: str) -> dict[str, bool]:
        dismissed = await ctrl.state.dismiss_arrival(arrival_id)
        return {"dismissed": dismissed}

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

    @app.post("/api/bundles/{bundle_id}/reassign", dependencies=kiosk_only)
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

    @app.post("/api/bundles/{bundle_id}/move-file", dependencies=kiosk_only)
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

    @app.post("/api/bundles/{bundle_id}/move-files", dependencies=kiosk_only)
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

    @app.get("/api/staging", dependencies=kiosk_only)
    async def get_staging() -> dict[str, Any]:
        runs = ctrl.state.list_staged_runs()
        return {
            "runs": [r.model_dump(mode="json") for r in runs],
            "file_count": sum(len(r.files) for r in runs),
        }

    @app.post("/api/staging/assign", dependencies=kiosk_only)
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

    @app.post("/api/staging/park-remaining", dependencies=kiosk_only)
    async def park_remaining_staged() -> dict[str, int]:
        count = await ctrl.state.park_all_staged_to_unsorted()
        return {"parked": count}

    @app.get("/api/unsorted", dependencies=kiosk_only)
    async def list_unsorted() -> list[dict[str, Any]]:
        return [
            m.model_dump(mode="json")
            for m in ctrl.store.list_bundles()
            if m.files and m.bundle_kind == "unsorted"
        ]

    @app.post("/api/bundles/{bundle_id}/confirm", dependencies=kiosk_only)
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

    @app.delete("/api/bundles/{bundle_id}", dependencies=kiosk_only)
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

    @app.get("/api/edits")
    async def get_edits(
        request: Request,
        role: str | None = None,
        since: str | None = None,
        limit: int | None = None,
    ) -> Response:
        client_role = role or request.headers.get("x-client-role")
        if client_role == "pit":
            await require_kiosk_or_paired_pit(request)
        elif client_role == "debrief":
            await require_paired_client(request)
            debrief_device_id = (
                request.headers.get("x-debrief-device-id") or request.query_params.get("device_id") or ""
            ).strip()
            if debrief_device_id and debrief_device_id in ctrl.state.debrief_devices:
                now_mono = time.monotonic()
                prev_seen = ctrl.state.debrief_last_seen_mono.get(debrief_device_id, 0.0)
                was_online = (now_mono - prev_seen) < DEBRIEF_ONLINE_TTL_SECONDS if prev_seen else False
                ctrl.state.touch_debrief_seen(debrief_device_id)
                if not was_online:
                    await ctrl.state.notify(force=True)
        else:
            require_kiosk(request)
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

    @app.post("/api/edits", dependencies=paired_pit_only)
    async def post_edits(ops: list[BundleEditOp]) -> dict[str, int]:
        applied = 0
        for op in ops:
            if await ctrl.state.apply_edit_op(op, record=True):
                applied += 1
        return {"applied": applied}

    @app.get("/api/robot/logs", dependencies=kiosk_only)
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

    @app.post("/api/robot/download", dependencies=kiosk_only)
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

    @app.get("/api/media/clips", dependencies=kiosk_only)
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

    @app.post("/api/media/download", dependencies=kiosk_only)
    async def download_media_clips(body: DownloadClipsRequest) -> dict[str, int]:
        count = await ctrl.media_worker.sync_once(force_clip_ids=body.clip_ids)
        return {"downloaded": count}

    @app.post("/api/media/upload", dependencies=kiosk_only)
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

    @app.post("/api/media/push", dependencies=pairing_preflight_only)
    async def push_media_clip(
        request: Request,
        file: UploadFile = File(...),
        metadata: str | None = Form(default=None),
        expected_sha256: str | None = Form(default=None),
        device_id: str | None = Form(default=None),
    ) -> dict[str, Any]:
        """LAN field-recorder ingest endpoint with SHA-256 verification and structured ACK."""
        await require_paired_client_after_body(request)
        safe_name = safe_path_segment(
            Path((file.filename or "field_upload.mp4").replace("\\", "/")).name
        )
        if Path(safe_name).suffix.lower() not in PUSH_VIDEO_EXTENSIONS:
            allowed = ", ".join(sorted(PUSH_VIDEO_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported video file type. Allowed: {allowed}.",
            )

        upload_size = (
            file.size
            if file.size is not None
            else await asyncio.to_thread(_measure_upload_size, file.file)
        )
        if upload_size is not None and upload_size > MAX_MEDIA_PUSH_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Field video exceeds maximum allowed size ({MAX_MEDIA_PUSH_BYTES // (1024 * 1024 * 1024)} GB).",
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
        source_dev = (device_id or "").strip() or str(parsed_meta.get("device_id") or "").strip() or f"field-recorder:{client_ip}"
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

    @app.post("/api/ds/upload", dependencies=pairing_preflight_only)
    async def upload_ds_log(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
        """Ingest a Driver Station log (.dslog / .dsevents) into the active bundle."""
        await require_paired_client_after_body(request)

        class _DsUploadTooLarge(Exception):
            pass

        raw_cl = request.headers.get("content-length")
        if raw_cl is not None:
            try:
                if int(raw_cl) > MAX_DS_LOG_BYTES + 65_536:
                    raise HTTPException(
                        status_code=413,
                        detail=f"DS log exceeds maximum allowed size ({MAX_DS_LOG_BYTES // (1024 * 1024)} MB).",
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
        if upload_size is not None and upload_size > MAX_DS_LOG_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"DS log exceeds maximum allowed size ({MAX_DS_LOG_BYTES // (1024 * 1024)} MB).",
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
            (time.monotonic() - ctrl.state.ds_last_seen_mono) < 20.0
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
            with StreamingAtomicWriter(dest) as writer:
                while True:
                    chunk = file.file.read(256 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > MAX_DS_LOG_BYTES:
                        raise _DsUploadTooLarge(
                            f"DS log exceeds maximum allowed size ({MAX_DS_LOG_BYTES // (1024 * 1024)} MB)."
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
            mtime_epoch=time.time(),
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

    @app.post("/api/debrief/heartbeat", dependencies=paired_client_only)
    async def debrief_heartbeat(request: Request, body: DebriefHeartbeatRequest) -> dict[str, Any]:
        """Receive live sync status from a cart-docked flight crew debrief tablet."""
        client_ip = request.client.host if request.client else None
        valid_status = body.status if body.status in ("idle", "syncing", "ready", "error", "unplugged") else "idle"
        now_mono = time.monotonic()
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

    @app.post("/api/debrief/ack", dependencies=paired_client_only)
    async def debrief_ack(request: Request, body: DebriefAckRequest) -> dict[str, Any]:
        """Mark a debrief tablet ready to unplug once it finishes pulling a match bundle."""
        client_ip = request.client.host if request.client else None
        found = ctrl.store.get_bundle(body.bundle_id)
        display_name = found[1].display_name if found else body.bundle_id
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
            detail=f"{display_name} synced · Ready to grab",
            disk_free_bytes=body.disk_free_bytes,
            disk_total_bytes=body.disk_total_bytes,
            evicted_count=body.evicted_count,
            agent_version=body.agent_version,
        )
        logger.info("Debrief device '%s' (%s) ready for %s", dev.label, client_ip, body.bundle_id)
        await ctrl.state.notify(force=True)
        return dev.model_dump(mode="json")

    @app.post("/api/pit/recheck", dependencies=kiosk_only)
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

    @app.post("/api/shuttle/eject", dependencies=kiosk_only)
    async def eject_shuttle() -> dict[str, str]:
        return await ctrl.shuttle_worker.safe_eject()

    @app.post("/api/system/restart", status_code=202, dependencies=kiosk_only)
    async def restart_system() -> dict[str, str]:
        try:
            ctrl.restart_executor("Cart", ctrl.config.install_root)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "restarting", "role": "Cart"}

    @app.get("/api/config")
    async def get_config(request: Request, role: str | None = None) -> dict[str, Any]:
        client_role = role or request.headers.get("x-client-role")
        if client_role == "pit":
            await require_kiosk_or_paired_pit(request)
        else:
            require_kiosk(request)
        return ctrl.config.to_public_dict()

    @app.put("/api/config", dependencies=kiosk_only)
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

    @app.get("/api/diagnostics", dependencies=kiosk_only)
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

    @app.get("/api/diagnostics/bundle", dependencies=kiosk_only)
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

    dist_dir = _resolve_frontend_dist(ctrl.config)
    if dist_dir is not None:
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> Response:
            if full_path.startswith("api/") or full_path.startswith("ws/"):
                return JSONResponse({"detail": "Not found"}, status_code=404)
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_relative_to(dist_dir.resolve()) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist_dir / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Team 118 Cart Hub Backend Daemon")
    parser.add_argument("--config", type=Path, default=None, help="Path to YAML config file")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--no-mdns", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg = load_cart_config(args.config)
    if args.host:
        cfg.http_host = args.host
    if args.port:
        cfg.http_port = args.port
    if args.no_mdns:
        cfg.enable_mdns = False

    configure_logging("cart-hub", Path(cfg.log_dir) if cfg.log_dir else None)

    app = create_app(cfg, config_path=args.config, start_workers=True)
    uvicorn.run(app, host=cfg.http_host, port=cfg.http_port, log_level="info", log_config=None)


if __name__ == "__main__":
    main()
