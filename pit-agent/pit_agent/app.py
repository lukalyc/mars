"""FastAPI Pit Dashboard backend and PitAgentController lifecycle."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from frc_match_core import (
    ActiveEventState,
    BundleEditOp,
    BundleFileEntry,
    BundleKind,
    BundleStore,
    MatchManifest,
    RestartExecutor,
    TransferLedger,
    atomic_write_json,
    cleanup_part_files,
    compute_drive_approval,
    configure_logging,
    launch_detached_service_restart,
    normalize_event_name,
    resolve_edit_op_target_dirs,
    should_upload_to_drive,
    validate_event_code,
)
from frc_match_core.http_security import RequestGuardMiddleware, is_loopback_client
from frc_match_core.models import utc_now
from frc_match_core.storage import _SPECIAL_EVENT_DIRS, UnsafePathError

from .cart_discovery import CartDiscoveryWatcher
from .cloud_uploader import CloudUploadWorker, DeleteExecutor, UploadExecutor
from .config import PitConfig, load_pit_config, save_pit_config
from .launcher import (
    find_advantagescope_executable,
    find_doglog_studio_executable,
    open_wpilog_in_advantagescope,
    open_wpilog_in_doglog_studio,
)
from .postprocess import PostProcessWorker
from .routes import build_matches_router, build_system_router
from .schemas import (
    CartConfigOverridesRequest,
    ManualCartSyncRequest,
    OpenAdvantageScopeRequest,
    PitApproveDriveRequest,
    PitConfigUpdateRequest,
    PitMoveFileRequest,
    PitMoveFilesBatchRequest,
    PitReassignRequest,
    PitSetEventRequest,
    SetPitEventRequest,
    WebSocketHub,
)
from .shuttle_watcher import ShuttleDriveWatcher
from .sync_engine import PitLiveStatus, PitSyncEngine
from .tba_client import TbaScheduleWorker
from .updater import DeployExecutor, PackageDownloader, PitUpdateManager, ReleaseFetcher

logger = logging.getLogger(__name__)
_ASCOPE_PROBE_TTL_SECONDS = 30.0

__all__ = [
    "CartConfigOverridesRequest",
    "ManualCartSyncRequest",
    "OpenAdvantageScopeRequest",
    "PitAgentController",
    "PitApproveDriveRequest",
    "PitConfigUpdateRequest",
    "PitMoveFileRequest",
    "PitMoveFilesBatchRequest",
    "PitReassignRequest",
    "PitSetEventRequest",
    "SetPitEventRequest",
    "WebSocketHub",
    "create_app",
    "find_advantagescope_executable",
    "main",
    "open_wpilog_in_advantagescope",
    "open_wpilog_in_doglog_studio",
    "shutil",
    "uvicorn",
]


class PitAgentController:
    """Orchestrates Cart mDNS/HTTP sync, Shuttle SSD watcher, FFmpeg, and rclone Priority Queue."""

    def __init__(
        self,
        config: PitConfig,
        *,
        config_path: Path | None = None,
        upload_executor: UploadExecutor | None = None,
        delete_executor: DeleteExecutor | None = None,
        release_fetcher: ReleaseFetcher | None = None,
        package_downloader: PackageDownloader | None = None,
        deploy_executor: DeployExecutor | None = None,
        restart_executor: RestartExecutor | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.restart_executor = restart_executor or (
            lambda role, root: launch_detached_service_restart(
                role, root, data_root=self.config.data_root_dir
            )
        )
        self.store = BundleStore(config.archive_path)
        self.ledger = TransferLedger(config.ledger_db_path)
        self.status = PitLiveStatus(
            team_number=config.team_number,
            archive_root=str(config.archive_path.resolve()),
            advantagescope_available=find_advantagescope_executable(config.advantagescope_exe) is not None,
            doglog_studio_available=find_doglog_studio_executable(config.doglog_studio_exe) is not None,
        )
        self.ws_hub = WebSocketHub()

        self.updater = PitUpdateManager(
            config,
            self.status,
            on_status_change=self.broadcast_status,
            release_fetcher=release_fetcher,
            package_downloader=package_downloader,
            deploy_executor=deploy_executor,
        )
        self.cloud_uploader = CloudUploadWorker(
            config,
            self.store,
            self.ledger,
            self.status,
            upload_executor=upload_executor,
            delete_executor=delete_executor,
            on_status_change=self.broadcast_status,
        )
        self.postprocess = PostProcessWorker(
            config,
            self.store,
            self.status,
            on_mp4_ready=self._handle_mp4_ready,
            on_status_change=self.broadcast_status,
        )
        self.tba_worker = TbaScheduleWorker(
            config,
            self.store,
            self.status,
            config_path=config_path,
            on_status_change=self.broadcast_status,
        )
        self.sync_engine = PitSyncEngine(
            config,
            self.store,
            self.ledger,
            self.status,
            on_files_ingested=self._handle_files_ingested,
            on_status_change=self.broadcast_status,
            on_cart_connected=self._handle_cart_connected,
            get_schedule=self.tba_worker.get_snapshot,
            get_active_event=self.get_active_event,
            on_edit_op=self.apply_edit_op,
        )
        self._active_event_path = Path(config.data_dir) / "active_event.json"
        self.active_event: ActiveEventState = self._load_active_event()
        self.status.active_event_code = self.active_event.event_code
        self.cart_discovery = CartDiscoveryWatcher(
            config,
            self.sync_engine,
            on_cart_disconnected=self.updater.mark_cart_disconnected,
        )
        self.shuttle_watcher = ShuttleDriveWatcher(config, self.sync_engine)
        self._tasks: list[asyncio.Task[Any]] = []
        self._initialized = False
        self._edit_lock = asyncio.Lock()
        self._last_broadcast_payload: dict[str, Any] | None = None
        self._ascope_cache_mono: float | None = None
        self._ascope_cache_value: bool = False
        self._ascope_cache_exe: str | None = None
        self._ascope_cache_path: Path | None = None
        self._doglog_cache_mono: float | None = None
        self._doglog_cache_value: bool = False
        self._doglog_cache_exe: str | None = None
        self._doglog_cache_path: Path | None = None

    def _load_active_event(self) -> ActiveEventState:
        if self._active_event_path.is_file():
            try:
                raw = json.loads(self._active_event_path.read_text(encoding="utf-8"))
                return ActiveEventState.model_validate(raw)
            except Exception:
                pass
        if self.config.active_event_code:
            return ActiveEventState(
                event_code=self.config.active_event_code,
                season_year=self.config.active_event_year or datetime.now(timezone.utc).year,
                source="pit",
            )
        return ActiveEventState(
            event_code="TEST",
            season_year=datetime.now(timezone.utc).year,
            source="default",
        )

    def get_active_event(self) -> ActiveEventState:
        return self.active_event

    async def set_active_event(
        self, event_code: str, *, season_year: int | None = None
    ) -> ActiveEventState:
        yr = season_year or self.active_event.season_year or datetime.now(timezone.utc).year
        clean = normalize_event_name(event_code, season_year=yr)
        self.active_event = ActiveEventState(
            event_code=clean,
            season_year=yr,
            updated_at=utc_now(),
            source="pit",
        )
        self._active_event_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._active_event_path, self.active_event.model_dump(mode="json"))
        self.config.active_event_code = clean
        self.config.active_event_year = yr
        if self.config_path is not None:
            save_pit_config(self.config_path, self.config)
        self.status.active_event_code = clean
        await self.broadcast_status()
        if self.status.cart_connected and self.status.cart_url:
            base = self.status.cart_url.rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=2.5) as client:
                    await self.sync_engine.verify_cart_trust(base, client)
                    await self.sync_engine.send_to_cart(
                        client,
                        base,
                        "POST",
                        f"{base}/api/event",
                        json=self.active_event.model_dump(mode="json"),
                    )
            except Exception as exc:
                logger.debug("Immediate push of Active Event to Cart skipped: %s", exc)
        return self.active_event

    async def _handle_cart_connected(self, cart_url: str, client: Any) -> None:
        await self.updater.sync_with_cart(cart_url, http_client=client)

    def resolve_advantagescope_executable(self, force: bool = False) -> Path | None:
        now = time.monotonic()
        configured = self.config.advantagescope_exe
        if (
            not force
            and self._ascope_cache_mono is not None
            and self._ascope_cache_exe == configured
            and (now - self._ascope_cache_mono) < _ASCOPE_PROBE_TTL_SECONDS
        ):
            self.status.advantagescope_available = self._ascope_cache_value
            return self._ascope_cache_path
        found = find_advantagescope_executable(configured)
        available = found is not None
        self._ascope_cache_mono = now
        self._ascope_cache_exe = configured
        self._ascope_cache_path = found
        self._ascope_cache_value = available
        self.status.advantagescope_available = available
        return found

    def refresh_advantagescope_available(self, force: bool = False) -> bool:
        return self.resolve_advantagescope_executable(force=force) is not None

    def resolve_doglog_studio_executable(self, force: bool = False) -> Path | None:
        now = time.monotonic()
        configured = self.config.doglog_studio_exe
        if (
            not force
            and self._doglog_cache_mono is not None
            and self._doglog_cache_exe == configured
            and (now - self._doglog_cache_mono) < _ASCOPE_PROBE_TTL_SECONDS
        ):
            self.status.doglog_studio_available = self._doglog_cache_value
            return self._doglog_cache_path
        found = find_doglog_studio_executable(configured)
        available = found is not None
        self._doglog_cache_mono = now
        self._doglog_cache_exe = configured
        self._doglog_cache_path = found
        self._doglog_cache_value = available
        self.status.doglog_studio_available = available
        return found

    def refresh_doglog_studio_available(self, force: bool = False) -> bool:
        return self.resolve_doglog_studio_executable(force=force) is not None

    def refresh_status_counts(self) -> None:
        all_bundles = [m for m in self.store.list_bundles() if m.files]
        self.status.matches_total = sum(
            1 for m in all_bundles if m.bundle_kind not in ("staged", "unsorted")
        )
        self.status.unsorted_file_count = sum(
            len(m.files) for m in all_bundles if m.bundle_kind == "unsorted"
        )
        self.cloud_uploader.refresh_review_counts(all_bundles)

    async def broadcast_status(self) -> None:
        self.refresh_status_counts()
        await self.sync_engine.refresh_disk_usage()
        payload = self.status.model_dump(mode="json")
        comparable = {k: v for k, v in payload.items() if k != "updated_at"}
        if self._last_broadcast_payload == comparable:
            return
        self._last_broadcast_payload = comparable
        await self.ws_hub.broadcast(payload)

    async def apply_edit_op(self, op: BundleEditOp, *, record: bool = True) -> bool:
        """Apply a BundleEditOp idempotently on Pit, cleaning Drive & enqueueing targets."""
        async with self._edit_lock:
            if await self.ledger.has_edit(op.op_id):
                return False

            found_src = self.store.get_bundle(op.src_bundle_id)
            resolved_target: tuple[int, str, str, BundleKind] | None = None
            if op.op_type in ("move_file", "reassign_bundle"):
                if op.target_event_code and op.target_event_code not in _SPECIAL_EVENT_DIRS:
                    validate_event_code(op.target_event_code)
                if (
                    (op.target_event_code and op.target_display_name)
                    or op.target_event_dir
                    or op.target_match_dir
                ):
                    fallback_yr = (
                        found_src[1].season_year
                        if found_src is not None
                        else self.get_active_event().season_year
                    )
                    resolved_target = resolve_edit_op_target_dirs(
                        op,
                        fallback_season_year=fallback_yr,
                        store=self.store,
                    )

            if op.op_type == "move_file" and op.src_relative_path:
                if (
                    found_src is not None
                    and op.target_event_code
                    and op.target_display_name
                    and resolved_target is not None
                ):
                    old_manifest = found_src[1]
                    yr, ev_dir, m_dir, t_kind = resolved_target
                    try:
                        target_dir, target_manifest, moved_pairs = self.store.move_file(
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
                        moved_src_rels = [src_rel for src_rel, _ in moved_pairs]
                        src_emptied = (
                            bool(moved_pairs) and self.store.get_bundle(op.src_bundle_id) is None
                        )
                        if src_emptied:
                            await self.cloud_uploader.cleanup_moved_or_deleted(
                                old_manifest, deleted_bundle=True
                            )
                        elif moved_src_rels:
                            await self.cloud_uploader.cleanup_moved_or_deleted(
                                old_manifest, moved_paths=moved_src_rels
                            )
                        for src_rel, dst_rel in moved_pairs:
                            await self.ledger.move_file_records(
                                op.src_bundle_id, src_rel, target_manifest.bundle_id, dst_rel
                            )
                        if should_upload_to_drive(target_manifest):
                            await self.cloud_uploader.enqueue_bundle(target_dir, target_manifest)
                    except FileNotFoundError:
                        pass

            elif op.op_type == "reassign_bundle":
                if (
                    found_src is not None
                    and op.target_event_code
                    and op.target_display_name
                    and resolved_target is not None
                ):
                    old_manifest = found_src[1]
                    yr, ev_dir, m_dir, t_kind = resolved_target
                    target_dir, target_manifest = self.store.merge_bundle(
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
                    if target_manifest.bundle_id != op.src_bundle_id:
                        await self.cloud_uploader.cleanup_moved_or_deleted(
                            old_manifest, deleted_bundle=True
                        )
                        await self.ledger.reassign_bundle_records(
                            op.src_bundle_id, target_manifest.bundle_id
                        )
                    if should_upload_to_drive(target_manifest):
                        await self.cloud_uploader.enqueue_bundle(target_dir, target_manifest)

            elif op.op_type == "delete_bundle":
                found = self.store.get_bundle(op.src_bundle_id)
                if found is not None:
                    old_manifest = found[1]
                    self.store.delete_bundle(op.src_bundle_id)
                    await self.cloud_uploader.cleanup_moved_or_deleted(
                        old_manifest, deleted_bundle=True
                    )

            elif op.op_type == "delete_file" and op.src_relative_path:
                found = self.store.get_bundle(op.src_bundle_id)
                if found is not None:
                    old_manifest = found[1]
                    if self.store.delete_file(op.src_bundle_id, op.src_relative_path):
                        if self.store.get_bundle(op.src_bundle_id) is None:
                            await self.cloud_uploader.cleanup_moved_or_deleted(
                                old_manifest, deleted_bundle=True
                            )
                        else:
                            await self.cloud_uploader.cleanup_moved_or_deleted(
                                old_manifest, moved_paths=[op.src_relative_path]
                            )
                            await self.ledger.delete_file_records(
                                op.src_bundle_id, op.src_relative_path
                            )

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
                    manifest.drive_approval = op.drive_approval or compute_drive_approval(manifest)
                    self.store.save_manifest(bdir, manifest)
                    if should_upload_to_drive(manifest):
                        await self.cloud_uploader.enqueue_bundle(bdir, manifest)

            if record:
                await self.ledger.record_edit(op)
            await self.broadcast_status()
            return True

    async def _handle_files_ingested(
        self, bundle_dir: Path, manifest: MatchManifest, new_entries: list[BundleFileEntry]
    ) -> None:
        await self.postprocess.enqueue_bundle_entries(bundle_dir, manifest, new_entries)
        await self.cloud_uploader.enqueue_bundle(bundle_dir, manifest)

    async def _handle_mp4_ready(
        self, bundle_dir: Path, manifest: MatchManifest, _entry: BundleFileEntry
    ) -> None:
        await self.cloud_uploader.enqueue_bundle(bundle_dir, manifest)

    async def initialize(self) -> None:
        if self._initialized:
            return
        cleanup_part_files(self.config.archive_path)
        self.store.prune_empty_bundles()
        await self.ledger.init()
        self.refresh_status_counts()
        self._initialized = True

    async def start_background_workers(self) -> None:
        await self.initialize()
        if not self._tasks:
            self._tasks = [
                asyncio.create_task(self.cart_discovery.run(), name="cart_discovery"),
                asyncio.create_task(self.shuttle_watcher.run(), name="shuttle_watcher"),
                asyncio.create_task(self.postprocess.run(), name="postprocess"),
                asyncio.create_task(self.cloud_uploader.run(), name="cloud_uploader"),
                asyncio.create_task(self.updater.run(), name="updater"),
            ]
            if self.config.tba_enabled:
                self._tasks.append(asyncio.create_task(self.tba_worker.run(), name="tba_worker"))

    async def stop_background_workers(self) -> None:
        self.cart_discovery.stop()
        self.shuttle_watcher.stop()
        self.postprocess.stop()
        self.cloud_uploader.stop()
        self.updater.stop()
        self.tba_worker.stop()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()


def _resolve_dashboard_dist(config: PitConfig) -> Path | None:
    if config.dashboard_dist_dir:
        candidate = Path(config.dashboard_dist_dir)
        if (candidate / "index.html").is_file():
            return candidate
    repo_default = Path(__file__).resolve().parents[1] / "dashboard" / "dist"
    if (repo_default / "index.html").is_file():
        return repo_default
    return None


def create_app(
    config: PitConfig | None = None,
    *,
    config_path: Path | None = None,
    start_workers: bool = True,
    controller: PitAgentController | None = None,
) -> FastAPI:
    cfg = config or PitConfig()
    ctrl = controller or PitAgentController(cfg, config_path=config_path)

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
            await ctrl.ledger.close()

    app = FastAPI(title="Team 118 MARS Pit Agent API", version=ctrl.updater.pit_version, lifespan=lifespan)
    app.state.controller = ctrl

    @app.exception_handler(UnsafePathError)
    async def _unsafe_path(_: Request, exc: UnsafePathError) -> JSONResponse:
        logger.warning("Rejected unsafe path: %s", exc)
        return JSONResponse({"detail": "Invalid name or path"}, status_code=400)

    # The dashboard is same-origin, so no CORS. Block other web pages (cross-site POSTs/WebSockets)
    # and DNS rebinding from driving updates, syncs or AdvantageScope launches.
    app.add_middleware(RequestGuardMiddleware, allowed_hosts=ctrl.config.allowed_hosts)

    def require_local_pit(request: Request) -> None:
        """Restrict mutating and sensitive Pit routes to loopback clients on the Pit PC."""
        client = request.client.host if request.client else None
        if not is_loopback_client(client):
            raise HTTPException(status_code=403, detail="Only available locally on the Pit PC")

    local_pit_only = [Depends(require_local_pit)]

    app.include_router(build_system_router(ctrl, local_pit_only))
    app.include_router(build_matches_router(ctrl, local_pit_only, require_local_pit))

    dist_dir = _resolve_dashboard_dist(ctrl.config)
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
    parser = argparse.ArgumentParser(description="Team 118 Windows 11 Pit Sync Agent")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg = load_pit_config(args.config)
    if args.host:
        cfg.dashboard_host = args.host
    if args.port:
        cfg.dashboard_port = args.port

    configure_logging("pit-agent", Path(cfg.log_dir) if cfg.log_dir else None)

    app = create_app(cfg, config_path=args.config, start_workers=True)
    uvicorn.run(app, host=cfg.dashboard_host, port=cfg.dashboard_port, log_level="info", log_config=None)


if __name__ == "__main__":
    main()
