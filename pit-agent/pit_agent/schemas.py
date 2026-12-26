"""WebSocket hub and Pydantic request models for the Pit Agent API."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import WebSocket
from frc_match_core import BundleKind, DriveApprovalState
from pydantic import BaseModel, Field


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
