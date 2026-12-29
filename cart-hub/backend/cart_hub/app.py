"""FastAPI server, WebSocket status broadcaster, and HTTP Range sync API for Cart Hub."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import shutil
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from frc_match_core import (
    BundleStore,
    RestartExecutor,
    StreamingAtomicWriter,
    TransferLedger,
    cleanup_part_files,
    configure_logging,
    launch_detached_service_restart,
    verify_release_signature,
)
from frc_match_core.http_security import (
    PAIRING_CHALLENGE_HEADER,
    PAIRING_NONCE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    PairingBodyDigestMiddleware,
    PairingNonceStore,
    RequestGuardMiddleware,
    is_loopback_client,
)
from frc_match_core.storage import UnsafePathError

from .config import CartConfig, load_cart_config
from .mdns import CartMdnsAdvertiser
from .middleware import (
    _STREAMING_UPLOAD_PATHS,
    DEFAULT_MAX_DS_LOG_BYTES,
    DEFAULT_MAX_MEDIA_PUSH_BYTES,
    DEFAULT_MAX_OTA_PACKAGE_BYTES,
    PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY,
    DsUploadSizeLimitMiddleware,
    StreamingPairingPreflightMiddleware,
    WebSocketHub,
    _measure_upload_size,
    _parse_byte_range,
    _send_json_error,
    _UploadBodyTooLarge,
)
from .routes import CartAuthDeps
from .routes.bundles import build_bundles_router
from .routes.ingest import build_ingest_router
from .routes.session import build_session_router
from .routes.system import build_system_router
from .schemas import (
    AssignStagedRequest,
    ConfigUpdateRequest,
    ConfirmBundleRequest,
    DebriefAckRequest,
    DebriefHeartbeatRequest,
    DownloadClipsRequest,
    DownloadPathsRequest,
    MoveFileRequest,
    MoveFilesBatchRequest,
    ReassignBundleRequest,
    SetEventRequest,
    SetMatchRequest,
    TranscodeRequest,
    _check_event_code,
)
from .state import DEBRIEF_ONLINE_TTL_SECONDS, CartRuntimeState
from .workers.limelight_worker import LimelightWorker
from .workers.media_worker import MediaIngestAdapter, MediaIngestWorker
from .workers.robot_worker import RobotLogAdapter, RobotLogWorker
from .workers.shuttle_worker import ShuttleMirrorWorker
from .workers.transcode_worker import CartTranscodeWorker, TranscodeExecutor

logger = logging.getLogger(__name__)
MAX_OTA_PACKAGE_BYTES = DEFAULT_MAX_OTA_PACKAGE_BYTES
MAX_DS_LOG_BYTES = DEFAULT_MAX_DS_LOG_BYTES
MAX_MEDIA_PUSH_BYTES = DEFAULT_MAX_MEDIA_PUSH_BYTES

DeployExecutor = Callable[..., Path]

__all__ = [
    "MAX_DS_LOG_BYTES",
    "MAX_MEDIA_PUSH_BYTES",
    "MAX_OTA_PACKAGE_BYTES",
    "PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY",
    "_STREAMING_UPLOAD_PATHS",
    "AssignStagedRequest",
    "CartHubController",
    "ConfigUpdateRequest",
    "ConfirmBundleRequest",
    "DebriefAckRequest",
    "DebriefHeartbeatRequest",
    "DeployExecutor",
    "DownloadClipsRequest",
    "DownloadPathsRequest",
    "DsUploadSizeLimitMiddleware",
    "MoveFileRequest",
    "MoveFilesBatchRequest",
    "ReassignBundleRequest",
    "SetEventRequest",
    "SetMatchRequest",
    "StreamingAtomicWriter",
    "StreamingPairingPreflightMiddleware",
    "TranscodeRequest",
    "WebSocketHub",
    "_UploadBodyTooLarge",
    "_check_event_code",
    "_measure_upload_size",
    "_parse_byte_range",
    "_resolve_frontend_dist",
    "_send_json_error",
    "asyncio",
    "create_app",
    "main",
    "time",
    "verify_release_signature",
]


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
        ds_tmp_dir = self.config.archive_dir / ".ds_tmp"
        if ds_tmp_dir.exists():
            shutil.rmtree(ds_tmp_dir, ignore_errors=True)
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
        def _snapshot_online() -> tuple[bool, bool, str, dict[str, bool]]:
            now_mono = time.monotonic()
            pit_on = (now_mono - self.state.pit_last_seen_mono) < 20.0 if self.state.pit_last_seen_mono else False
            ds_on = (now_mono - self.state.ds_last_seen_mono) < 20.0 if self.state.ds_last_seen_mono else False
            if not ds_on:
                self.state.expire_ds_heartbeat()
            ds_eff_status = self.state.ds_status if ds_on else "disconnected"
            debrief_on = {
                dev_id: (
                    (now_mono - self.state.debrief_last_seen_mono.get(dev_id, 0.0)) < DEBRIEF_ONLINE_TTL_SECONDS
                    if self.state.debrief_last_seen_mono.get(dev_id, 0.0)
                    else False
                )
                for dev_id in self.state.debrief_devices
            }
            return pit_on, ds_on, ds_eff_status, debrief_on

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

    deps = CartAuthDeps(
        kiosk_only=[Depends(require_kiosk)],
        paired_pit_only=[Depends(require_paired_pit)],
        paired_client_only=[Depends(require_paired_client)],
        pairing_preflight_only=[Depends(require_pairing_preflight)],
        kiosk_or_paired_pit=[Depends(require_kiosk_or_paired_pit)],
        require_kiosk=require_kiosk,
        require_paired_pit=require_paired_pit,
        require_paired_client=require_paired_client,
        require_kiosk_or_paired_pit=require_kiosk_or_paired_pit,
        require_paired_client_after_body=require_paired_client_after_body,
        pairing_nonces=pairing_nonces,
    )

    app.include_router(build_system_router(ctrl, deps))
    app.include_router(build_bundles_router(ctrl, deps))
    app.include_router(build_session_router(ctrl, deps))
    app.include_router(build_ingest_router(ctrl, deps))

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
