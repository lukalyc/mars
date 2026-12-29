"""Live state models, Active Match Session machine, and WebSocket broadcast coordination."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from frc_match_core import (
    ActiveEventState,
    BundleStore,
    EventScheduleSnapshot,
    TransferLedger,
    UpdateWorkflowState,
    atomic_write_json,
    get_installed_version,
    is_managed_install,
    normalize_event_name,
    save_yaml_dict,
)
from frc_match_core.models import utc_now

from .config import CartConfig
from .state_models import (
    DEBRIEF_ONLINE_TTL_SECONDS,
    STAGING_BUNDLE_ID,
    ActiveMatchSession,
    BroadcastFn,
    CardStatus,
    CartLiveStatus,
    DebriefDeviceState,
    DeviceStatus,
    DeviceTransferState,
    RecentArrival,
    ShuttleState,
)
from .state_routing import _CartRoutingMixin
from .state_staging import _CartStagingMixin
from .state_status import _CartStatusMixin

__all__ = [
    "DEBRIEF_ONLINE_TTL_SECONDS",
    "STAGING_BUNDLE_ID",
    "ActiveMatchSession",
    "BroadcastFn",
    "CardStatus",
    "CartLiveStatus",
    "CartRuntimeState",
    "DebriefDeviceState",
    "DeviceStatus",
    "DeviceTransferState",
    "RecentArrival",
    "ShuttleState",
    "save_yaml_dict",
    "time",
]


class CartRuntimeState(_CartStagingMixin, _CartRoutingMixin, _CartStatusMixin):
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
        self.ds_status: Literal["idle", "syncing", "ready", "error", "disconnected"] = "disconnected"
        self.ds_pending_files: int = 0
        self.ds_latest_fms_match: str | None = None
        self.ds_batch_in_progress: bool = False
        self._recent_ds_fms_windows: list[tuple[str, datetime, int | None]] = []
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
        if self.ds_status == "disconnected":
            self.ds_status = "idle"

    def update_ds_heartbeat(
        self,
        *,
        client_ip: str,
        status: Literal["syncing", "ready", "idle", "error"] = "idle",
        pending_files: int = 0,
        latest_fms_match: str | None = None,
        batch_in_progress: bool = False,
    ) -> dict[str, Any]:
        self.ds_last_seen_mono = time.monotonic()
        self.ds_ip = client_ip
        self.ds_status = status
        self.ds_pending_files = max(0, int(pending_files))
        if latest_fms_match is not None:
            cleaned = latest_fms_match.strip().upper()
            self.ds_latest_fms_match = cleaned or None
        self.ds_batch_in_progress = bool(batch_in_progress)
        return {
            "ok": True,
            "ds_connected": True,
            "ds_ip": self.ds_ip,
            "ds_status": self.ds_status,
            "ds_pending_files": self.ds_pending_files,
            "ds_latest_fms_match": self.ds_latest_fms_match,
            "ds_batch_in_progress": self.ds_batch_in_progress,
        }

    def expire_ds_heartbeat(self) -> bool:
        changed = (
            self.ds_status != "disconnected"
            or self.ds_pending_files != 0
            or self.ds_batch_in_progress
        )
        self.ds_status = "disconnected"
        self.ds_pending_files = 0
        self.ds_batch_in_progress = False
        return changed

    def record_ds_fms_window(
        self,
        label: str,
        started_at_utc: datetime,
        replay_number: int | None = None,
    ) -> None:
        cleaned = label.strip().upper()
        if not cleaned:
            return
        ts_utc = (
            started_at_utc
            if started_at_utc.tzinfo
            else started_at_utc.replace(tzinfo=timezone.utc)
        ).astimezone(timezone.utc)
        now_utc = utc_now()
        is_recent = -600.0 <= (now_utc - ts_utc).total_seconds() <= 1800.0
        prev_latest_ts = max(
            (w_ts for _lbl, w_ts, _rep in self._recent_ds_fms_windows),
            default=None,
        )
        self._recent_ds_fms_windows.append((cleaned, ts_utc, replay_number))
        if len(self._recent_ds_fms_windows) > 64:
            self._recent_ds_fms_windows = self._recent_ds_fms_windows[-64:]
        if (prev_latest_ts is None and (is_recent or self.ds_latest_fms_match is None)) or (
            prev_latest_ts is not None and ts_utc >= prev_latest_ts
        ):
            self.ds_latest_fms_match = cleaned

    def find_matching_ds_fms_window(
        self,
        captured_at: datetime,
        *,
        pre_seconds: float = 120.0,
        post_seconds: float = 300.0,
    ) -> str | None:
        """Return a unique DS FMS match label whose window covers `captured_at`."""
        ts_utc = (
            captured_at if captured_at.tzinfo else captured_at.replace(tzinfo=timezone.utc)
        ).astimezone(timezone.utc)
        if ts_utc.year < 2020:
            return None

        matched: set[str] = set()
        for label, ds_ts, _replay in self._recent_ds_fms_windows:
            if ds_ts.year < 2020:
                continue
            delta = (ts_utc - ds_ts).total_seconds()
            if -pre_seconds <= delta <= post_seconds:
                matched.add(label)

        for manifest in self.store.list_bundles():
            if manifest.bundle_kind not in ("match", "staged"):
                continue
            for entry in manifest.files:
                if entry.category != "ds_log" or not entry.fms_match_label or entry.captured_at is None:
                    continue
                ds_ts = (
                    entry.captured_at
                    if entry.captured_at.tzinfo
                    else entry.captured_at.replace(tzinfo=timezone.utc)
                ).astimezone(timezone.utc)
                if ds_ts.year < 2020:
                    continue
                delta = (ts_utc - ds_ts).total_seconds()
                if -pre_seconds <= delta <= post_seconds:
                    cleaned = entry.fms_match_label.strip().upper()
                    if cleaned:
                        matched.add(cleaned)

        if len(matched) == 1:
            return next(iter(matched))
        return None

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
                self.session.source = "idle"
                self.session.replay_number = None
        await self.notify(force=True)
