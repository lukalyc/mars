"""Live state models, Active Match Session machine, and WebSocket broadcast coordination."""

from __future__ import annotations

import asyncio
import json
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from frc_match_core import (
    ActiveEventState,
    BundleEditOp,
    BundleFileEntry,
    BundleStore,
    EventScheduleSnapshot,
    FileCategory,
    MatchManifest,
    ParsedMatchHint,
    ParsedWpilog,
    RecentMatchFileRef,
    SortConfidence,
    SortDecision,
    StagedFileItem,
    StagedRunGroup,
    TransferLedger,
    UpdateWorkflowState,
    atomic_write_json,
    compute_drive_approval,
    decide_file_bundle,
    extract_anchor_windows,
    get_installed_version,
    group_staged_runs,
    is_managed_install,
    is_plausible_capture_time,
    normalize_event_name,
    parse_manual_match_label,
    read_ota_progress,
    resolve_edit_op_target_dirs,
    save_yaml_dict,
    validate_event_code,
)
from frc_match_core.models import BundleKind, utc_now
from frc_match_core.parser import MatchType
from frc_match_core.storage import _SPECIAL_EVENT_DIRS, WARN_FREE_CART_GB
from pydantic import BaseModel, Field

from .config import CartConfig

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


class CartRuntimeState:
    """Shared coordinator holding store, ledger, live device states, and session transitions."""

    def __init__(
        self,
        config: CartConfig,
        store: BundleStore,
        ledger: TransferLedger,
        config_path: Path | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.store = store
        self.ledger = ledger
        self.session_lock = asyncio.Lock()
        self.shuttle_sync_event = asyncio.Event()
        self.limelight_probe_event = asyncio.Event()
        self.robot_connect_gen: int = 0
        self.limelight_probed_gen: dict[str, int] = {}
        self._robot_batch_in_progress: bool = False

        self.roborio_state = DeviceTransferState(
            id="roborio",
            name=f"roboRIO ({config.roborio_host})",
            kind="roborio",
            detail="Waiting for robot tether",
        )
        self.limelight_states: dict[str, DeviceTransferState] = {
            ll.name: DeviceTransferState(
                id=f"ll:{ll.name}",
                name=f"{ll.name} ({ll.host})",
                kind="limelight",
                detail="Waiting for robot tether",
            )
            for ll in config.limelights
        }
        self.media_state = DeviceTransferState(
            id="media",
            name="Field Video",
            kind="media",
            detail="Plug in tablet / SD / SSD",
        )
        self.shuttle_state_obj: ShuttleState = "disconnected"
        self.shuttle_device = DeviceTransferState(
            id="shuttle",
            name="Shuttle SSD",
            kind="shuttle",
            detail="Insert FRC_SHUTTLE drive",
        )
        self.shuttle_mount_root: Path | None = None

        self.active_event_path = Path(self.config.data_dir) / "active_event.json"
        self.active_event: ActiveEventState = self._load_active_event_from_disk()
        self.session = ActiveMatchSession(
            event_code=self.active_event.event_code,
            season_year=self.active_event.season_year,
            display_name="UNSET",
        )
        self.schedule_path = Path(self.config.data_dir) / "tba_schedule.json"
        self.schedule: EventScheduleSnapshot | None = self._load_schedule_from_disk()
        self.recent_arrivals: list[RecentArrival] = []
        self._event_manually_set: bool = self.active_event.source in ("pit", "cart")
        self.pit_last_sync_at: datetime | None = None
        self.pit_last_seen_mono: float = 0.0
        self.ds_last_seen_mono: float = 0.0
        self.ds_ip: str | None = None
        self.ds_logs_ingested: int = 0
        self.debrief_devices: dict[str, DebriefDeviceState] = {}
        self.debrief_last_seen_mono: dict[str, float] = {}

        self.ffmpeg_available: bool = False
        self.ffmpeg_active_file: str | None = None
        self.ffmpeg_pending_count: int = 0
        self.ffmpeg_pending_bundles: list[str] = []
        self.ffmpeg_pending_files: set[tuple[str, str]] = set()
        self.ffmpeg_last_error: str | None = None

        self.app_version: str = get_installed_version(config.install_root)
        self.install_managed: bool = is_managed_install(config.install_root)
        self.update_state: UpdateWorkflowState = "idle"
        self.update_available_version: str | None = None
        self.update_requested_version: str | None = None
        # IP of the Pit that offered the current update / that the touchscreen confirmation is bound to
        self.update_offer_ip: str | None = None
        self.update_confirmed_ip: str | None = None
        self.update_release_notes: str = ""
        self.update_asset_size_mb: float | None = None
        self.update_detail: str = ""
        self.update_error: str | None = None
        self.update_dismissed_version: str | None = None

        self._broadcast_cb: BroadcastFn | None = None
        self._last_broadcast_mono = 0.0
        self._last_broadcast_payload: dict[str, Any] | None = None
        self._notify_lock = asyncio.Lock()
        self._deferred_notify_task: asyncio.Task[None] | None = None
        self._disk_usage_cache: (
            tuple[float, float, float, bool, float | None, float | None, bool] | None
        ) = None
        self._disk_usage_gen: int = 0

    def invalidate_disk_usage_cache(self) -> None:
        self._disk_usage_gen += 1
        self._disk_usage_cache = None

    def set_broadcast_callback(self, cb: BroadcastFn) -> None:
        self._broadcast_cb = cb

    async def cancel_pending_notify(self) -> None:
        task = self._deferred_notify_task
        self._deferred_notify_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def trigger_limelight_probe(self, *, bump_connect_gen: bool = False) -> None:
        """Wake LimelightWorker immediately; optionally require a fresh post-connect probe."""
        if bump_connect_gen:
            self.robot_connect_gen += 1
        self.limelight_probe_event.set()

    def mark_limelight_probed(self, ll_name: str, probe_gen: int) -> None:
        """Record that enabled Limelight ``ll_name`` completed a probe for ``probe_gen``."""
        prev = self.limelight_probed_gen.get(ll_name, -1)
        if probe_gen > prev:
            self.limelight_probed_gen[ll_name] = probe_gen

    def rebuild_limelight_states(self) -> None:
        existing = self.limelight_states
        self.limelight_states = {
            ll.name: existing.get(
                ll.name,
                DeviceTransferState(
                    id=f"ll:{ll.name}",
                    name=f"{ll.name} ({ll.host})",
                    kind="limelight",
                    detail="Waiting for robot tether",
                ),
            )
            for ll in self.config.limelights
        }
        active_names = {ll.name for ll in self.config.limelights}
        self.limelight_probed_gen = {
            name: gen for name, gen in self.limelight_probed_gen.items() if name in active_names
        }
        self.roborio_state.name = f"roboRIO ({self.config.roborio_host})"

    def mark_pit_seen(self, sync_completed: bool = False) -> None:
        self.pit_last_seen_mono = time.monotonic()
        if sync_completed:
            self.pit_last_sync_at = utc_now()

    def mark_ds_seen(self, ip: str) -> None:
        self.ds_last_seen_mono = time.monotonic()
        self.ds_ip = ip

    def _prune_debrief_devices(self, now_mono: float, *, keep_device_id: str | None = None) -> None:
        stale_ids = [
            dev_id
            for dev_id in list(self.debrief_devices.keys())
            if dev_id != keep_device_id
            and dev_id in self.debrief_last_seen_mono
            and (now_mono - self.debrief_last_seen_mono[dev_id]) > 3600.0
        ]
        for dev_id in stale_ids:
            self.debrief_devices.pop(dev_id, None)
            self.debrief_last_seen_mono.pop(dev_id, None)

        while len(self.debrief_devices) > 16:
            candidates = [d for d in self.debrief_devices if d != keep_device_id]
            if not candidates:
                break
            oldest_id = min(candidates, key=lambda d: self.debrief_last_seen_mono.get(d, 0.0))
            self.debrief_devices.pop(oldest_id, None)
            self.debrief_last_seen_mono.pop(oldest_id, None)

    def update_debrief_device(
        self,
        *,
        device_id: str,
        label: str,
        ip: str | None,
        status: Literal["idle", "syncing", "ready", "error", "unplugged"],
        synced_bundle_id: str | None = None,
        synced_display_name: str | None = None,
        progress_pct: float = 0.0,
        files_synced: int = 0,
        detail: str = "",
        disk_free_bytes: int | None = None,
        disk_total_bytes: int | None = None,
        evicted_count: int = 0,
        agent_version: str | None = None,
    ) -> DebriefDeviceState:
        now_mono = time.monotonic()
        self.debrief_last_seen_mono[device_id] = now_mono
        existing = self.debrief_devices.get(device_id)
        ready = status == "ready"
        dev = DebriefDeviceState(
            device_id=device_id,
            label=label or device_id,
            ip=ip,
            connected=True,
            status=status,
            synced_bundle_id=synced_bundle_id,
            synced_display_name=synced_display_name,
            progress_pct=round(progress_pct, 1),
            files_synced=files_synced,
            ready_to_unplug=ready,
            detail=detail or ("Ready to grab for debrief" if ready else "Syncing match bundle..."),
            last_seen_at=utc_now(),
            disk_free_bytes=(
                disk_free_bytes
                if disk_free_bytes is not None
                else (existing.disk_free_bytes if existing else None)
            ),
            disk_total_bytes=(
                disk_total_bytes
                if disk_total_bytes is not None
                else (existing.disk_total_bytes if existing else None)
            ),
            evicted_count=evicted_count if evicted_count else (existing.evicted_count if existing else 0),
            agent_version=agent_version or (existing.agent_version if existing else None),
        )
        self.debrief_devices[device_id] = dev
        self._prune_debrief_devices(now_mono, keep_device_id=device_id)
        return dev

    def touch_debrief_seen(self, device_id: str) -> None:
        """Refresh keepalive timestamp for an active debrief device during file streaming."""
        if not device_id or device_id not in self.debrief_devices:
            return
        self.debrief_last_seen_mono[device_id] = time.monotonic()

    async def _flush_deferred_notify(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            self._deferred_notify_task = None
            await self.notify(force=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._deferred_notify_task = None

    async def notify(self, force: bool = False) -> None:
        """Broadcast live status snapshot, coalescing high-frequency chunk updates and skipping unchanged snapshots."""
        if self._broadcast_cb is None:
            return
        now = time.monotonic()
        if not force and self._last_broadcast_mono > 0.0 and (now - self._last_broadcast_mono) < 0.12:
            if self._deferred_notify_task is None or self._deferred_notify_task.done():
                delay = max(0.01, 0.12 - (now - self._last_broadcast_mono))
                self._deferred_notify_task = asyncio.create_task(self._flush_deferred_notify(delay))
            return
        if self._deferred_notify_task is not None and not self._deferred_notify_task.done():
            cur_task = asyncio.current_task()
            if self._deferred_notify_task is not cur_task:
                self._deferred_notify_task.cancel()
                self._deferred_notify_task = None
        async with self._notify_lock:
            snapshot = await self.build_live_status()
            payload = snapshot.model_dump(mode="json")
            comparable = {k: v for k, v in payload.items() if k != "updated_at"}
            if self._last_broadcast_payload == comparable:
                return
            self._last_broadcast_mono = time.monotonic()
            self._last_broadcast_payload = comparable
            await self._broadcast_cb(payload)

    def _load_active_event_from_disk(self) -> ActiveEventState:
        if self.active_event_path.is_file():
            try:
                raw = json.loads(self.active_event_path.read_text(encoding="utf-8"))
                return ActiveEventState.model_validate(raw)
            except Exception:
                pass
        return ActiveEventState(
            event_code=self.config.default_event_code,
            season_year=datetime.now(timezone.utc).year,
            source="default",
        )

    def _save_active_event_to_disk(self) -> None:
        self.active_event_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.active_event_path, self.active_event.model_dump(mode="json"))

    @property
    def active_match_label(self) -> str | None:
        if (
            self.session.mode == "active"
            and self.session.match_type is not None
            and self.session.match_number is not None
        ):
            return f"{self.session.match_type}{self.session.match_number}"
        return None

    def _load_schedule_from_disk(self) -> EventScheduleSnapshot | None:
        if not self.schedule_path.is_file():
            return None
        try:
            raw = json.loads(self.schedule_path.read_text(encoding="utf-8"))
            return EventScheduleSnapshot.model_validate(raw)
        except Exception:
            return None

    async def set_schedule_snapshot(self, snapshot: EventScheduleSnapshot) -> None:
        """Persist and apply a TBA event schedule pushed from Pit or Shuttle."""
        snap = snapshot.model_copy(update={"pushed_to_cart_at": utc_now()})
        self.schedule = snap
        self.schedule_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.schedule_path, snap.model_dump(mode="json"))
        if (
            not self._event_manually_set
            and not self.session.manual_override
            and snap.active_event_code
            and snap.active_event_code != "TEST"
        ):
            self.session.event_code = snap.active_event_code
            self.session.season_year = snap.season_year
        await self.notify(force=True)

    async def set_active_event(
        self,
        event_code: str,
        *,
        season_year: int | None = None,
        source: Literal["manual", "fms_auto", "tba_auto", "pit", "cart", "default"] = "cart",
        updated_at: datetime | None = None,
    ) -> None:
        yr = season_year or self.active_event.season_year or datetime.now(timezone.utc).year
        clean = normalize_event_name(event_code, season_year=yr)
        mapped_source: Literal["pit", "cart", "default"] = (
            "pit" if source == "pit" else ("default" if source == "default" else "cart")
        )
        async with self.session_lock:
            self.active_event = ActiveEventState(
                event_code=clean,
                season_year=yr,
                updated_at=updated_at or utc_now(),
                source=mapped_source,
            )
            self._save_active_event_to_disk()
            self.session.event_code = clean
            self.session.season_year = yr
            if self.session.mode == "active" and self.session.match_type and self.session.match_number is not None:
                self.session.bundle_id = f"{yr}_{clean}_{self.session.match_type}{self.session.match_number}"
            if mapped_source in ("pit", "cart"):
                self._event_manually_set = True
                self.config.default_event_code = clean
                if self.config_path is not None:
                    save_yaml_dict(
                        self.config_path,
                        self.config.model_dump(mode="json"),
                    )
        await self.notify(force=True)

    async def apply_pit_active_event(self, ev_state: ActiveEventState) -> bool:
        """Unconditionally inherit Pit's authoritative Active Event when connected."""
        async with self.session_lock:
            raw_code = (ev_state.event_code or "").strip()
            if not raw_code:
                return False
            inc_ts = (
                ev_state.updated_at
                if ev_state.updated_at.tzinfo
                else ev_state.updated_at.replace(tzinfo=timezone.utc)
            )
            clean = normalize_event_name(raw_code, season_year=ev_state.season_year)
            changed = (
                clean != self.active_event.event_code
                or ev_state.season_year != self.active_event.season_year
                or self.active_event.source != "pit"
            )
            self.active_event = ActiveEventState(
                event_code=clean,
                season_year=ev_state.season_year,
                updated_at=inc_ts,
                source="pit",
            )
            config_changed = self.config.default_event_code != clean
            if changed or config_changed:
                self._save_active_event_to_disk()
            self.session.event_code = clean
            self.session.season_year = ev_state.season_year
            if self.session.mode == "active" and self.session.match_type and self.session.match_number is not None:
                self.session.bundle_id = (
                    f"{ev_state.season_year}_{clean}_{self.session.match_type}{self.session.match_number}"
                )
            self._event_manually_set = True
            self.config.default_event_code = clean
            if self.config_path is not None and (changed or config_changed):
                save_yaml_dict(self.config_path, self.config.model_dump(mode="json"))
        if changed:
            await self.notify(force=True)
        return changed

    async def clear_manual_override(self) -> None:
        async with self.session_lock:
            self.session.manual_override = False
            if self.session.mode == "active" and not self.session.bundle_id:
                self.session.mode = "idle"
                self.session.display_name = "UNSET"
                self.session.match_type = None
                self.session.match_number = None
        await self.notify(force=True)

    def ensure_staging_bundle(self) -> tuple[Path, MatchManifest]:
        """Return or create the local Cart staging inbox (`_STAGING/INBOX`)."""
        return self.store.ensure_bundle(
            event_code="_STAGING",
            season_year=self.active_event.season_year,
            match_type=None,
            match_number=None,
            display_name="STAGING",
            event_dir="_STAGING",
            match_dir="INBOX",
            bundle_id=STAGING_BUNDLE_ID,
            bundle_kind="staged",
            drive_approval="pending_review",
        )

    def ensure_unsorted_bundle(self, stamp: str | None = None) -> tuple[Path, MatchManifest]:
        """Return or create a hidden `_UNSORTED` vault bundle (syncs to Pit, never to Drive)."""
        now_utc = utc_now()
        tag = stamp or now_utc.strftime("%Y%m%d_%H%M%S")
        disp = f"Unsorted {now_utc.strftime('%m-%d %H:%M')}"
        return self.store.ensure_bundle(
            event_code="_UNSORTED",
            season_year=self.active_event.season_year,
            match_type=None,
            match_number=None,
            display_name=disp,
            event_dir="_UNSORTED",
            match_dir=tag,
            bundle_id=f"_UNSORTED_{tag}",
            bundle_kind="unsorted",
            drive_approval="local_only",
        )

    def ensure_test_run_bundle(
        self, captured_at: datetime | None = None
    ) -> tuple[Path, MatchManifest]:
        """Return or create a local-only Test Run bundle under the Active Event."""
        ts = captured_at or utc_now()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        ev = self.active_event.event_code
        if ev in _SPECIAL_EVENT_DIRS:
            ev = (
                self.config.default_event_code
                if self.config.default_event_code not in _SPECIAL_EVENT_DIRS
                else "LOCAL"
            )
        yr = self.active_event.season_year
        tag = f"Test_{ts.strftime('%Y%m%d_%H%M%S')}"
        disp = f"Test {ts.strftime('%m-%d %H:%M')}"
        return self.store.ensure_bundle(
            event_code=ev,
            season_year=yr,
            match_type=None,
            match_number=None,
            display_name=disp,
            event_dir=f"{yr}_{ev}",
            match_dir=tag,
            bundle_id=f"{yr}_{ev}_{tag}",
            bundle_kind="test",
            drive_approval="local_only",
        )

    def ensure_active_match_bundle(self) -> tuple[Path, MatchManifest]:
        """Return or create the bundle for the currently selected Active Match."""
        if (
            self.session.mode != "active"
            or self.session.match_type is None
            or self.session.match_number is None
        ):
            raise RuntimeError("No active match set")
        ev = (
            self.session.event_code
            if self.session.event_code and self.session.event_code not in _SPECIAL_EVENT_DIRS
            else self.active_event.event_code
        )
        yr = self.session.season_year or self.active_event.season_year
        disp = f"{self.session.match_type}{self.session.match_number}"
        return self.store.ensure_bundle(
            event_code=ev,
            season_year=yr,
            match_type=self.session.match_type,
            match_number=self.session.match_number,
            display_name=disp,
            event_dir=f"{yr}_{ev}",
            match_dir=disp,
            bundle_id=self.session.bundle_id or f"{yr}_{ev}_{disp}",
            bundle_kind="match",
        )

    def _collect_recent_active_files(
        self,
        window_seconds: int = 300,
        *,
        all_manifests: list[MatchManifest] | None = None,
    ) -> list[RecentMatchFileRef]:
        """Return files ingested into the current Active Match within `window_seconds`."""
        label = self.active_match_label
        if not label:
            return []
        bid = self.session.bundle_id or f"{self.active_event.season_year}_{self.active_event.event_code}_{label}"
        manifest: MatchManifest | None = None
        if all_manifests is not None:
            manifest = next((m for m in all_manifests if m.bundle_id == bid), None)
        else:
            found = self.store.get_bundle(bid)
            if found is not None:
                manifest = found[1]
        if manifest is None:
            return []
        cutoff = utc_now() - timedelta(seconds=window_seconds)
        refs: list[RecentMatchFileRef] = []
        for f in manifest.files:
            ing = f.ingested_at if f.ingested_at.tzinfo else f.ingested_at.replace(tzinfo=timezone.utc)
            if ing >= cutoff:
                refs.append(
                    RecentMatchFileRef(
                        bundle_id=manifest.bundle_id,
                        bundle_display_name=manifest.display_name,
                        relative_path=f.relative_path,
                        original_filename=f.original_filename,
                        category=f.category,
                        ingested_at=ing,
                    )
                )
        return refs

    def recover_interrupted_staging_files(self) -> int:
        """Rewrite orphaned 'Staging for routing' entries left by a crash/restart."""
        found = self.store.get_bundle(STAGING_BUNDLE_ID)
        if found is None or not found[1].files:
            return 0
        bdir, manifest = found
        updated_files: list[BundleFileEntry] = []
        recovered = 0
        for entry in manifest.files:
            if entry.sort_reason == "Staging for routing":
                updated_files.append(
                    entry.model_copy(update={"sort_reason": "Interrupted batch — review match"})
                )
                recovered += 1
            else:
                updated_files.append(entry)
        if recovered:
            manifest.files = updated_files
            manifest.updated_at = utc_now()
            self.store.save_manifest(bdir, manifest)
        return recovered

    def has_unresolved_staged_files(self) -> bool:
        """Return True when `_STAGING_INBOX` holds files awaiting operator triage.

        Ignores files momentarily parked by `RobotLogWorker` ONLY while an in-memory
        batch download is actively running (`_robot_batch_in_progress`).
        """
        found = self.store.get_bundle(STAGING_BUNDLE_ID)
        if found is None or not found[1].files:
            return False
        if getattr(self, "_robot_batch_in_progress", False):
            return any(f.sort_reason != "Staging for routing" for f in found[1].files)
        return True

    def is_file_pending_transcode(self, bundle_id: str, relative_path: str) -> bool:
        """Return True if a specific file is currently queued or actively transcoding."""
        norm_rel = relative_path.replace("\\", "/")
        return (bundle_id, norm_rel) in self.ffmpeg_pending_files

    def list_staged_runs(
        self,
        *,
        all_manifests: list[MatchManifest] | None = None,
    ) -> list[StagedRunGroup]:
        """Group files currently in `_STAGING_INBOX` into clean Run Cards."""
        manifest: MatchManifest | None = None
        if all_manifests is not None:
            manifest = next((m for m in all_manifests if m.bundle_id == STAGING_BUNDLE_ID), None)
        else:
            found = self.store.get_bundle(STAGING_BUNDLE_ID)
            if found is not None:
                manifest = found[1]
        if manifest is None or not manifest.files:
            return []
        items = [
            StagedFileItem(
                relative_path=f.relative_path,
                original_filename=f.original_filename,
                category=f.category,
                source_device=f.source_device,
                size_bytes=f.size_bytes,
                captured_at=f.captured_at,
                ingested_at=f.ingested_at,
                fms_match_label=f.fms_match_label,
                fms_event_code=f.fms_event_code,
                wpilog_was_enabled=f.wpilog_was_enabled,
                wpilog_enabled_seconds=f.wpilog_enabled_seconds,
                wpilog_had_auto=f.wpilog_had_auto,
                wpilog_had_teleop=f.wpilog_had_teleop,
                sort_reason=f.sort_reason,
            )
            for f in manifest.files
        ]
        return group_staged_runs(
            items,
            active_match_label=self.active_match_label,
            recent_active_files=self._collect_recent_active_files(all_manifests=all_manifests),
        )

    async def assign_staged_files(
        self,
        relative_paths: list[str],
        *,
        target_mode: Literal["active", "match", "test", "unsorted"],
        match_label: str | None = None,
        event_code: str | None = None,
        switch_active_match: bool = False,
        also_move_recent_from_bundle_id: str | None = None,
        also_move_recent_paths: list[str] | None = None,
        on_limelight_moved: Callable[[str, BundleFileEntry], Awaitable[Any]] | None = None,
    ) -> MatchManifest | None:
        """Route selected files out of `_STAGING_INBOX` into their final bundle."""
        if not relative_paths:
            return None

        async with self.session_lock:
            yr = self.active_event.season_year
            if target_mode == "unsorted":
                _, tm = self.ensure_unsorted_bundle()
                t_ev, t_type, t_num, t_disp, t_kind = (
                    tm.event_code,
                    None,
                    None,
                    tm.display_name,
                    "unsorted",
                )
                t_ev_dir, t_m_dir = tm.event_dir, tm.match_dir
                sort_reason = "Parked in Unsorted vault"
            elif target_mode == "test":
                _, tm = self.ensure_test_run_bundle()
                t_ev, t_type, t_num, t_disp, t_kind = (
                    tm.event_code,
                    None,
                    None,
                    tm.display_name,
                    "test",
                )
                t_ev_dir, t_m_dir = tm.event_dir, tm.match_dir
                sort_reason = "Saved as Test Run"
            else:
                if target_mode == "active":
                    lbl = self.active_match_label
                    if not lbl:
                        raise ValueError("No Active Match is currently set")
                    parsed_m = parse_manual_match_label(lbl)
                else:
                    if not match_label:
                        raise ValueError("match_label is required")
                    parsed_m = parse_manual_match_label(match_label)
                if parsed_m is None:
                    raise ValueError(f"Invalid match label: {match_label!r}")
                t_type, t_num = parsed_m
                raw_ev = (event_code or "").strip() or None
                explicit_ev: str | None = None
                if raw_ev is not None:
                    norm_req = normalize_event_name(raw_ev, season_year=yr)
                    if norm_req not in _SPECIAL_EVENT_DIRS:
                        explicit_ev = norm_req
                active_ev = (
                    self.active_event.event_code
                    if self.active_event.event_code not in _SPECIAL_EVENT_DIRS
                    else None
                )
                default_ev = (
                    self.config.default_event_code
                    if self.config.default_event_code not in _SPECIAL_EVENT_DIRS
                    else None
                )
                t_ev = normalize_event_name(
                    explicit_ev or active_ev or default_ev or "LOCAL",
                    season_year=yr,
                )
                if t_ev in _SPECIAL_EVENT_DIRS:
                    t_ev = "LOCAL"
                t_disp = f"{t_type}{t_num}"
                t_ev_dir = f"{yr}_{t_ev}"
                t_m_dir = t_disp
                t_kind = "match"
                sort_reason = "Assigned by operator"

            _, target_manifest, moved_pairs = self.store.move_files_batch(
                STAGING_BUNDLE_ID,
                relative_paths,
                target_event_code=t_ev,
                target_season_year=yr,
                target_match_type=t_type,
                target_match_number=t_num,
                target_display_name=t_disp,
                target_bundle_kind=t_kind,  # type: ignore[arg-type]
                target_event_dir=t_ev_dir,
                target_match_dir=t_m_dir,
                sort_confidence="verified",
                sort_reason=sort_reason,
                include_limelight_siblings=True,
            )
            for src_rel, dst_rel in moved_pairs:
                await self.ledger.move_file_records(
                    STAGING_BUNDLE_ID, src_rel, target_manifest.bundle_id, dst_rel
                )

            if target_mode == "match" and switch_active_match and t_type and t_num is not None:
                self.session = ActiveMatchSession(
                    mode="active",
                    bundle_id=target_manifest.bundle_id,
                    event_code=t_ev,
                    season_year=yr,
                    match_type=t_type,
                    match_number=t_num,
                    display_name=t_disp,
                    started_at=utc_now(),
                    provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                    manual_override=True,
                )

            rescued_pairs: list[tuple[str, str]] = []
            if (
                also_move_recent_from_bundle_id
                and also_move_recent_paths
                and also_move_recent_from_bundle_id != target_manifest.bundle_id
            ):
                src_sha_by_rel: dict[str, str] = {}
                src_found = self.store.get_bundle(also_move_recent_from_bundle_id)
                if src_found is not None:
                    src_sha_by_rel = {f.relative_path: f.sha256 for f in src_found[1].files}
                _, target_manifest, rescued_pairs = self.store.move_files_batch(
                    also_move_recent_from_bundle_id,
                    also_move_recent_paths,
                    target_event_code=t_ev,
                    target_season_year=yr,
                    target_match_type=t_type,
                    target_match_number=t_num,
                    target_display_name=t_disp,
                    target_bundle_kind=t_kind,  # type: ignore[arg-type]
                    target_event_dir=t_ev_dir,
                    target_match_dir=t_m_dir,
                    sort_confidence="verified",
                    sort_reason="Moved with match switch",
                    include_limelight_siblings=True,
                )
                dst_sha_by_rel = {f.relative_path: f.sha256 for f in target_manifest.files}
                for src_rel, dst_rel in rescued_pairs:
                    await self.ledger.move_file_records(
                        also_move_recent_from_bundle_id,
                        src_rel,
                        target_manifest.bundle_id,
                        dst_rel,
                    )
                    await self.ledger.record_edit(
                        BundleEditOp(
                            op_id=uuid.uuid4().hex,
                            origin="cart",
                            op_type="move_file",
                            src_bundle_id=also_move_recent_from_bundle_id,
                            src_relative_path=src_rel,
                            file_sha256=src_sha_by_rel.get(src_rel) or dst_sha_by_rel.get(dst_rel),
                            target_bundle_id=target_manifest.bundle_id,
                            target_event_code=t_ev,
                            target_season_year=yr,
                            target_match_type=t_type,
                            target_match_number=t_num,
                            target_display_name=t_disp,
                            target_event_dir=t_ev_dir,
                            target_match_dir=t_m_dir,
                            target_bundle_kind=t_kind,  # type: ignore[arg-type]
                        )
                    )

            self.shuttle_sync_event.set()

        if on_limelight_moved is not None and t_kind in ("match", "test"):
            moved_dsts = {dst for _, dst in moved_pairs} | {dst for _, dst in rescued_pairs}
            for entry in target_manifest.files:
                if entry.relative_path not in moved_dsts:
                    continue
                is_ll_avi = (
                    entry.category == "limelight_video"
                    and entry.original_filename.lower().endswith(".avi")
                )
                is_field_vid = (
                    entry.category == "field_video"
                    and not entry.source_device.endswith(":ffmpeg")
                )
                if is_ll_avi or is_field_vid:
                    await on_limelight_moved(target_manifest.bundle_id, entry)

        await self.notify(force=True)
        return target_manifest

    async def park_all_staged_to_unsorted(self) -> int:
        """Move every remaining file in `_STAGING_INBOX` into `_UNSORTED`."""
        found = self.store.get_bundle(STAGING_BUNDLE_ID)
        if found is None or not found[1].files:
            return 0
        rels = [f.relative_path for f in found[1].files]
        await self.assign_staged_files(rels, target_mode="unsorted")
        return len(rels)

    async def record_arrival(
        self,
        *,
        manifest: MatchManifest,
        relative_path: str,
        filename: str,
        category: FileCategory,
        sort_confidence: SortConfidence,
        sort_reason: str | None = None,
        suggested_match_label: str | None = None,
        captured_at: datetime | None = None,
    ) -> None:
        item = RecentArrival(
            id=uuid.uuid4().hex[:12],
            bundle_id=manifest.bundle_id,
            bundle_display_name=manifest.display_name,
            event_code=manifest.event_code,
            relative_path=relative_path,
            filename=filename,
            category=category,
            sort_confidence=sort_confidence,
            sort_reason=sort_reason,
            suggested_match_label=suggested_match_label,
            captured_at=captured_at,
        )
        self.recent_arrivals = [
            a
            for a in self.recent_arrivals
            if not (a.bundle_id == item.bundle_id and a.relative_path == item.relative_path)
        ]
        self.recent_arrivals.insert(0, item)
        self.recent_arrivals = self.recent_arrivals[:10]
        await self.notify(force=True)

    async def dismiss_arrival(self, arrival_id: str) -> bool:
        before = len(self.recent_arrivals)
        self.recent_arrivals = [a for a in self.recent_arrivals if a.id != arrival_id]
        if len(self.recent_arrivals) != before:
            await self.notify(force=True)
            return True
        return False

    async def _sweep_pending_into_match_locked(self, target_manifest: MatchManifest) -> None:
        """Move any matching `pending` (PROV_*) files into a newly arrived FMS match bundle."""
        windows = extract_anchor_windows([target_manifest])
        if not windows:
            return
        win = windows[0]
        lo = win.start_utc - timedelta(seconds=180)
        hi = win.end_utc + timedelta(seconds=360)
        now_utc = utc_now()

        for m in self.store.list_bundles():
            if m.bundle_kind != "pending" or not m.match_dir.startswith("PROV_"):
                continue
            for entry in list(m.files):
                ts = entry.captured_at
                in_window = False
                if ts is not None:
                    ts_utc = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
                    in_window = lo <= ts_utc <= hi
                    if (
                        not in_window
                        and not is_plausible_capture_time(win.start_utc, reference_now=now_utc)
                        and (now_utc - m.created_at)
                        <= timedelta(minutes=self.session.provisional_timeout_minutes)
                    ):
                        in_window = True
                elif (now_utc - m.created_at) <= timedelta(minutes=self.session.provisional_timeout_minutes):
                    in_window = True
                if not in_window:
                    continue

                _, updated_target, moved_pairs = self.store.move_file(
                    m.bundle_id,
                    entry.relative_path,
                    target_event_code=target_manifest.event_code,
                    target_season_year=target_manifest.season_year,
                    target_match_type=target_manifest.match_type,
                    target_match_number=target_manifest.match_number,
                    target_display_name=target_manifest.display_name,
                    target_bundle_kind="match",
                    target_event_dir=target_manifest.event_dir,
                    target_match_dir=target_manifest.match_dir,
                    sort_confidence="auto",
                    sort_reason=f"Matched {target_manifest.display_name} window",
                    include_limelight_siblings=False,
                )
                for src_rel, dst_rel in moved_pairs:
                    await self.ledger.move_file_records(
                        m.bundle_id, src_rel, updated_target.bundle_id, dst_rel
                    )
                    for arr in self.recent_arrivals:
                        if arr.bundle_id == m.bundle_id and arr.relative_path == src_rel:
                            arr.bundle_id = updated_target.bundle_id
                            arr.bundle_display_name = updated_target.display_name
                            arr.event_code = updated_target.event_code
                            arr.relative_path = dst_rel
                            arr.sort_confidence = "auto"
                            arr.sort_reason = f"Matched {updated_target.display_name} window"

    async def resolve_bundle_for_file(
        self,
        *,
        category: FileCategory,
        filename: str,
        captured_at: datetime | None,
        capture_source: str = "mtime",
        explicit_hint: ParsedMatchHint | None = None,
        parsed_wpilog: ParsedWpilog | None = None,
        activate_session: bool = True,
    ) -> tuple[Path, MatchManifest, SortDecision]:
        """Determine target bundle using FMS anchors, capture timestamp, schedule, and overrides."""
        async with self.session_lock:
            manifests = self.store.list_bundles()
            manual_override: tuple[str, int, MatchType, int] | None = None
            if (
                self.session.manual_override
                and self.session.match_type is not None
                and self.session.match_number is not None
            ):
                manual_override = (
                    self.session.event_code or self.config.default_event_code,
                    self.session.season_year,
                    self.session.match_type,
                    self.session.match_number,
                )

            decision = decide_file_bundle(
                category=category,
                filename=filename,
                captured_at=captured_at,
                capture_source=capture_source,
                manifests=manifests,
                active_event_code=self.session.event_code or self.config.default_event_code,
                season_year=self.session.season_year,
                schedule=self.schedule,
                manual_override=manual_override,
                explicit_hint=explicit_hint,
                parsed_wpilog=parsed_wpilog,
            )

            # Fallback for live ingest_time clips (e.g. Limelight without timestamp) or unsynced RIO clocks
            if (
                decision.target_kind == "pending"
                and self.session.mode == "active"
                and self.session.bundle_id is not None
                and self.session.started_at is not None
                and (utc_now() - self.session.started_at)
                <= timedelta(minutes=self.session.provisional_timeout_minutes)
            ):
                active_found = self.store.get_bundle(self.session.bundle_id)
                if active_found is not None:
                    active_m = active_found[1]
                    active_wins = extract_anchor_windows([active_m])
                    unsynced_rio = bool(
                        active_wins and not is_plausible_capture_time(active_wins[0].start_utc)
                    )
                    if capture_source == "ingest_time" or unsynced_rio:
                        decision = SortDecision(
                            target_kind="match",
                            event_code=active_m.event_code,
                            season_year=active_m.season_year,
                            match_type=active_m.match_type,
                            match_number=active_m.match_number,
                            display_name=active_m.display_name,
                            event_dir=active_m.event_dir,
                            match_dir=active_m.match_dir,
                            bundle_id=active_m.bundle_id,
                            confidence="auto",
                            reason=f"Active session ({active_m.display_name})",
                        )

            target_dir, manifest = self.store.ensure_bundle(
                event_code=decision.event_code,
                season_year=decision.season_year,
                match_type=decision.match_type,
                match_number=decision.match_number,
                display_name=decision.display_name,
                event_dir=decision.event_dir,
                match_dir=decision.match_dir,
                bundle_id=decision.bundle_id,
                bundle_kind=decision.target_kind,
            )

            if parsed_wpilog is not None and parsed_wpilog.is_fms:
                started = parsed_wpilog.started_at_utc
                if manifest.match_started_at is None or started < manifest.match_started_at:
                    manifest.match_started_at = started
                ended = started + timedelta(seconds=180)
                if manifest.match_ended_at is None or ended > manifest.match_ended_at:
                    manifest.match_ended_at = ended
                manifest.bundle_kind = "match"
                manifest.drive_approval = compute_drive_approval(manifest)
                self.store.save_manifest(target_dir, manifest)

                if not self._event_manually_set and not self.session.manual_override:
                    self.session.event_code = manifest.event_code
                    self.session.season_year = manifest.season_year

                if activate_session and not self.session.manual_override:
                    self.session = ActiveMatchSession(
                        mode="active",
                        bundle_id=manifest.bundle_id,
                        event_code=manifest.event_code,
                        season_year=manifest.season_year,
                        match_type=manifest.match_type,
                        match_number=manifest.match_number,
                        display_name=manifest.display_name,
                        started_at=utc_now(),
                        provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                        manual_override=False,
                    )
                await self._sweep_pending_into_match_locked(manifest)
            elif decision.target_kind == "pending" and decision.match_dir and decision.match_dir.startswith("PROV_"):
                if not self.session.manual_override and self.session.mode == "idle":
                    self.session = ActiveMatchSession(
                        mode="provisional",
                        bundle_id=manifest.bundle_id,
                        event_code=self.session.event_code or self.config.default_event_code,
                        season_year=manifest.season_year,
                        match_type=None,
                        match_number=None,
                        display_name="PENDING",
                        started_at=utc_now(),
                        provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                        manual_override=False,
                    )

            self.shuttle_sync_event.set()
            return target_dir, manifest, decision

    async def apply_edit_op(self, op: BundleEditOp, *, record: bool = True) -> bool:
        """Apply a BundleEditOp idempotently to Cart store + ledger."""
        async with self.session_lock:
            if await self.ledger.has_edit(op.op_id):
                return False

            resolved_target: tuple[int, str, str, BundleKind] | None = None
            if op.op_type in ("move_file", "reassign_bundle"):
                if op.target_event_code and op.target_event_code not in _SPECIAL_EVENT_DIRS:
                    validate_event_code(op.target_event_code)
                if (
                    (op.target_event_code and op.target_display_name)
                    or op.target_event_dir
                    or op.target_match_dir
                ):
                    resolved_target = resolve_edit_op_target_dirs(
                        op,
                        fallback_season_year=self.session.season_year,
                        store=self.store,
                    )

            if op.op_type == "move_file" and op.src_relative_path:
                found = self.store.get_bundle(op.src_bundle_id)
                if (
                    found is not None
                    and op.target_event_code
                    and op.target_display_name
                    and resolved_target is not None
                ):
                    yr, ev_dir, m_dir, t_kind = resolved_target
                    try:
                        _, target_manifest, moved_pairs = self.store.move_file(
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
                        for src_rel, dst_rel in moved_pairs:
                            await self.ledger.move_file_records(
                                op.src_bundle_id, src_rel, target_manifest.bundle_id, dst_rel
                            )
                            for arr in self.recent_arrivals:
                                if arr.bundle_id == op.src_bundle_id and arr.relative_path == src_rel:
                                    arr.bundle_id = target_manifest.bundle_id
                                    arr.bundle_display_name = target_manifest.display_name
                                    arr.event_code = target_manifest.event_code
                                    arr.relative_path = dst_rel
                                    arr.sort_confidence = "verified"
                                    arr.sort_reason = "Moved by operator"
                    except FileNotFoundError:
                        pass

            elif op.op_type == "reassign_bundle":
                found = self.store.get_bundle(op.src_bundle_id)
                if (
                    found is not None
                    and op.target_event_code
                    and op.target_display_name
                    and resolved_target is not None
                ):
                    yr, ev_dir, m_dir, t_kind = resolved_target
                    _, target_manifest = self.store.merge_bundle(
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
                    await self.ledger.reassign_bundle_records(
                        op.src_bundle_id, target_manifest.bundle_id
                    )
                    for arr in self.recent_arrivals:
                        if arr.bundle_id == op.src_bundle_id:
                            arr.bundle_id = target_manifest.bundle_id
                            arr.bundle_display_name = target_manifest.display_name
                            arr.event_code = target_manifest.event_code
                            arr.sort_confidence = "verified"

            elif op.op_type == "delete_bundle":
                self.store.delete_bundle(op.src_bundle_id)
                await self.ledger.delete_bundle_records(op.src_bundle_id)
                self.recent_arrivals = [
                    a for a in self.recent_arrivals if a.bundle_id != op.src_bundle_id
                ]

            elif op.op_type == "delete_file" and op.src_relative_path:
                if self.store.delete_file(op.src_bundle_id, op.src_relative_path):
                    if self.store.get_bundle(op.src_bundle_id) is None:
                        await self.ledger.delete_bundle_records(op.src_bundle_id)
                    else:
                        await self.ledger.delete_file_records(
                            op.src_bundle_id, op.src_relative_path
                        )
                norm_rel = op.src_relative_path.replace("\\", "/")
                self.recent_arrivals = [
                    a
                    for a in self.recent_arrivals
                    if not (
                        a.bundle_id == op.src_bundle_id
                        and a.relative_path == norm_rel
                    )
                ]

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
                    if op.drive_approval is not None:
                        manifest.drive_approval = op.drive_approval
                    else:
                        manifest.drive_approval = compute_drive_approval(manifest)
                    self.store.save_manifest(bdir, manifest)

            if record:
                await self.ledger.record_edit(op)
            self.shuttle_sync_event.set()
        await self.notify(force=True)
        return True

    async def get_or_create_active_bundle(self) -> tuple[Path, MatchManifest]:
        """Return the active match bundle, creating a provisional session if idle."""
        async with self.session_lock:
            if self.session.mode in ("active", "provisional") and self.session.bundle_id:
                found = self.store.get_bundle(self.session.bundle_id)
                if found is not None:
                    return found

            now = utc_now()
            prov_tag = f"PROV_{now.strftime('%Y%m%d_%H%M%S')}"
            bdir, manifest = self.store.ensure_bundle(
                event_code="UNMATCHED",
                season_year=now.year,
                match_type=None,
                match_number=None,
                display_name="PENDING",
                event_dir="UNMATCHED",
                match_dir=prov_tag,
                bundle_id=f"UNMATCHED_{prov_tag}",
                bundle_kind="pending",
            )
            self.session = ActiveMatchSession(
                mode="provisional",
                bundle_id=manifest.bundle_id,
                event_code=self.session.event_code or self.config.default_event_code,
                season_year=now.year,
                match_type=None,
                match_number=None,
                display_name="PENDING",
                started_at=now,
                provisional_timeout_minutes=self.session.provisional_timeout_minutes,
            )
            return bdir, manifest

    async def set_manual_match(
        self,
        *,
        event_code: str | None,
        match_type: MatchType,
        match_number: int,
        season_year: int | None = None,
    ) -> tuple[Path, MatchManifest]:
        """Set or rename the active match override without creating empty folders on disk."""
        async with self.session_lock:
            resolved_year = season_year or self.active_event.season_year or datetime.now(timezone.utc).year
            resolved_event = (
                normalize_event_name(event_code, season_year=resolved_year)
                if event_code
                else self.active_event.event_code
            )
            display = f"{match_type}{match_number}"
            event_dir = f"{resolved_year}_{resolved_event}"
            target_bundle_id = f"{event_dir}_{display}"

            bdir: Path
            manifest: MatchManifest | None = None
            if self.session.mode == "provisional" and self.session.bundle_id:
                prov = self.store.get_bundle(self.session.bundle_id)
                if prov is not None and prov[1].files:
                    old_id = self.session.bundle_id
                    bdir, manifest = self.store.merge_bundle(
                        old_id,
                        target_event_code=resolved_event,
                        target_season_year=resolved_year,
                        target_match_type=match_type,
                        target_match_number=match_number,
                        target_display_name=display,
                        target_event_dir=event_dir,
                        target_match_dir=display,
                        target_bundle_kind="match",
                        upgrade_confidence="verified",
                    )
                    await self.ledger.reassign_bundle_records(old_id, manifest.bundle_id)
                elif prov is not None:
                    self.store.delete_bundle(self.session.bundle_id)

            if manifest is None:
                found = self.store.get_bundle(target_bundle_id)
                if found is not None:
                    bdir, manifest = found
                else:
                    bdir = self.store.bundle_path(event_dir, display)
                    manifest = MatchManifest(
                        bundle_id=target_bundle_id,
                        event_code=resolved_event,
                        season_year=resolved_year,
                        match_type=match_type,
                        match_number=match_number,
                        display_name=display,
                        event_dir=event_dir,
                        match_dir=display,
                    )

            self.session = ActiveMatchSession(
                mode="active",
                bundle_id=manifest.bundle_id,
                event_code=resolved_event,
                season_year=resolved_year,
                match_type=match_type,
                match_number=match_number,
                display_name=display,
                started_at=utc_now(),
                provisional_timeout_minutes=self.session.provisional_timeout_minutes,
                manual_override=True,
            )
            self.shuttle_sync_event.set()
        await self.notify(force=True)
        return bdir, manifest

    async def start_new_session(self) -> None:
        async with self.session_lock:
            self.session = ActiveMatchSession(
                mode="idle",
                event_code=self.active_event.event_code,
                season_year=self.active_event.season_year,
                display_name="UNSET",
                provisional_timeout_minutes=self.session.provisional_timeout_minutes,
            )
            if not self.roborio_state.connected:
                self.roborio_state.status = "idle"
                self.roborio_state.files_completed = 0
                self.roborio_state.current_file = None
                self.roborio_state.progress_pct = 0.0
                self.roborio_state.detail = "Waiting for robot tether"
            for ll in self.limelight_states.values():
                if not ll.connected:
                    ll.status = "idle"
                    ll.files_completed = 0
                    ll.current_file = None
                    ll.progress_pct = 0.0
                    ll.detail = "Waiting for robot tether"
            if not self.media_state.connected:
                self.media_state.status = "idle"
                self.media_state.files_completed = 0
                self.media_state.current_file = None
                self.media_state.progress_pct = 0.0
                self.media_state.detail = "Plug in tablet / SD / SSD"
        await self.notify(force=True)

    def _compute_robot_card(self) -> tuple[CardStatus, bool]:
        enabled_ll_names = (
            [ll.name for ll in self.config.limelights]
            if self.config.auto_pull_limelights
            else []
        )
        ll_devices = [
            self.limelight_states[name]
            for name in enabled_ll_names
            if name in self.limelight_states
        ]
        devices = [self.roborio_state, *ll_devices]
        statuses = {d.status for d in devices}

        if "error" in statuses:
            return "error", False
        if "transferring" in statuses or "connecting" in statuses:
            return "transferring", False
        if "flushing" in statuses or "attention" in statuses:
            return "attention", False

        rio_done = self.roborio_state.status == "complete"
        if rio_done:
            if not ll_devices:
                return "complete", True
            # Require EVERY enabled Limelight to complete a post-connect probe before claiming safe to power off
            required_gen = self.robot_connect_gen
            all_ll_probed = all(
                self.limelight_probed_gen.get(name, -1) >= required_gen
                for name in enabled_ll_names
                if name in self.limelight_states
            )
            if not all_ll_probed:
                return "transferring", False
            if all(d.status in ("complete", "idle") for d in ll_devices):
                return "complete", True
            return "transferring", False

        any_ll_complete = any(d.status == "complete" for d in ll_devices)
        if any_ll_complete and self.roborio_state.status == "idle":
            return "transferring", False
        return "idle", False

    def _compute_media_card(self) -> tuple[CardStatus, bool]:
        st = self.media_state.status
        if st == "complete":
            return "complete", True
        if st in ("transferring", "connecting"):
            return "transferring", False
        if st in ("attention", "flushing"):
            return "attention", False
        if st == "error":
            return "error", False
        return "idle", False

    def _read_disk_usage_sync(
        self,
    ) -> tuple[float, float, bool, float | None, float | None, bool]:
        warn_bytes = int(WARN_FREE_CART_GB * (1024**3))
        cart_usage = shutil.disk_usage(self.config.archive_dir)
        cart_free = round(cart_usage.free / (1024**3), 1)
        cart_total = round(cart_usage.total / (1024**3), 1)
        cart_low = bool(cart_usage.total > 0 and cart_usage.free < warn_bytes)
        shuttle_free: float | None = None
        shuttle_total: float | None = None
        shuttle_low = False
        if self.shuttle_mount_root and self.shuttle_mount_root.exists():
            try:
                su = shutil.disk_usage(self.shuttle_mount_root)
                shuttle_free = round(su.free / (1024**3), 1)
                shuttle_total = round(su.total / (1024**3), 1)
                shuttle_low = bool(su.total > 0 and su.free < warn_bytes)
            except OSError:
                pass
        return cart_free, cart_total, cart_low, shuttle_free, shuttle_total, shuttle_low

    async def _get_disk_usage(
        self,
    ) -> tuple[float, float, bool, float | None, float | None, bool]:
        now = time.monotonic()
        cached = self._disk_usage_cache
        if cached is not None and (now - cached[0]) < 5.0:
            return cached[1], cached[2], cached[3], cached[4], cached[5], cached[6]
        gen = self._disk_usage_gen
        (
            cart_free,
            cart_total,
            cart_low,
            shuttle_free,
            shuttle_total,
            shuttle_low,
        ) = await asyncio.to_thread(self._read_disk_usage_sync)
        if self._disk_usage_gen == gen:
            self._disk_usage_cache = (
                now,
                cart_free,
                cart_total,
                cart_low,
                shuttle_free,
                shuttle_total,
                shuttle_low,
            )
        return cart_free, cart_total, cart_low, shuttle_free, shuttle_total, shuttle_low

    async def build_live_status(self) -> CartLiveStatus:
        all_manifests = self.store.list_bundles()
        manifests = [m for m in all_manifests if m.files]
        pit_manifests = [m for m in manifests if m.bundle_kind != "staged"]
        visible_manifests = [
            m for m in pit_manifests if m.bundle_kind != "unsorted"
        ]
        staged_runs = self.list_staged_runs(all_manifests=all_manifests)
        staged_file_count = sum(len(g.files) for g in staged_runs)
        unsorted_file_count = sum(
            len(m.files) for m in pit_manifests if m.bundle_kind == "unsorted"
        )
        robot_card_status, safe_robot = self._compute_robot_card()
        media_card_status, safe_media = self._compute_media_card()

        (
            cart_free_gb,
            cart_total_gb,
            cart_low,
            shuttle_free,
            shuttle_total,
            shuttle_low,
        ) = await self._get_disk_usage()

        unsynced_pit = sum(1 for m in pit_manifests if m.sync_state.pit_pc != "complete")
        mirrored_count = sum(1 for m in pit_manifests if m.sync_state.shuttle_ssd == "complete")
        needs_review_count = sum(
            1
            for m in visible_manifests
            if m.drive_approval == "pending_review"
            or any(f.sort_confidence == "needs_review" for f in m.files)
        )
        test_run_count = sum(1 for m in visible_manifests if m.bundle_kind == "test")

        schedule_status: Literal["fresh", "stale", "missing"] = "missing"
        schedule_synced_at: datetime | None = None
        schedule_match_count = 0
        active_event_name: str | None = None
        if self.schedule is not None:
            schedule_synced_at = self.schedule.pushed_to_cart_at or self.schedule.fetched_at
            schedule_match_count = len(self.schedule.matches)
            active_event_name = self.schedule.active_event_name
            if schedule_synced_at is not None:
                age = utc_now() - (
                    schedule_synced_at
                    if schedule_synced_at.tzinfo
                    else schedule_synced_at.replace(tzinfo=timezone.utc)
                )
                schedule_status = "fresh" if age <= timedelta(hours=24) else "stale"
            elif schedule_match_count > 0:
                schedule_status = "fresh"
        now_mono = time.monotonic()
        pit_connected = (now_mono - self.pit_last_seen_mono) < 20.0 if self.pit_last_seen_mono else False
        ds_connected = (now_mono - self.ds_last_seen_mono) < 20.0 if self.ds_last_seen_mono else False

        pit_text = "Pit Synced" if (pit_connected and unsynced_pit == 0) else (
            f"Pit Online · {unsynced_pit} pending" if pit_connected else f"Plug into Pit Ethernet ({unsynced_pit} pending)"
        )

        # Evaluate docked debrief tablets; evict stale (>1h) entries and mark silent devices (>DEBRIEF_ONLINE_TTL_SECONDS) as unplugged
        self._prune_debrief_devices(now_mono)
        debrief_list: list[DebriefDeviceState] = []
        ready_labels: list[str] = []
        for dev_id in sorted(self.debrief_devices.keys()):
            dev = self.debrief_devices[dev_id]
            last_seen = self.debrief_last_seen_mono.get(dev_id, 0.0)
            is_online = (now_mono - last_seen) < DEBRIEF_ONLINE_TTL_SECONDS if last_seen else False
            if not is_online:
                dev = dev.model_copy(
                    update={
                        "connected": False,
                        "status": "unplugged",
                        "ready_to_unplug": False,
                        "detail": "Unplugged (in flight crew debrief)",
                    }
                )
            elif dev.ready_to_unplug:
                ready_labels.append(dev.label)
            debrief_list.append(dev)

        # Connected-only Cart updates: hide stale "available/requested" offers once Pit disconnects
        effective_update_state: UpdateWorkflowState = self.update_state
        effective_available_version = self.update_available_version
        effective_update_detail = self.update_detail
        if not pit_connected and effective_update_state in ("available", "requested"):
            effective_update_state = "idle"
            effective_available_version = None
            effective_update_detail = ""

        update_dismissed = bool(
            effective_available_version
            and self.update_dismissed_version == effective_available_version
        )

        effective_progress_pct: float | None = None
        effective_update_error = self.update_error
        if effective_update_state in ("installing", "restarting", "error"):
            disk_prog = read_ota_progress(self.config.data_root_dir, "Cart")
            if disk_prog is not None:
                effective_progress_pct = disk_prog.progress_pct
                if disk_prog.detail:
                    effective_update_detail = disk_prog.detail
                if disk_prog.error:
                    effective_update_error = disk_prog.error
                    effective_update_state = "error"

        return CartLiveStatus(
            team_number=self.config.team_number,
            event_code=self.active_event.event_code,
            active_event_source=self.active_event.source,
            active_event_name=active_event_name,
            schedule_synced_at=schedule_synced_at,
            schedule_status=schedule_status,
            schedule_match_count=schedule_match_count,
            needs_review_count=needs_review_count,
            test_run_count=test_run_count,
            staged_file_count=staged_file_count,
            unsorted_file_count=unsorted_file_count,
            staged_runs=staged_runs,
            recent_arrivals=list(self.recent_arrivals),
            session=self.session,
            robot_card_status=robot_card_status,
            robot_safe_to_power_off=safe_robot,
            robot_devices=[self.roborio_state, *self.limelight_states.values()],
            media_card_status=media_card_status,
            media_safe_to_unplug=safe_media,
            media_device=self.media_state,
            shuttle_state=self.shuttle_state_obj,
            shuttle_device=self.shuttle_device,
            shuttle_mirrored_matches=mirrored_count,
            pit_connected=pit_connected,
            pit_status_text=pit_text,
            pit_last_sync_at=self.pit_last_sync_at,
            unsynced_pit_bundles=unsynced_pit,
            ds_connected=ds_connected,
            ds_ip=self.ds_ip if ds_connected else None,
            ds_logs_ingested=self.ds_logs_ingested,
            debrief_devices=debrief_list,
            debrief_any_ready=len(ready_labels) > 0,
            debrief_ready_labels=ready_labels,
            ffmpeg_available=self.ffmpeg_available,
            ffmpeg_active_file=self.ffmpeg_active_file,
            ffmpeg_pending_count=self.ffmpeg_pending_count,
            ffmpeg_pending_bundles=list(self.ffmpeg_pending_bundles),
            ffmpeg_last_error=self.ffmpeg_last_error,
            match_count=len(visible_manifests),
            disk_cart_free_gb=cart_free_gb,
            disk_cart_total_gb=cart_total_gb,
            disk_cart_low=cart_low,
            disk_shuttle_free_gb=shuttle_free,
            disk_shuttle_total_gb=shuttle_total,
            disk_shuttle_low=shuttle_low,
            audio_chimes=self.config.audio_chimes,
            app_version=self.app_version,
            install_managed=self.install_managed,
            update_state=effective_update_state,
            update_available_version=effective_available_version,
            update_release_notes=self.update_release_notes if effective_available_version else "",
            update_asset_size_mb=self.update_asset_size_mb if effective_available_version else None,
            update_detail=effective_update_detail,
            update_error=effective_update_error,
            update_dismissed=update_dismissed,
            update_progress_pct=effective_progress_pct,
            updated_at=utc_now(),
        )
