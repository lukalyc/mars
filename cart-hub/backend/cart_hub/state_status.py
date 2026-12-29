"""Live status snapshot assembly and disk usage caching for CartRuntimeState."""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timedelta, timezone
from typing import Literal

from frc_match_core import UpdateWorkflowState, read_ota_progress
from frc_match_core.models import utc_now
from frc_match_core.storage import WARN_FREE_CART_GB

from .state_models import (
    DEBRIEF_ONLINE_TTL_SECONDS,
    CardStatus,
    CartLiveStatus,
    DebriefDeviceState,
    _state_time,
)


class _CartStatusMixin:
    """Computes safety card states, cached disk usage, and live status snapshots."""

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
        now = _state_time().monotonic()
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
        now_mono = _state_time().monotonic()
        pit_connected = (now_mono - self.pit_last_seen_mono) < 20.0 if self.pit_last_seen_mono else False
        ds_connected = (now_mono - self.ds_last_seen_mono) < 20.0 if self.ds_last_seen_mono else False
        if not ds_connected:
            effective_ds_status: Literal["idle", "syncing", "ready", "error", "disconnected"] = "disconnected"
            effective_ds_pending = 0
            effective_ds_batch = False
        else:
            effective_ds_status = self.ds_status if self.ds_status != "disconnected" else "idle"
            effective_ds_pending = self.ds_pending_files
            effective_ds_batch = self.ds_batch_in_progress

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
            ds_status=effective_ds_status,
            ds_pending_files=effective_ds_pending,
            ds_latest_fms_match=self.ds_latest_fms_match,
            ds_batch_in_progress=effective_ds_batch,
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
