"""FastAPI Pit Dashboard backend and PitAgentController lifecycle."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import platform
import shutil
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    RestartExecutor,
    TransferLedger,
    cleanup_part_files,
    configure_logging,
    launch_detached_service_restart,
    tail_log_file,
)
from frc_match_core.http_security import RequestGuardMiddleware
from frc_match_core.storage import UnsafePathError, safe_join
from pydantic import BaseModel

from .cart_discovery import CartDiscoveryWatcher
from .cloud_uploader import CloudUploadWorker, UploadExecutor
from .config import PitConfig, load_pit_config
from .launcher import (
    find_advantagescope_executable,
    open_folder_in_explorer,
    open_wpilog_in_advantagescope,
)
from .postprocess import PostProcessWorker
from .shuttle_watcher import ShuttleDriveWatcher
from .sync_engine import PitLiveStatus, PitSyncEngine
from .updater import DeployExecutor, PackageDownloader, PitUpdateManager, ReleaseFetcher

logger = logging.getLogger(__name__)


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


class PitAgentController:
    """Orchestrates Cart mDNS/HTTP sync, Shuttle SSD watcher, FFmpeg, and rclone Priority Queue."""

    def __init__(
        self,
        config: PitConfig,
        *,
        upload_executor: UploadExecutor | None = None,
        release_fetcher: ReleaseFetcher | None = None,
        package_downloader: PackageDownloader | None = None,
        deploy_executor: DeployExecutor | None = None,
        restart_executor: RestartExecutor | None = None,
    ) -> None:
        self.config = config
        self.restart_executor = restart_executor or launch_detached_service_restart
        self.store = BundleStore(config.archive_path)
        self.ledger = TransferLedger(config.ledger_db_path)
        self.status = PitLiveStatus(
            team_number=config.team_number,
            archive_root=str(config.archive_path.resolve()),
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
            on_status_change=self.broadcast_status,
        )
        self.postprocess = PostProcessWorker(
            config,
            self.store,
            self.status,
            on_mp4_ready=self._handle_mp4_ready,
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
        )
        self.cart_discovery = CartDiscoveryWatcher(
            config,
            self.sync_engine,
            on_cart_disconnected=self.updater.mark_cart_disconnected,
        )
        self.shuttle_watcher = ShuttleDriveWatcher(config, self.sync_engine)
        self._tasks: list[asyncio.Task[Any]] = []
        self._initialized = False
        self._last_broadcast_payload: dict[str, Any] | None = None

    async def _handle_cart_connected(self, cart_url: str, client: Any) -> None:
        await self.updater.sync_with_cart(cart_url, http_client=client)

    async def broadcast_status(self) -> None:
        self.status.matches_total = len(self.store.list_bundles())
        payload = self.status.model_dump(mode="json")
        comparable = {k: v for k, v in payload.items() if k != "updated_at"}
        if self._last_broadcast_payload == comparable:
            return
        self._last_broadcast_payload = comparable
        await self.ws_hub.broadcast(payload)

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
        await self.ledger.init()
        self.status.matches_total = len(self.store.list_bundles())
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

    async def stop_background_workers(self) -> None:
        self.cart_discovery.stop()
        self.shuttle_watcher.stop()
        self.postprocess.stop()
        self.cloud_uploader.stop()
        self.updater.stop()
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
    start_workers: bool = True,
    controller: PitAgentController | None = None,
) -> FastAPI:
    cfg = config or PitConfig()
    ctrl = controller or PitAgentController(cfg)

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

    app = FastAPI(title="Team 118 MARS Pit Agent API", version="0.1.0", lifespan=lifespan)
    app.state.controller = ctrl
    # The dashboard is same-origin, so no CORS. Block other web pages (cross-site POSTs/WebSockets)
    # and DNS rebinding from driving updates, syncs or AdvantageScope launches.
    app.add_middleware(RequestGuardMiddleware, allowed_hosts=ctrl.config.allowed_hosts)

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

    @app.post("/api/updates/check")
    async def check_updates_now() -> dict[str, Any]:
        snap = await ctrl.updater.check_for_updates()
        return snap.model_dump(mode="json")

    @app.post("/api/updates/dismiss")
    async def dismiss_updates() -> dict[str, Any]:
        snap = await ctrl.updater.dismiss_current_update()
        return snap.model_dump(mode="json")

    @app.post("/api/updates/apply-pit", status_code=202)
    async def apply_pit_update() -> dict[str, Any]:
        try:
            return await ctrl.updater.apply_pit_update()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/updates/apply-cart", status_code=202)
    async def apply_cart_update() -> dict[str, Any]:
        try:
            return await ctrl.updater.push_update_to_cart()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/updates/apply-all", status_code=202)
    async def apply_all_updates() -> dict[str, Any]:
        try:
            return await ctrl.updater.apply_both_updates()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/system/restart", status_code=202)
    async def restart_system() -> dict[str, str]:
        try:
            ctrl.restart_executor("Pit", ctrl.config.install_root)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "restarting", "role": "Pit"}

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        ctrl.status.matches_total = len(ctrl.store.list_bundles())
        return ctrl.status.model_dump(mode="json")

    @app.websocket("/ws/status")
    async def ws_status(ws: WebSocket) -> None:
        await ctrl.ws_hub.connect(ws)
        try:
            ctrl.status.matches_total = len(ctrl.store.list_bundles())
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
    async def list_matches() -> list[dict[str, Any]]:
        return [m.model_dump(mode="json") for m in ctrl.store.list_bundles()]

    @app.post("/api/sync/cart")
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

    @app.post("/api/sync/shuttle")
    async def sync_shuttle_now() -> dict[str, int]:
        pulled = await ctrl.shuttle_watcher.scan_once()
        return {"pulled": pulled}

    @app.post("/api/upload/retry")
    async def retry_uploads() -> dict[str, int]:
        added = await ctrl.cloud_uploader.enqueue_all_pending()
        return {"queued": added}

    @app.post("/api/matches/{bundle_id}/open-folder")
    async def open_match_folder(bundle_id: str) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        open_folder_in_explorer(found[0])
        return {"status": "opened", "path": str(found[0])}

    @app.post("/api/matches/{bundle_id}/open-advantagescope")
    async def open_advantagescope(bundle_id: str) -> dict[str, str]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match bundle not found")
        bdir, manifest = found
        logs = [f for f in manifest.files if f.category == "robot_log"]
        if not logs:
            logs = [f for f in manifest.files if f.category == "hoot_log"]
        if not logs:
            raise HTTPException(status_code=404, detail="No .wpilog or .hoot file in this bundle")
        try:
            target_log = safe_join(bdir, logs[-1].relative_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=400, detail="Unsafe log path in bundle") from exc
        launched = open_wpilog_in_advantagescope(target_log, ctrl.config.advantagescope_exe)
        if not launched:
            raise HTTPException(status_code=500, detail="AdvantageScope executable not found")
        return {"status": "launched", "file": str(target_log)}

    @app.get("/api/diagnostics")
    async def diagnostics() -> dict[str, Any]:
        ascope_exe = find_advantagescope_executable(ctrl.config.advantagescope_exe)
        return {
            "hostname": socket.gethostname(),
            "rclone_path": shutil.which(ctrl.config.rclone_executable),
            "ffmpeg_path": shutil.which(ctrl.config.ffmpeg_executable),
            "advantagescope_exe": str(ascope_exe) if ascope_exe else None,
            "archive_root": str(ctrl.config.archive_path.resolve()),
        }

    @app.post("/api/diagnostics/recheck")
    async def recheck_diagnostics() -> dict[str, Any]:
        await ctrl.cloud_uploader.recheck_rclone(force_notify=True)
        if hasattr(ctrl.postprocess, "is_ffmpeg_available"):
            ctrl.status.ffmpeg_available = ctrl.postprocess.is_ffmpeg_available()
        await ctrl.broadcast_status()
        diag = await diagnostics()
        return {
            **diag,
            "rclone_path": ctrl.cloud_uploader.resolved_rclone_path(),
            "rclone_available": ctrl.status.rclone_available,
            "upload_pending_count": ctrl.status.upload_pending_count,
        }

    @app.get("/api/diagnostics/bundle")
    async def diagnostics_bundle() -> dict[str, Any]:
        ctrl.status.matches_total = len(ctrl.store.list_bundles())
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

    app = create_app(cfg, start_workers=True)
    uvicorn.run(app, host=cfg.dashboard_host, port=cfg.dashboard_port, log_level="info", log_config=None)


if __name__ == "__main__":
    main()
