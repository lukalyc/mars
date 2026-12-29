"""State models, status types, and constants shared across CartRuntimeState mixins."""

from __future__ import annotations

import sys
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, Literal

from frc_match_core import FileCategory, SortConfidence, StagedRunGroup, UpdateWorkflowState
from frc_match_core.models import utc_now
from frc_match_core.parser import MatchType
from pydantic import BaseModel, Field

CardStatus = Literal["idle", "transferring", "attention", "complete", "error"]
DeviceStatus = Literal[
    "idle",
    "connecting",
    "flushing",
    "transferring",
    "complete",
    "attention",
    "error",
]
ShuttleState = Literal["disconnected", "syncing", "synced", "ejecting", "safe_to_pull", "error"]
STAGING_BUNDLE_ID = "_STAGING_INBOX"
DEBRIEF_ONLINE_TTL_SECONDS = 8.0


def _state_mod() -> Any:
    return sys.modules.get("cart_hub.state")


def _state_time() -> Any:
    """Resolve `time` via `cart_hub.state` so runtime monkeypatches stay effective."""
    mod = _state_mod()
    return getattr(mod, "time", time) if mod is not None else time


class DeviceTransferState(BaseModel):
    """Per-device live connection and transfer status for the Cart touchscreen."""

    id: str
    name: str
    kind: Literal["roborio", "limelight", "media", "shuttle"]
    status: DeviceStatus = "idle"
    connected: bool = False
    detail: str = "Waiting for connection"
    current_file: str | None = None
    progress_pct: float = 0.0
    speed_mbps: float = 0.0
    eta_seconds: float | None = None
    bytes_done: int = 0
    bytes_total: int = 0
    files_completed: int = 0
    error: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class DebriefDeviceState(BaseModel):
    """Live sync state for a cart-docked flight crew debrief tablet (e.g., Windows 11 x86-64 tablet)."""

    device_id: str
    label: str
    ip: str | None = None
    connected: bool = True
    status: Literal["idle", "syncing", "ready", "error", "unplugged"] = "idle"
    synced_bundle_id: str | None = None
    synced_display_name: str | None = None
    progress_pct: float = 0.0
    files_synced: int = 0
    ready_to_unplug: bool = False
    detail: str = "Docked · Waiting for match bundle"
    last_seen_at: datetime = Field(default_factory=utc_now)
    disk_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    evicted_count: int = 0
    agent_version: str | None = None


class RecentArrival(BaseModel):
    """Recent file arrival shown on the Cart Live screen for glanceable confirmation."""

    id: str
    bundle_id: str
    bundle_display_name: str
    event_code: str
    relative_path: str
    filename: str
    category: FileCategory
    sort_confidence: SortConfidence
    sort_reason: str | None = None
    suggested_match_label: str | None = None
    captured_at: datetime | None = None
    arrived_at: datetime = Field(default_factory=utc_now)


class ActiveMatchSession(BaseModel):
    """Tracks which match incoming Limelight and Field Video files belong to."""

    mode: Literal["idle", "provisional", "active"] = "idle"
    bundle_id: str | None = None
    event_code: str = "TXHOU"
    season_year: int = Field(default_factory=lambda: datetime.now(timezone.utc).year)
    match_type: MatchType | None = None
    match_number: int | None = None
    display_name: str = "UNSET"
    started_at: datetime | None = None
    provisional_timeout_minutes: int = 20
    manual_override: bool = False
    source: Literal["manual", "ds_fms", "provisional", "idle"] = "idle"
    replay_number: int | None = None


class CartLiveStatus(BaseModel):
    """Complete snapshot pushed over `/ws/status` and returned by `GET /api/status`."""

    team_number: int = 118
    event_code: str = "TXHOU"
    active_event_source: Literal["pit", "cart", "default"] = "default"
    active_event_name: str | None = None
    schedule_synced_at: datetime | None = None
    schedule_status: Literal["fresh", "stale", "missing"] = "missing"
    schedule_match_count: int = 0
    needs_review_count: int = 0
    test_run_count: int = 0
    staged_file_count: int = 0
    unsorted_file_count: int = 0
    staged_runs: list[StagedRunGroup] = Field(default_factory=list)
    recent_arrivals: list[RecentArrival] = Field(default_factory=list)
    session: ActiveMatchSession = Field(default_factory=ActiveMatchSession)

    robot_card_status: CardStatus = "idle"
    robot_safe_to_power_off: bool = False
    robot_devices: list[DeviceTransferState] = Field(default_factory=list)

    media_card_status: CardStatus = "idle"
    media_safe_to_unplug: bool = False
    media_device: DeviceTransferState = Field(
        default_factory=lambda: DeviceTransferState(
            id="media", name="Field Video", kind="media", detail="Plug in tablet / SD / SSD"
        )
    )

    shuttle_state: ShuttleState = "disconnected"
    shuttle_device: DeviceTransferState = Field(
        default_factory=lambda: DeviceTransferState(
            id="shuttle", name="Shuttle SSD", kind="shuttle", detail="Insert FRC_SHUTTLE drive"
        )
    )
    shuttle_mirrored_matches: int = 0

    pit_connected: bool = False
    pit_status_text: str = "Plug into Pit Ethernet"
    pit_last_sync_at: datetime | None = None
    unsynced_pit_bundles: int = 0

    ds_connected: bool = False
    ds_ip: str | None = None
    ds_logs_ingested: int = 0
    ds_status: Literal["idle", "syncing", "ready", "error", "disconnected"] = "disconnected"
    ds_pending_files: int = 0
    ds_latest_fms_match: str | None = None
    ds_batch_in_progress: bool = False

    debrief_devices: list[DebriefDeviceState] = Field(default_factory=list)
    debrief_any_ready: bool = False
    debrief_ready_labels: list[str] = Field(default_factory=list)

    ffmpeg_available: bool = False
    ffmpeg_active_file: str | None = None
    ffmpeg_pending_count: int = 0
    ffmpeg_pending_bundles: list[str] = Field(default_factory=list)
    ffmpeg_last_error: str | None = None

    match_count: int = 0
    disk_cart_free_gb: float = 0.0
    disk_cart_total_gb: float = 0.0
    disk_cart_low: bool = False
    disk_shuttle_free_gb: float | None = None
    disk_shuttle_total_gb: float | None = None
    disk_shuttle_low: bool = False

    audio_chimes: bool = True
    app_version: str = "0.0.0"
    install_managed: bool = False
    update_state: UpdateWorkflowState = "idle"
    update_available_version: str | None = None
    update_release_notes: str = ""
    update_asset_size_mb: float | None = None
    update_detail: str = ""
    update_error: str | None = None
    update_dismissed: bool = False
    update_progress_pct: float | None = None
    updated_at: datetime = Field(default_factory=utc_now)


BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]
