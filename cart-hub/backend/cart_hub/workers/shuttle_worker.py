"""Background worker continuously mirroring committed Cart bundles to FRC_SHUTTLE."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import time
from datetime import timezone
from pathlib import Path

from frc_match_core import (
    ActiveEventState,
    BundleStore,
    EventScheduleSnapshot,
    StreamingAtomicWriter,
    atomic_write_json,
    cleanup_part_files,
    eject_volume,
    list_candidate_volume_roots,
)
from frc_match_core.storage import (
    MIN_FREE_LOG_BYTES,
    MIN_FREE_VIDEO_BYTES,
    DiskSpaceError,
    UnsafePathError,
    ensure_disk_space,
    safe_join,
)

from ..state import CartRuntimeState

logger = logging.getLogger(__name__)


class ShuttleMirrorWorker:
    """Monitors `.frc-shuttle.json` mount paths and mirrors bundles atomically."""

    def __init__(self, state: CartRuntimeState) -> None:
        self.state = state
        self._stop_event = asyncio.Event()
        self._sync_lock = asyncio.Lock()
        self._eject_requested = False
        self._cleaned_mount_key: str | None = None

    def find_shuttle_mount(self) -> Path | None:
        cfg = self.state.config
        candidates = list_candidate_volume_roots(
            cfg.shuttle_mount_paths,
            scan_system_drives=cfg.scan_system_drives,
        )
        for base in candidates:
            try:
                if (base / ".frc-shuttle.json").is_file():
                    return base
                if base.is_dir():
                    for child in sorted(base.iterdir()):
                        if child.is_dir() and (child / ".frc-shuttle.json").is_file():
                            return child
            except OSError:
                continue
        return None

    async def mirror_once(self) -> int:
        async with self._sync_lock:
            mount = await asyncio.to_thread(self.find_shuttle_mount)
            if mount is None:
                if self.state.shuttle_mount_root is not None:
                    self.state.invalidate_disk_usage_cache()
                self.state.shuttle_mount_root = None
                self._eject_requested = False
                self._cleaned_mount_key = None
                if self.state.shuttle_state_obj != "disconnected":
                    self.state.shuttle_state_obj = "disconnected"
                    self.state.shuttle_device.connected = False
                    self.state.shuttle_device.status = "idle"
                    self.state.shuttle_device.error = None
                    self.state.shuttle_device.detail = "Insert FRC_SHUTTLE SSD"
                    await self.state.notify(force=True)
                return 0

            if self._eject_requested:
                # Stay in safe_to_pull until physical/logical unmount clears find_shuttle_mount
                return 0

            copied_files = 0
            try:
                mount_key = str(mount)
                if self._cleaned_mount_key != mount_key:
                    await asyncio.to_thread(cleanup_part_files, mount)
                    self._cleaned_mount_key = mount_key

                if self.state.shuttle_mount_root != mount:
                    self.state.invalidate_disk_usage_cache()
                self.state.shuttle_mount_root = mount
                self.state.shuttle_device.connected = True
                shuttle_store = BundleStore(mount)

                # Import Active Event pushed onto shuttle by Pit if newer than Cart cache
                shuttle_event_path = mount / ".frc-event.json"
                if shuttle_event_path.is_file():
                    try:
                        raw_ev = await asyncio.to_thread(
                            shuttle_event_path.read_text, encoding="utf-8-sig"
                        )
                        ev_state = ActiveEventState.model_validate(json.loads(raw_ev))
                        inc_ts = (
                            ev_state.updated_at
                            if ev_state.updated_at.tzinfo
                            else ev_state.updated_at.replace(tzinfo=timezone.utc)
                        )
                        cur_ev = self.state.active_event
                        cur_ts = (
                            cur_ev.updated_at
                            if cur_ev.updated_at.tzinfo
                            else cur_ev.updated_at.replace(tzinfo=timezone.utc)
                        )
                        if cur_ev.source == "default" or inc_ts > cur_ts:
                            await self.state.apply_pit_active_event(ev_state)
                    except Exception as exc:
                        logger.debug("Skipping invalid shuttle event file: %s", exc)

                # Import TBA schedule pushed onto shuttle by Pit if newer than Cart cache
                shuttle_sched_path = mount / ".frc-schedule.json"
                if shuttle_sched_path.is_file():
                    try:
                        raw_sched = await asyncio.to_thread(
                            shuttle_sched_path.read_text, encoding="utf-8-sig"
                        )
                        snap = EventScheduleSnapshot.model_validate(json.loads(raw_sched))
                        cur = self.state.schedule
                        if cur is None or (
                            snap.fetched_at is not None
                            and (cur.fetched_at is None or snap.fetched_at > cur.fetched_at)
                        ):
                            await self.state.set_schedule_snapshot(snap)
                    except Exception as exc:
                        logger.debug("Skipping invalid shuttle schedule file: %s", exc)

                manifests = [
                    m
                    for m in self.state.store.list_bundles()
                    if m.files and m.bundle_kind != "staged"
                ]
                live_files_by_bundle: dict[str, set[str]] = {
                    m.bundle_id: {f.relative_path.replace("\\", "/") for f in m.files}
                    for m in manifests
                }

                # Prune bundles/files superseded by edits ONLY when absent from current live Cart manifests,
                # and clean moved Limelight sibling files so recreated bundles never thrash Shuttle SSD.
                for op in await self.state.ledger.list_edits():
                    if op.op_type in ("reassign_bundle", "delete_bundle"):
                        if op.src_bundle_id not in live_files_by_bundle:
                            shuttle_store.delete_bundle(op.src_bundle_id)
                    elif op.op_type in ("move_file", "delete_file") and op.src_relative_path:
                        live_rels = live_files_by_bundle.get(op.src_bundle_id)
                        if live_rels is None:
                            shuttle_store.delete_bundle(op.src_bundle_id)
                            continue
                        norm_src = op.src_relative_path.replace("\\", "/")
                        if norm_src not in live_rels:
                            shuttle_store.delete_file(op.src_bundle_id, norm_src)
                        if norm_src.startswith("limelight/") and norm_src.lower().endswith(
                            (".avi", ".mp4")
                        ):
                            p_rel = Path(norm_src)
                            parent = p_rel.parent.as_posix()
                            stem = p_rel.stem
                            for sib in (
                                f"{parent}/{stem}.avi",
                                f"{parent}/{stem}.mp4",
                                f"{parent}/{stem}_manifest.jsonl",
                                f"{parent}/{stem}_bootlog.txt.gz",
                            ):
                                if sib != norm_src and sib not in live_rels:
                                    shuttle_store.delete_file(op.src_bundle_id, sib)

                any_pending_transcode = False
                complete_count = 0
                shuttle_low_disk = False
                shuttle_low_disk_err: str | None = None
                for manifest in manifests:
                    has_pending_transcode = False
                    bundle_low_disk = False
                    src_dir = self.state.store.bundle_path(manifest.event_dir, manifest.match_dir)
                    dest_dir = shuttle_store.bundle_path(manifest.event_dir, manifest.match_dir)

                    bundle_dirty = False
                    live_rels = live_files_by_bundle[manifest.bundle_id]
                    existing_shuttle = shuttle_store.load_manifest(dest_dir)
                    if existing_shuttle is not None:
                        for old_entry in list(existing_shuttle.files):
                            old_rel = old_entry.relative_path.replace("\\", "/")
                            if old_rel not in live_rels:
                                try:
                                    stale_file = safe_join(dest_dir, old_rel)
                                    if stale_file.is_file():
                                        stale_file.unlink(missing_ok=True)
                                except UnsafePathError:
                                    pass
                                bundle_dirty = True

                    for entry in manifest.files:
                        if entry.category == "field_video" and self.state.is_file_pending_transcode(
                            manifest.bundle_id, entry.relative_path
                        ):
                            has_pending_transcode = True
                            any_pending_transcode = True
                            continue
                        already = await self.state.ledger.is_synced(
                            manifest.bundle_id, entry.relative_path, "shuttle_ssd", entry.sha256
                        )
                        try:
                            src_file = safe_join(src_dir, entry.relative_path)
                            dest_file = safe_join(dest_dir, entry.relative_path)
                        except UnsafePathError as exc:
                            logger.warning(
                                "Skipping unsafe shuttle path in %s: %s", manifest.bundle_id, exc
                            )
                            continue
                        if (
                            already
                            and dest_file.is_file()
                            and dest_file.stat().st_size == entry.size_bytes
                        ):
                            continue
                        if not src_file.is_file():
                            continue

                        min_reserve = (
                            MIN_FREE_VIDEO_BYTES
                            if entry.category in ("field_video", "limelight_video")
                            else MIN_FREE_LOG_BYTES
                        )
                        try:
                            ensure_disk_space(
                                dest_file.parent,
                                needed_bytes=entry.size_bytes,
                                min_free_bytes=min_reserve,
                                label="Shuttle SSD",
                            )
                        except DiskSpaceError as exc:
                            bundle_low_disk = True
                            shuttle_low_disk = True
                            shuttle_low_disk_err = str(exc)
                            self.state.invalidate_disk_usage_cache()
                            continue

                        dest_dir.mkdir(parents=True, exist_ok=True)
                        self.state.shuttle_state_obj = "syncing"
                        self.state.shuttle_device.status = "transferring"
                        self.state.shuttle_device.current_file = entry.original_filename
                        self.state.shuttle_device.detail = f"Mirroring {manifest.display_name}"
                        await self.state.notify(force=False)

                        await self._copy_file_atomic(
                            src_file, dest_file, entry.size_bytes, entry.sha256
                        )
                        await self.state.ledger.mark_sync_status(
                            bundle_id=manifest.bundle_id,
                            relative_path=entry.relative_path,
                            target="shuttle_ssd",
                            sha256=entry.sha256,
                            status="complete",
                        )
                        copied_files += 1
                        bundle_dirty = True

                    # Ensure Shuttle manifest.json reflects latest Cart bundle metadata even when files unchanged
                    dest_manifest = dest_dir / "manifest.json"
                    target_shuttle_status = (
                        "pending" if (has_pending_transcode or bundle_low_disk) else "complete"
                    )
                    if not has_pending_transcode and not bundle_low_disk:
                        complete_count += 1
                    updated = manifest.model_copy(
                        update={
                            "sync_state": manifest.sync_state.model_copy(
                                update={"shuttle_ssd": target_shuttle_status}
                            )
                        }
                    )
                    if bundle_low_disk:
                        # Avoid writing a partial/complete manifest when Shuttle SSD is full.
                        continue
                    if bundle_dirty or not dest_manifest.is_file() or existing_shuttle != updated:
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        await asyncio.to_thread(
                            atomic_write_json, dest_manifest, updated.model_dump(mode="json")
                        )
                    if (
                        not has_pending_transcode
                        and manifest.sync_state.shuttle_ssd != "complete"
                    ):
                        self.state.store.update_sync_state(
                            manifest.bundle_id, shuttle_ssd="complete"
                        )

                if shuttle_low_disk:
                    new_detail = "Shuttle SSD full"
                    new_state = "error"
                    new_dev_status = "error"
                    changed = (
                        copied_files > 0
                        or self.state.shuttle_state_obj != new_state
                        or self.state.shuttle_device.status != new_dev_status
                        or self.state.shuttle_device.detail != new_detail
                        or self.state.shuttle_device.error != shuttle_low_disk_err
                    )
                    self.state.shuttle_state_obj = new_state
                    self.state.shuttle_device.status = new_dev_status
                    self.state.shuttle_device.error = shuttle_low_disk_err
                    self.state.shuttle_device.detail = new_detail
                    if changed:
                        logger.warning(
                            "Shuttle SSD full while mirroring on %s: %s",
                            mount,
                            shuttle_low_disk_err,
                        )
                        await self.state.notify(force=True)
                    return copied_files
                if any_pending_transcode:
                    new_detail = (
                        f"Mirrored {complete_count}/{len(manifests)} · Waiting on video conversion"
                    )
                    new_state = "syncing"
                    new_dev_status = "transferring"
                    new_pct = (complete_count / max(1, len(manifests))) * 100.0
                else:
                    new_detail = f"Mirrored {len(manifests)}/{len(manifests)} match{'es' if len(manifests) != 1 else ''}"
                    new_state = "synced"
                    new_dev_status = "complete"
                    new_pct = 100.0
                changed = (
                    copied_files > 0
                    or self.state.shuttle_state_obj != new_state
                    or self.state.shuttle_device.status != new_dev_status
                    or self.state.shuttle_device.detail != new_detail
                    or self.state.shuttle_device.error is not None
                )
                self.state.shuttle_state_obj = new_state
                self.state.shuttle_device.status = new_dev_status
                self.state.shuttle_device.progress_pct = new_pct
                self.state.shuttle_device.detail = new_detail
                self.state.shuttle_device.error = None
                if changed:
                    await self.state.notify(force=True)
                return copied_files
            except OSError as exc:
                is_full = exc.errno == errno.ENOSPC or isinstance(exc, DiskSpaceError)
                new_detail = "Shuttle SSD full" if is_full else "Shuttle drive read/write error"
                if is_full:
                    self.state.invalidate_disk_usage_cache()
                changed = (
                    self.state.shuttle_state_obj != "error"
                    or self.state.shuttle_device.status != "error"
                    or self.state.shuttle_device.detail != new_detail
                    or self.state.shuttle_device.error != str(exc)
                )
                self.state.shuttle_state_obj = "error"
                self.state.shuttle_device.status = "error"
                self.state.shuttle_device.error = str(exc)
                self.state.shuttle_device.detail = new_detail
                if changed:
                    logger.warning("Shuttle SSD I/O error on %s: %s", mount, exc)
                    await self.state.notify(force=True)
                return copied_files

    async def _copy_file_atomic(
        self, src: Path, dest: Path, expected_size: int, expected_sha256: str
    ) -> None:
        started = time.monotonic()

        def _copy() -> None:
            with StreamingAtomicWriter(
                dest, expected_size=expected_size, expected_sha256=expected_sha256
            ) as writer:
                with open(src, "rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        writer.write(chunk)
                        elapsed = max(0.001, time.monotonic() - started)
                        self.state.shuttle_device.speed_mbps = round(
                            (writer.bytes_written / (1024 * 1024)) / elapsed, 2
                        )

        await asyncio.to_thread(_copy)

    async def safe_eject(self) -> dict[str, str]:
        """Pause mirroring, flush filesystem buffers, and unmount/power-off on Linux."""
        self._eject_requested = True
        self.state.shuttle_state_obj = "ejecting"
        self.state.shuttle_device.status = "attention"
        self.state.shuttle_device.error = None
        self.state.shuttle_device.detail = "Flushing Shuttle SSD... Do not pull yet"
        await self.state.notify(force=True)

        async with self._sync_lock:
            mount = await asyncio.to_thread(self.find_shuttle_mount)
            if mount is not None:
                ok, detail = await asyncio.to_thread(eject_volume, mount)
                if not ok:
                    logger.warning("Volume eject failed for %s: %s", mount, detail)
                    self._eject_requested = False
                    self.state.shuttle_state_obj = "error"
                    self.state.shuttle_device.status = "error"
                    self.state.shuttle_device.error = detail
                    self.state.shuttle_device.detail = f"Eject failed: {detail}"
                    await self.state.notify(force=True)
                    return {"status": "error", "mount": str(mount), "detail": detail}

            self.state.shuttle_state_obj = "safe_to_pull"
            self.state.shuttle_device.status = "complete"
            self.state.shuttle_device.error = None
            self.state.shuttle_device.detail = "SAFE TO PULL SHUTTLE SSD — Carry to Pit PC"
            await self.state.notify(force=True)
            return {"status": "safe_to_pull", "mount": str(mount) if mount else ""}

    async def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.mirror_once()
            except Exception as exc:
                logger.exception("ShuttleMirrorWorker error: %s", exc)
            try:
                await asyncio.wait_for(self.state.shuttle_sync_event.wait(), timeout=2.0)
                self.state.shuttle_sync_event.clear()
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
