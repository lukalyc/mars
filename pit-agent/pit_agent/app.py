"""FastAPI Pit Dashboard backend and PitAgentController lifecycle."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import platform
import re
import shutil
import socket
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from frc_match_core import (
    ActiveEventState,
    BundleEditOp,
    BundleFileEntry,
    BundleKind,
    BundleStore,
    DriveApprovalState,
    MatchManifest,
    RestartExecutor,
    TransferLedger,
    atomic_write_json,
    cleanup_part_files,
    compute_drive_approval,
    configure_logging,
    launch_detached_service_restart,
    normalize_event_name,
    parse_manual_match_label,
    read_ota_log_tail,
    read_ota_progress,
    resolve_edit_op_target_dirs,
    should_upload_to_drive,
    tail_log_file,
    validate_event_code,
)
from frc_match_core.http_security import RequestGuardMiddleware, is_loopback_client, split_host
from frc_match_core.models import utc_now
from frc_match_core.storage import (
    _SPECIAL_EVENT_DIRS,
    UnsafePathError,
    safe_join,
    safe_path_segment,
)
from pydantic import BaseModel, Field

from .cart_discovery import CartDiscoveryWatcher
from .cloud_uploader import CloudUploadWorker, DeleteExecutor, UploadExecutor
from .config import PitConfig, load_pit_config, save_pit_config
from .launcher import (
    find_advantagescope_executable,
    find_doglog_studio_executable,
    open_folder_in_explorer,
    open_wpilog_in_advantagescope,
    open_wpilog_in_doglog_studio,
)
from .postprocess import PostProcessWorker
from .shuttle_watcher import ShuttleDriveWatcher
from .sync_engine import PitLiveStatus, PitSyncEngine
from .tba_client import TbaScheduleWorker
from .updater import DeployExecutor, PackageDownloader, PitUpdateManager, ReleaseFetcher

logger = logging.getLogger(__name__)
_ASCOPE_PROBE_TTL_SECONDS = 30.0


class WebSocketHub:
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


class ManualCartSyncRequest(BaseModel):
    cart_url: str | None = None


class PitConfigUpdateRequest(BaseModel):
    tba_api_key: str | None = None
    tba_base_url: str | None = None
    tba_enabled: bool | None = None
    active_event_code: str | None = None
    active_event_year: int | None = None
    advantagescope_exe: str | None = None
    doglog_studio_exe: str | None = None
    cart_hub_url: str | None = None
    rclone_enabled: bool | None = None
    rclone_remote: str | None = None
    rclone_root_folder: str | None = None


class OpenAdvantageScopeRequest(BaseModel):
    relative_path: str | None = None


class SetPitEventRequest(BaseModel):
    event_code: str | None = None
    season_year: int | None = None
    mode: Literal["auto", "manual"] = "manual"


class PitReassignRequest(BaseModel):
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    custom_label: str | None = None
    target_bundle_id: str | None = None


class PitMoveFileRequest(BaseModel):
    relative_path: str
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    target_bundle_id: str | None = None


class PitMoveFilesBatchRequest(BaseModel):
    relative_paths: list[str]
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    target_bundle_id: str | None = None


class PitSetEventRequest(BaseModel):
    event_code: str
    season_year: int | None = None


class PitApproveDriveRequest(BaseModel):
    drive_approval: DriveApprovalState | None = "approved"


class CartConfigOverridesRequest(BaseModel):
    overrides: dict[str, Any] = Field(default_factory=dict)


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

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "team_number": ctrl.config.team_number,
            "version": ctrl.updater.pit_version,
        }

    @app.get("/api/updates")
    async def get_updates() -> dict[str, Any]:
        return ctrl.updater.build_snapshot().model_dump(mode="json")

    @app.post("/api/updates/check", dependencies=local_pit_only)
    async def check_updates_now() -> dict[str, Any]:
        snap = await ctrl.updater.check_for_updates()
        return snap.model_dump(mode="json")

    @app.post("/api/updates/dismiss", dependencies=local_pit_only)
    async def dismiss_updates() -> dict[str, Any]:
        snap = await ctrl.updater.dismiss_current_update()
        return snap.model_dump(mode="json")

    @app.post("/api/updates/apply-pit", status_code=202, dependencies=local_pit_only)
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

    @app.post("/api/updates/apply-cart", status_code=202, dependencies=local_pit_only)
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

    @app.post("/api/updates/apply-all", status_code=202, dependencies=local_pit_only)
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

    @app.get("/api/updates/log", dependencies=local_pit_only)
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

    @app.post("/api/updates/cart-config-overrides", dependencies=local_pit_only)
    async def set_cart_config_overrides(body: CartConfigOverridesRequest) -> dict[str, Any]:
        try:
            ctrl.updater.set_cart_config_overrides(body.overrides)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ctrl.updater.build_snapshot().model_dump(mode="json")

    @app.post("/api/system/restart", status_code=202, dependencies=local_pit_only)
    async def restart_system() -> dict[str, str]:
        try:
            ctrl.restart_executor("Pit", ctrl.config.install_root)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "restarting", "role": "Pit"}

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        ctrl.refresh_status_counts()
        await ctrl.sync_engine.refresh_disk_usage()
        ctrl.refresh_advantagescope_available()
        ctrl.refresh_doglog_studio_available()
        return ctrl.status.model_dump(mode="json")

    @app.websocket("/ws/status")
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

    @app.get("/api/matches")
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

    @app.get("/api/unsorted", dependencies=local_pit_only)
    async def list_unsorted() -> list[dict[str, Any]]:
        return [
            m.model_dump(mode="json")
            for m in ctrl.store.list_bundles()
            if m.files and m.bundle_kind == "unsorted"
        ]

    @app.get("/api/event")
    async def get_pit_event() -> dict[str, Any]:
        return ctrl.get_active_event().model_dump(mode="json")

    @app.post("/api/event", dependencies=local_pit_only)
    async def set_pit_event(body: PitSetEventRequest) -> dict[str, Any]:
        try:
            ev_state = await ctrl.set_active_event(
                body.event_code, season_year=body.season_year
            )
        except UnsafePathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ev_state.model_dump(mode="json")

    @app.get("/api/config", dependencies=local_pit_only)
    async def get_pit_config() -> dict[str, Any]:
        ascope_exe = ctrl.resolve_advantagescope_executable()
        doglog_exe = ctrl.resolve_doglog_studio_executable()
        return {
            **ctrl.config.to_public_dict(),
            "resolved_advantagescope_exe": str(ascope_exe) if ascope_exe else None,
            "resolved_doglog_studio_exe": str(doglog_exe) if doglog_exe else None,
        }

    @app.put("/api/config", dependencies=local_pit_only)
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

    @app.get("/api/schedule")
    async def get_schedule() -> dict[str, Any]:
        return ctrl.tba_worker.get_snapshot().model_dump(mode="json")

    @app.post("/api/schedule/refresh", dependencies=local_pit_only)
    async def refresh_schedule() -> dict[str, Any]:
        snap = await ctrl.tba_worker.refresh_once()
        return snap.model_dump(mode="json")

    @app.post("/api/schedule/event", dependencies=local_pit_only)
    async def set_schedule_event(body: SetPitEventRequest) -> dict[str, Any]:
        ev = validate_event_code(body.event_code.upper()) if body.event_code else None
        snap = await ctrl.tba_worker.set_active_event(
            ev, season_year=body.season_year, mode=body.mode
        )
        return snap.model_dump(mode="json")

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

    @app.post("/api/matches/{bundle_id}/reassign", dependencies=local_pit_only)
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

    @app.post("/api/matches/{bundle_id}/move-file", dependencies=local_pit_only)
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

    @app.post("/api/matches/{bundle_id}/move-files", dependencies=local_pit_only)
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

    @app.post("/api/matches/{bundle_id}/approve-drive", dependencies=local_pit_only)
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

    @app.delete("/api/matches/{bundle_id}", dependencies=local_pit_only)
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

    @app.post("/api/sync/cart", dependencies=local_pit_only)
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

    @app.post("/api/sync/shuttle", dependencies=local_pit_only)
    async def sync_shuttle_now() -> dict[str, int]:
        pulled = await ctrl.shuttle_watcher.scan_once()
        return {"pulled": pulled}

    @app.post("/api/upload/retry", dependencies=local_pit_only)
    async def retry_uploads() -> dict[str, int]:
        added = await ctrl.cloud_uploader.enqueue_all_pending()
        return {"queued": added}

    @app.post("/api/matches/{bundle_id}/open-folder", dependencies=local_pit_only)
    async def open_match_folder(bundle_id: str) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        open_folder_in_explorer(found[0])
        return {"status": "opened", "path": str(found[0])}

    @app.post("/api/matches/{bundle_id}/open-advantagescope", dependencies=local_pit_only)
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
            if (
                chosen_entry.category not in ("robot_log", "hoot_log")
                or not norm_rel.lower().endswith((".wpilog", ".wpilogxz", ".hoot"))
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Only .wpilog, .wpilogxz, and .hoot files can be opened in AdvantageScope",
                )
        else:
            candidates = [f for f in manifest.files if f.category == "robot_log"]
            if not candidates:
                candidates = [f for f in manifest.files if f.category == "hoot_log"]
            if not candidates:
                raise HTTPException(status_code=404, detail="No .wpilog, .wpilogxz, or .hoot file in this bundle")
            chosen_entry = max(candidates, key=lambda f: (f.size_bytes, f.relative_path))
        try:
            target_log = safe_join(bdir, chosen_entry.relative_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=400, detail="Unsafe log path in bundle") from exc
        if target_log.suffix.lower() not in (".wpilog", ".wpilogxz", ".hoot"):
            raise HTTPException(
                status_code=400,
                detail="Only .wpilog, .wpilogxz, and .hoot files can be opened in AdvantageScope",
            )
        if not target_log.is_file():
            raise HTTPException(status_code=404, detail=f"Log file missing on disk: {target_log.name}")
        launched = open_wpilog_in_advantagescope(target_log, ctrl.config.advantagescope_exe)
        if not launched:
            raise HTTPException(
                status_code=500,
                detail="AdvantageScope executable not found. Configure the path in Pit Settings.",
            )
        return {"status": "launched", "file": str(target_log), "filename": target_log.name}

    @app.post("/api/matches/{bundle_id}/open-doglog", dependencies=local_pit_only)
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
            if (
                chosen_entry.category != "robot_log"
                or not norm_rel.lower().endswith((".wpilog", ".wpilogxz"))
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Only .wpilog and .wpilogxz files can be opened in DogLog Studio",
                )
        else:
            candidates = [
                f
                for f in manifest.files
                if f.category == "robot_log"
                and f.relative_path.lower().endswith((".wpilog", ".wpilogxz"))
            ]
            if not candidates:
                raise HTTPException(status_code=404, detail="No .wpilog or .wpilogxz file in this bundle")
            chosen_entry = max(candidates, key=lambda f: (f.size_bytes, f.relative_path))
        try:
            target_log = safe_join(bdir, chosen_entry.relative_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=400, detail="Unsafe log path in bundle") from exc
        if not target_log.name.lower().endswith((".wpilog", ".wpilogxz")):
            raise HTTPException(
                status_code=400,
                detail="Only .wpilog and .wpilogxz files can be opened in DogLog Studio",
            )
        if not target_log.is_file():
            raise HTTPException(status_code=404, detail=f"Log file missing on disk: {target_log.name}")
        launched = open_wpilog_in_doglog_studio(target_log, ctrl.config.doglog_studio_exe)
        if not launched:
            raise HTTPException(
                status_code=500,
                detail="DogLog Studio executable not found. Configure the path in Pit Settings.",
            )
        return {"status": "launched", "file": str(target_log), "filename": target_log.name}

    @app.get("/api/diagnostics", dependencies=local_pit_only)
    async def diagnostics() -> dict[str, Any]:
        ascope_exe = ctrl.resolve_advantagescope_executable()
        doglog_exe = ctrl.resolve_doglog_studio_executable()
        return {
            "hostname": socket.gethostname(),
            "rclone_path": shutil.which(ctrl.config.rclone_executable),
            "ffmpeg_path": shutil.which(ctrl.config.ffmpeg_executable),
            "advantagescope_exe": str(ascope_exe) if ascope_exe else None,
            "doglog_studio_exe": str(doglog_exe) if doglog_exe else None,
            "archive_root": str(ctrl.config.archive_path.resolve()),
        }

    @app.post("/api/diagnostics/recheck", dependencies=local_pit_only)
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

    @app.get("/api/diagnostics/bundle", dependencies=local_pit_only)
    async def diagnostics_bundle() -> dict[str, Any]:
        ctrl.refresh_status_counts()
        ctrl.refresh_advantagescope_available()
        ctrl.refresh_doglog_studio_available()
        diag = await diagnostics()
        ledger_summary = await ctrl.ledger.summary()
        usage = shutil.disk_usage(ctrl.config.archive_path)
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
