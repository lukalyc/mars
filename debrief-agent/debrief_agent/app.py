"""Loopback-only FastAPI media server & headless DebriefAgentController."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import mimetypes
import re
from contextlib import asynccontextmanager
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import quote

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from frc_match_core import BundleFileEntry, BundleStore, MatchManifest, configure_logging
from frc_match_core.http_security import RequestGuardMiddleware, is_loopback_client
from frc_match_core.logging_utils import tail_log_file
from frc_match_core.models import utc_now
from frc_match_core.storage import UnsafePathError, safe_join

from . import __version__
from .config import DebriefConfig, load_debrief_config
from .sync import DebriefSyncEngine

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v", ".webm", ".avi"})
NATIVE_BROWSER_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v", ".webm"})
_MATCH_TYPE_ORDER = {"P": 0, "Q": 1, "E": 2}
_MEDIA_TYPE_MAP = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
}


def _parse_byte_range(range_header: str, file_size: int) -> tuple[int, int]:
    """Parse HTTP `Range: bytes=start-end` header per RFC 9110."""
    if not range_header.startswith("bytes=") or file_size <= 0:
        raise ValueError("Unsupported or unsatisfiable byte range")
    spec = range_header[len("bytes=") :].split(",")[0].strip()
    if "-" not in spec:
        raise ValueError("Malformed byte range")
    start_s, end_s = spec.split("-", 1)
    if start_s == "":
        length = int(end_s)
        if length <= 0:
            raise ValueError("Suffix range must be positive")
        start = max(0, file_size - length)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
    if start < 0 or end < start or start >= file_size:
        raise ValueError("Requested range not satisfiable")
    end = min(end, file_size - 1)
    return start, end


def _resolve_player_dist(config: DebriefConfig) -> Path | None:
    if config.player_dist_dir:
        candidate = Path(config.player_dist_dir)
        if (candidate / "index.html").is_file():
            return candidate
    repo_default = Path(__file__).resolve().parents[1] / "player" / "dist"
    if (repo_default / "index.html").is_file():
        return repo_default
    release_default = Path(__file__).resolve().parents[2] / "frontend" / "debrief-agent"
    if (release_default / "index.html").is_file():
        return release_default
    return None


def _human_camera_label(raw_folder: str) -> str:
    cleaned = re.sub(r"[-_]+", " ", raw_folder.strip()).strip()
    if not cleaned:
        return "Limelight"
    words = [w.capitalize() for w in cleaned.split()]
    label = " ".join(words)
    if "limelight" not in label.lower():
        label = f"Limelight {label}"
    return label


def classify_video_sources(
    manifest: MatchManifest,
    *,
    field_count: int | None = None,
    bundle_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Build clean touchscreen-friendly video entries for a single match bundle."""
    video_entries: list[tuple[BundleFileEntry, str, str]] = []
    present_rels: set[str] = set()
    for f in manifest.files:
        norm_rel = f.relative_path.replace("\\", "/")
        if bundle_dir is not None:
            try:
                if not safe_join(bundle_dir, norm_rel).is_file():
                    continue
            except UnsafePathError:
                continue
        present_rels.add(norm_rel)

    field_total = (
        field_count
        if field_count is not None
        else sum(
            1
            for f in manifest.files
            if f.category == "field_video"
            and f.relative_path.replace("\\", "/") in present_rels
            and Path(f.original_filename).suffix.lower() in VIDEO_EXTENSIONS
        )
    )
    field_idx = 0
    for f in manifest.files:
        norm_rel = f.relative_path.replace("\\", "/")
        if norm_rel not in present_rels:
            continue
        ext = Path(f.original_filename or norm_rel).suffix.lower()
        if ext not in VIDEO_EXTENSIONS:
            continue
        if f.category == "limelight_video" and ext == ".avi":
            sibling_mp4 = PurePosixPath(norm_rel).with_suffix(".mp4").as_posix()
            if sibling_mp4 in present_rels:
                continue

        if f.category == "field_video":
            field_idx += 1
            group = "field"
            if f.camera_view:
                norm_view = f.camera_view.strip().lower().replace("_", "-")
                if norm_view in ("full field", "full-field"):
                    label = "Full Field Video"
                elif norm_view in ("field-side", "field side", "fieldside"):
                    label = "Field Video" if field_total <= 1 else "Field-side Video"
                else:
                    clean_view = f.camera_view.strip()
                    label = (
                        clean_view
                        if "video" in clean_view.lower()
                        else f"{clean_view} Video"
                    )
            else:
                label = "Field Video" if field_total <= 1 else f"Field Video {field_idx}"
        elif f.category == "limelight_video":
            parts = PurePosixPath(norm_rel).parts
            cam_folder = parts[1] if len(parts) >= 3 else ""
            label = _human_camera_label(cam_folder)
            group = "limelight"
        else:
            label = "Other Video"
            group = "other"

        video_entries.append((f, group, label))

    def _sort_key(item: tuple[BundleFileEntry, str, str]) -> tuple[int, str, str]:
        f, group, label = item
        rank = 0 if group == "field" else (1 if group == "limelight" else 2)
        return (rank, label.lower(), f.original_filename.lower())

    video_entries.sort(key=_sort_key)

    bundle_seg = quote(manifest.bundle_id, safe="")
    out: list[dict[str, Any]] = []
    for f, group, label in video_entries:
        norm_rel = f.relative_path.replace("\\", "/")
        ext = Path(f.original_filename or norm_rel).suffix.lower()
        encoded_rel = quote(norm_rel, safe="/")
        out.append(
            {
                "relative_path": norm_rel,
                "filename": f.original_filename,
                "source_group": group,
                "source_label": label,
                "size_bytes": f.size_bytes,
                "playable": ext in NATIVE_BROWSER_EXTENSIONS,
                "is_avi_only": ext == ".avi",
                "url": f"/api/video/{bundle_seg}/{encoded_rel}",
                "camera_view": f.camera_view,
                "title_card_seconds": f.title_card_seconds,
                "duration_seconds": f.duration_seconds,
            }
        )
    return out


class DebriefAgentController:
    """Owns background sync engine, local bundle catalog, and SSE update subscribers."""

    def __init__(self, config: DebriefConfig) -> None:
        self.config = config
        Path(config.archive_root).mkdir(parents=True, exist_ok=True)
        Path(config.data_dir).mkdir(parents=True, exist_ok=True)
        self._sse_subscribers: set[asyncio.Queue[tuple[str, str] | None]] = set()
        self.sync_engine = DebriefSyncEngine(
            config,
            on_catalog_changed=self.notify_catalog_changed,
            on_state_changed=self.notify_status_changed,
        )
        self._sync_task: asyncio.Task[None] | None = None

    @property
    def store(self) -> BundleStore:
        return self.sync_engine.store

    def _publish_sse(self, event_name: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data)
        for q in list(self._sse_subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait((event_name, payload))
            except asyncio.QueueFull:
                pass

    def notify_catalog_changed(self) -> None:
        self._publish_sse("catalog_updated", {"ts": utc_now().isoformat()})

    def notify_status_changed(self) -> None:
        self._publish_sse(
            "status_updated",
            {
                "ts": utc_now().isoformat(),
                "link_state": self.sync_engine.link_state,
                "last_error": self.sync_engine.last_error,
            },
        )

    def close_sse_subscribers(self) -> None:
        for q in list(self._sse_subscribers):
            while q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass

    async def start_background_workers(self) -> None:
        if self._sync_task is None or self._sync_task.done():
            self._sync_task = asyncio.create_task(self.sync_engine.run(), name="debrief-sync")

    async def stop_background_workers(self) -> None:
        self.close_sse_subscribers()
        self.sync_engine.stop()
        if self._sync_task is not None and not self._sync_task.done():
            self._sync_task.cancel()
            try:
                await self._sync_task
            except (asyncio.CancelledError, Exception):
                pass
            self._sync_task = None


def create_app(
    config: DebriefConfig | None = None,
    *,
    start_workers: bool = True,
    controller: DebriefAgentController | None = None,
) -> FastAPI:
    """Create the loopback-only Debrief Video Browser FastAPI application."""
    cfg = config or DebriefConfig()
    ctrl = controller or DebriefAgentController(cfg)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if start_workers:
            await ctrl.start_background_workers()
        try:
            yield
        finally:
            await ctrl.stop_background_workers()

    app = FastAPI(
        title="Team 118 MARS Debrief Video Browser",
        version=__version__,
        lifespan=lifespan,
    )
    app.add_middleware(RequestGuardMiddleware)

    def require_local_debrief(request: Request) -> None:
        client_host = request.client.host if request.client else None
        if not is_loopback_client(client_host):
            raise HTTPException(
                status_code=403,
                detail="Debrief Video Browser is restricted to local loopback connections only",
            )

    local_only = [Depends(require_local_debrief)]

    @app.get("/api/health", dependencies=local_only)
    async def health() -> dict[str, Any]:
        free_bytes, total_bytes = await asyncio.to_thread(ctrl.sync_engine.disk_metrics)
        return {
            "status": "ok",
            "service": "debrief-agent",
            "version": __version__,
            "device_id": ctrl.config.device_id,
            "label": ctrl.config.label,
            "unit_number": ctrl.config.unit_number,
            "link_state": ctrl.sync_engine.link_state,
            "cart_active_event": ctrl.sync_engine.cart_active_event,
            "archive_root": str(ctrl.store.root),
            "disk_free_bytes": free_bytes,
            "disk_total_bytes": total_bytes,
            "evicted_count": ctrl.sync_engine.evicted_count,
            "last_error": ctrl.sync_engine.last_error,
        }

    @app.get("/api/diagnostics/bundle", dependencies=local_only)
    async def diagnostics_bundle() -> dict[str, Any]:
        free_bytes, total_bytes = await asyncio.to_thread(ctrl.sync_engine.disk_metrics)
        log_file = (Path(ctrl.config.log_dir) / "debrief-agent.log") if ctrl.config.log_dir else None
        log_tail = await asyncio.to_thread(tail_log_file, log_file, 200)
        return {
            "service": "debrief-agent",
            "version": __version__,
            "device_id": ctrl.config.device_id,
            "label": ctrl.config.label,
            "unit_number": ctrl.config.unit_number,
            "link_state": ctrl.sync_engine.link_state,
            "cart_active_event": ctrl.sync_engine.cart_active_event,
            "last_synced_bundle_id": ctrl.sync_engine.last_synced_bundle_id,
            "last_error": ctrl.sync_engine.last_error,
            "archive_root": str(ctrl.store.root),
            "disk_free_bytes": free_bytes,
            "disk_total_bytes": total_bytes,
            "evicted_count": ctrl.sync_engine.evicted_count,
            "config": ctrl.config.to_public_dict(),
            "log_tail": log_tail,
        }

    def _filtered_local_bundles() -> list[MatchManifest]:
        bundles = ctrl.store.list_bundles()
        out: list[MatchManifest] = []
        for m in bundles:
            if not m.files:
                continue
            if m.bundle_kind in ("staged", "unsorted"):
                continue
            if not ctrl.config.include_test_runs and m.bundle_kind != "match":
                continue
            out.append(m)
        return out

    def _build_events_payload() -> dict[str, Any]:
        active_event = ctrl.sync_engine.cart_active_event
        grouped: dict[str, dict[str, Any]] = {}
        for m in _filtered_local_bundles():
            bdir = ctrl.store.bundle_path(m.event_dir, m.match_dir)
            videos = classify_video_sources(m, bundle_dir=bdir)
            total_bytes = sum(f.size_bytes for f in m.files)
            latest_ts = m.created_at
            entry = grouped.get(m.event_dir)
            if entry is None:
                grouped[m.event_dir] = {
                    "event_dir": m.event_dir,
                    "event_code": m.event_code,
                    "season_year": m.season_year,
                    "match_count": 1,
                    "video_count": len(videos),
                    "total_bytes": total_bytes,
                    "latest_match_at": latest_ts,
                }
            else:
                entry["match_count"] += 1
                entry["video_count"] += len(videos)
                entry["total_bytes"] += total_bytes
                if latest_ts > entry["latest_match_at"]:
                    entry["latest_match_at"] = latest_ts

        events_sorted = sorted(
            grouped.values(),
            key=lambda e: (e["event_dir"] == active_event, e["latest_match_at"]),
            reverse=True,
        )
        for ev in events_sorted:
            ev["latest_match_at"] = ev["latest_match_at"].isoformat()

        return {
            "archive_root": str(ctrl.store.root),
            "active_event_dir": active_event,
            "events": events_sorted,
        }

    @app.get("/api/events", dependencies=local_only)
    async def list_events() -> dict[str, Any]:
        return await asyncio.to_thread(_build_events_payload)

    def _build_event_matches_payload(
        event_dir: str,
        sort: Literal["newest", "match"],
    ) -> dict[str, Any]:
        matches = [m for m in _filtered_local_bundles() if m.event_dir == event_dir]
        if sort == "match":
            matches.sort(
                key=lambda m: (
                    _MATCH_TYPE_ORDER.get(m.match_type or "", 9),
                    m.match_number or 0,
                    m.created_at,
                )
            )
        else:
            matches.sort(
                key=lambda m: (
                    m.created_at,
                    m.updated_at,
                    _MATCH_TYPE_ORDER.get(m.match_type or "", -1),
                    m.match_number or 0,
                ),
                reverse=True,
            )

        items: list[dict[str, Any]] = []
        for m in matches:
            bdir = ctrl.store.bundle_path(m.event_dir, m.match_dir)
            videos = classify_video_sources(m, bundle_dir=bdir)
            has_logs = any(f.category in ("robot_log", "hoot_log", "ds_log") for f in m.files)
            items.append(
                {
                    "bundle_id": m.bundle_id,
                    "event_dir": m.event_dir,
                    "event_code": m.event_code,
                    "season_year": m.season_year,
                    "match_type": m.match_type,
                    "match_number": m.match_number,
                    "display_name": m.display_name,
                    "created_at": m.created_at.isoformat(),
                    "updated_at": m.updated_at.isoformat(),
                    "has_robot_logs": has_logs,
                    "video_count": len(videos),
                    "videos": videos,
                }
            )

        return {
            "event_dir": event_dir,
            "sort": sort,
            "matches": items,
        }

    @app.get("/api/events/{event_dir}/matches", dependencies=local_only)
    async def list_event_matches(
        event_dir: str,
        sort: Literal["newest", "match"] = "newest",
    ) -> dict[str, Any]:
        return await asyncio.to_thread(_build_event_matches_payload, event_dir, sort)

    def _resolve_video_file(bundle_id: str, file_path: str) -> tuple[Path, str, int, int, float]:
        found = ctrl.store.get_bundle(bundle_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Match not found")
        bundle_dir, manifest = found
        if manifest.bundle_kind in ("staged", "unsorted"):
            raise HTTPException(status_code=404, detail="Match not found")
        if not ctrl.config.include_test_runs and manifest.bundle_kind != "match":
            raise HTTPException(status_code=404, detail="Match not found")

        try:
            target = ctrl.store.file_path(bundle_dir, file_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=404, detail="Video not found") from exc

        norm_rel = file_path.replace("\\", "/").strip("/")
        allowed_rels = {
            entry.relative_path.replace("\\", "/").strip("/")
            for entry in manifest.files
            if Path(entry.original_filename or entry.relative_path).suffix.lower() in VIDEO_EXTENSIONS
        }
        if norm_rel not in allowed_rels or not target.is_file():
            raise HTTPException(status_code=404, detail="Video not found")

        ext = target.suffix.lower()
        mime = _MEDIA_TYPE_MAP.get(ext) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        st = target.stat()
        return target, mime, st.st_size, st.st_mtime_ns, st.st_mtime

    async def _build_video_response(
        request: Request, bundle_id: str, file_path: str, *, is_head: bool
    ) -> Response:
        target, mime, file_size, mtime_ns, mtime_sec = await asyncio.to_thread(
            _resolve_video_file, bundle_id, file_path
        )
        etag = f'"{file_size}-{mtime_ns}"'
        last_modified = formatdate(mtime_sec, usegmt=True)
        cache_headers = {
            "ETag": etag,
            "Last-Modified": last_modified,
            "Cache-Control": "private, no-cache",
        }
        range_hdr = request.headers.get("range")
        if not range_hdr:
            inm = request.headers.get("if-none-match")
            if inm is not None:
                tokens = [t.strip() for t in inm.split(",") if t.strip()]
                matched = any(
                    t == "*" or t == etag or (t.startswith("W/") and t[2:].strip() == etag)
                    for t in tokens
                )
                if matched:
                    return Response(status_code=304, headers=cache_headers)
            else:
                ims = request.headers.get("if-modified-since")
                if ims:
                    try:
                        ims_dt = parsedate_to_datetime(ims)
                        if int(mtime_sec) <= int(ims_dt.timestamp()):
                            return Response(status_code=304, headers=cache_headers)
                    except (TypeError, ValueError, OverflowError):
                        pass
        if range_hdr:
            try:
                start, end = _parse_byte_range(range_hdr, file_size)
            except ValueError as exc:
                return JSONResponse(
                    {"detail": str(exc)},
                    status_code=416,
                    headers={"Content-Range": f"bytes */{file_size}"},
                )
            length = (end - start) + 1
            headers = {
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(length),
                **cache_headers,
            }
            if is_head:
                return Response(status_code=206, media_type=mime, headers=headers)

            def _iter_slice():
                with open(target, "rb") as handle:
                    handle.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = handle.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk

            return StreamingResponse(_iter_slice(), status_code=206, media_type=mime, headers=headers)

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            **cache_headers,
        }
        if is_head:
            return Response(status_code=200, media_type=mime, headers=headers)

        def _iter_full():
            with open(target, "rb") as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(_iter_full(), status_code=200, media_type=mime, headers=headers)

    @app.get("/api/video/{bundle_id}/{file_path:path}", dependencies=local_only)
    async def stream_video_get(bundle_id: str, file_path: str, request: Request) -> Response:
        return await _build_video_response(request, bundle_id, file_path, is_head=False)

    @app.head("/api/video/{bundle_id}/{file_path:path}", dependencies=local_only)
    async def stream_video_head(bundle_id: str, file_path: str, request: Request) -> Response:
        return await _build_video_response(request, bundle_id, file_path, is_head=True)

    @app.post("/api/sync", dependencies=local_only)
    async def trigger_sync() -> dict[str, Any]:
        pulled = await ctrl.sync_engine.sync_once()
        return {
            "pulled": pulled,
            "link_state": ctrl.sync_engine.link_state,
            "last_error": ctrl.sync_engine.last_error,
        }

    @app.get("/api/stream", dependencies=local_only)
    async def catalog_events_stream(request: Request) -> StreamingResponse:
        q: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue(maxsize=16)
        ctrl._sse_subscribers.add(q)

        async def _event_gen():
            try:
                yield f"event: ready\ndata: {json.dumps({'version': __version__})}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=15.0)
                        if item is None:
                            break
                        event_name, payload = item
                        yield f"event: {event_name}\ndata: {payload}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                ctrl._sse_subscribers.discard(q)

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    dist_dir = _resolve_player_dist(ctrl.config)
    if dist_dir is not None:
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False, dependencies=local_only)
        async def spa_fallback(full_path: str) -> Response:
            if full_path.startswith("api/"):
                return JSONResponse({"detail": "Not found"}, status_code=404)
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_relative_to(dist_dir.resolve()) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist_dir / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Team 118 MARS Debrief Agent & Video Browser")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg = load_debrief_config(args.config)
    if args.host:
        cfg.player_host = args.host
    if args.port:
        cfg.player_port = args.port

    configure_logging("debrief-agent", Path(cfg.log_dir) if cfg.log_dir else None)

    app = create_app(cfg, start_workers=True)
    uvicorn.run(app, host=cfg.player_host, port=cfg.player_port, log_level="info", log_config=None)


if __name__ == "__main__":
    main()
