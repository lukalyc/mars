"""Headless sync worker, multi-event disk retention, oldest-match eviction, and disconnect auto-open."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import shutil
import stat
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from frc_match_core import (
    BundleEditOp,
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    StreamingAtomicWriter,
    atomic_write_json,
    cleanup_part_files,
    compute_file_sha256,
    is_wpilog_overflow_segment,
)
from frc_match_core.http_security import (
    send_signed_cart_request,
    signed_cart_headers,
    verify_cart_pairing,
)
from frc_match_core.storage import UnsafePathError, safe_join

from . import __version__
from .config import DebriefConfig
from .launcher import open_video_browser
from .network import ensure_usb_ethernet_static_ip

logger = logging.getLogger(__name__)

DiskUsageFn = Callable[[Path], tuple[int, int, int]]
OpenBrowserFn = Callable[[str], bool]
NicHealFn = Callable[[str, int], bool]
CatalogChangedCb = Callable[[], Awaitable[None] | None]


def _default_disk_usage(path: Path) -> tuple[int, int, int]:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    return int(usage.total), int(usage.used), int(usage.free)


def _extract_error_detail(resp: httpx.Response) -> str:
    try:
        payload = resp.json()
    except Exception:
        return f"HTTP {resp.status_code}"
    if isinstance(payload, dict):
        detail = str(payload.get("detail") or "").strip()
        if detail:
            return detail
    return f"HTTP {resp.status_code}"


async def _pairing_http_error_msg(resp: httpx.Response, pairing_token: str) -> str:
    try:
        await resp.aread()
    except Exception:
        pass
    detail = _extract_error_detail(resp)
    if not pairing_token.strip():
        return (
            f"Cart Hub requires a pairing token ({detail}) — "
            "set pairing_token in debrief-config.yaml."
        )
    return (
        f"Cart Hub rejected pairing ({detail}) — "
        "check pairing_token in debrief-config.yaml."
    )


class DebriefSyncEngine:
    """Pulls match bundles from Cart Hub onto a docked ThinkPad debrief laptop."""

    def __init__(
        self,
        config: DebriefConfig,
        *,
        disk_usage_fn: DiskUsageFn | None = None,
        open_browser_fn: OpenBrowserFn | None = None,
        nic_heal_fn: NicHealFn | None = None,
        monotonic_fn: Callable[[], float] | None = None,
        on_catalog_changed: CatalogChangedCb | None = None,
        on_state_changed: CatalogChangedCb | None = None,
    ) -> None:
        self.config = config
        self.store = BundleStore(Path(config.archive_root))
        self.cart_url = config.cart_url.rstrip("/")

        self._disk_usage_fn = disk_usage_fn or _default_disk_usage
        self._open_browser_fn = open_browser_fn or (
            lambda url: open_video_browser(url, configured_exe=config.browser_executable)
        )
        self._nic_heal_fn = nic_heal_fn or ensure_usb_ethernet_static_ip
        self._monotonic_fn = monotonic_fn or time.monotonic
        self._on_catalog_changed = on_catalog_changed
        self._on_state_changed = on_state_changed

        self._stop_event = asyncio.Event()
        self._sync_lock = asyncio.Lock()
        self._startup_cleaned = False
        self._sha256_cache: dict[tuple[str, int, int], str] = {}
        self._last_acked_signature: str | None = None
        self._last_acked_manifest_updated_at: datetime | None = None

        self.link_state: str = "undocked"
        self.cart_active_event: str | None = None
        self.last_error: str | None = None
        self.last_synced_bundle_id: str | None = None

        self._docked_since_mono: float | None = None
        self._consecutive_disconnects: int = 0
        self._last_auto_open_mono: float = -1e9
        self._last_nic_heal_mono: float = -1e9
        self._nic_just_configured: bool = False
        self._applied_edit_order: list[str] = self._load_applied_edit_ids()
        self._applied_edit_ids: set[str] = set(self._applied_edit_order)
        self._evicted_bundle_ids: set[str] = self._load_evicted_ids()
        self.evicted_count: int = len(self._evicted_bundle_ids)
        self._pending_transcode_files: set[tuple[str, str]] = set()

    def _load_applied_edit_ids(self) -> list[str]:
        path = self.config.edits_state_path
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                seen: set[str] = set()
                ordered: list[str] = []
                for item in raw:
                    if isinstance(item, str) and item.strip() and item not in seen:
                        seen.add(item)
                        ordered.append(item)
                return ordered[-2000:]
        except Exception:
            pass
        return []

    def _save_applied_edit_ids(self) -> None:
        try:
            self.config.edits_state_path.parent.mkdir(parents=True, exist_ok=True)
            trimmed = self._applied_edit_order[-2000:]
            self._applied_edit_order = trimmed
            atomic_write_json(self.config.edits_state_path, trimmed)
        except Exception as exc:
            logger.debug("Could not persist applied edit IDs: %s", exc)

    def _record_applied_edit_id(self, op_id: str) -> None:
        if op_id in self._applied_edit_ids:
            return
        self._applied_edit_ids.add(op_id)
        self._applied_edit_order.append(op_id)
        if len(self._applied_edit_order) > 2000:
            dropped = self._applied_edit_order.pop(0)
            self._applied_edit_ids.discard(dropped)

    def _load_evicted_ids(self) -> set[str]:
        path = self.config.evicted_state_path
        if not path.is_file():
            return set()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return {str(item) for item in raw if isinstance(item, str) and item.strip()}
        except Exception:
            pass
        return set()

    def _save_evicted_ids(self) -> None:
        try:
            self.config.evicted_state_path.parent.mkdir(parents=True, exist_ok=True)
            trimmed = sorted(self._evicted_bundle_ids)[-500:]
            atomic_write_json(self.config.evicted_state_path, trimmed)
        except Exception as exc:
            logger.debug("Could not persist evicted bundle list: %s", exc)

    def _player_root_url(self) -> str:
        host = self.config.player_host.strip() or "127.0.0.1"
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        return f"http://{host}:{self.config.player_port}/"

    async def _emit_catalog_changed(self) -> None:
        if self._on_catalog_changed is None:
            return
        try:
            res = self._on_catalog_changed()
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.debug("on_catalog_changed hook failed: %s", exc)

    async def _emit_state_changed(self) -> None:
        if self._on_state_changed is None:
            return
        try:
            res = self._on_state_changed()
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.debug("on_state_changed hook failed: %s", exc)

    async def _set_link_state(self, state: str, *, error: str | None | object = ...) -> None:
        prev_state = self.link_state
        prev_error = self.last_error
        self.link_state = state
        if error is not ...:
            self.last_error = error  # type: ignore[assignment]
        if self.link_state != prev_state or self.last_error != prev_error:
            await self._emit_state_changed()

    def cleanup_startup_parts(self) -> int:
        return cleanup_part_files(self.store.root)

    def stop(self) -> None:
        self._stop_event.set()

    def disk_metrics(self) -> tuple[int | None, int | None]:
        try:
            total, _used, free = self._disk_usage_fn(self.store.root)
            return free, total
        except OSError:
            return None, None

    def _effective_min_free_bytes(self, total_bytes: int) -> int:
        # On 128 GB class drives use 15 GB headroom; on 256+ GB drives use configured floor (20 GB).
        if total_bytes > 0 and total_bytes <= 160 * (1024**3):
            floor_gb = min(float(self.config.min_free_gb), 15.0)
        else:
            floor_gb = float(self.config.min_free_gb)
        return max(0, int(floor_gb * (1024**3)))

    def _store_cached_sha256(self, path: Path, size: int, mtime_ns: int, digest: str) -> None:
        path_str = str(path)
        for old_key in [k for k in self._sha256_cache if k[0] == path_str]:
            self._sha256_cache.pop(old_key, None)
        if len(self._sha256_cache) >= 4096:
            self._sha256_cache.clear()
        self._sha256_cache[(path_str, size, mtime_ns)] = digest

    def _evict_cached_bundle(self, bundle_dir: Path) -> None:
        prefix = str(bundle_dir)
        sep_prefix = prefix + os.sep
        for k in [k for k in self._sha256_cache if k[0] == prefix or k[0].startswith(sep_prefix)]:
            self._sha256_cache.pop(k, None)

    async def _cached_file_sha256(self, path: Path, size: int, mtime_ns: int) -> str:
        key = (str(path), size, mtime_ns)
        cached = self._sha256_cache.get(key)
        if cached is not None:
            return cached
        digest = await asyncio.to_thread(compute_file_sha256, path)
        self._store_cached_sha256(path, size, mtime_ns, digest)
        return digest

    def _remove_bundle_strict(self, bdir: Path, bundle_id: str) -> bool:
        """Delete a bundle strictly, aborting cleanly if AdvantageScope holds any log file open."""
        if not bdir.exists():
            self._evict_cached_bundle(bdir)
            self.store.delete_bundle(bundle_id)
            return True

        files: list[Path] = []
        for root_dir, _dirs, filenames in os.walk(bdir):
            for fname in filenames:
                if fname == "manifest.json":
                    continue
                files.append(Path(root_dir) / fname)

        # Unlink robot logs first: if AdvantageScope locks a .wpilog/.wpilogxz/.hoot file, abort BEFORE touching video.
        def _priority(p: Path) -> tuple[int, str]:
            name = p.name.lower()
            if name.endswith((".wpilog", ".wpilogxz", ".hoot", ".dslog")):
                return (0, str(p))
            return (1, str(p))

        files.sort(key=_priority)
        deleted_rels: list[str] = []
        for fp in files:
            try:
                fp.unlink()
                try:
                    deleted_rels.append(fp.relative_to(bdir).as_posix())
                except ValueError:
                    pass
            except OSError as exc:
                logger.warning(
                    "Skipping eviction of %s because file is locked (%s): %s",
                    bundle_id,
                    fp.name,
                    exc,
                )
                if deleted_rels:
                    self._evict_cached_bundle(bdir)
                    for rel in deleted_rels:
                        try:
                            self.store.delete_file(bundle_id, rel)
                        except Exception:
                            pass
                return False

        self._evict_cached_bundle(bdir)
        self.store.delete_bundle(bundle_id)
        return True

    async def _ensure_space_for_bytes(
        self,
        needed_bytes: int,
        *,
        protected_bundle_ids: set[str],
        cart_active_event: str | None,
    ) -> tuple[bool, int | None, int | None]:
        """Evict oldest unlocked matches until disk_free >= needed_bytes + min_free_bytes."""
        total_bytes, _used_bytes, free_bytes = await asyncio.to_thread(
            self._disk_usage_fn, self.store.root
        )
        floor_bytes = self._effective_min_free_bytes(total_bytes)
        if free_bytes >= needed_bytes + floor_bytes:
            return True, free_bytes, total_bytes

        locked_ids: set[str] = set()
        evicted_any = False

        # Infer newest local event when Cart active event isn't set so prior events still evict first.
        local_bundles = self.store.list_bundles()
        effective_active_event = cart_active_event
        if not effective_active_event and local_bundles:
            newest_b = max(local_bundles, key=lambda m: (m.created_at, m.updated_at))
            effective_active_event = newest_b.event_dir

        while free_bytes < needed_bytes + floor_bytes:
            candidates = [
                b
                for b in self.store.list_bundles()
                if b.bundle_id not in protected_bundle_ids and b.bundle_id not in locked_ids
            ]
            if not candidates:
                break

            # Sort: prior events first (False < True), then oldest created_at first.
            candidates.sort(
                key=lambda b: (
                    b.event_dir == effective_active_event,
                    b.created_at,
                    b.bundle_id,
                )
            )
            victim = candidates[0]
            bdir = self.store.bundle_path(victim.event_dir, victim.match_dir)
            removed = await asyncio.to_thread(self._remove_bundle_strict, bdir, victim.bundle_id)
            if not removed:
                locked_ids.add(victim.bundle_id)
                continue

            self._evicted_bundle_ids.add(victim.bundle_id)
            self.evicted_count = len(self._evicted_bundle_ids)
            evicted_any = True
            logger.info(
                "Evicted oldest local match %s (%s) to free disk space for incoming matches",
                victim.bundle_id,
                victim.event_dir,
            )
            total_bytes, _used_bytes, free_bytes = await asyncio.to_thread(
                self._disk_usage_fn, self.store.root
            )

        if evicted_any:
            await asyncio.to_thread(self._save_evicted_ids)
            await self._emit_catalog_changed()

        return (free_bytes >= needed_bytes + floor_bytes), free_bytes, total_bytes

    async def _enforce_max_retained_events(self, cart_active_event: str | None) -> None:
        cap = int(self.config.max_retained_events)
        if cap <= 0:
            return
        bundles = self.store.list_bundles()
        event_latest: dict[str, datetime] = {}
        for b in bundles:
            prev = event_latest.get(b.event_dir)
            ts = b.created_at
            if prev is None or ts > prev:
                event_latest[b.event_dir] = ts
        if cart_active_event and cart_active_event in event_latest:
            # Keep active event always ranked first.
            event_latest[cart_active_event] = datetime.max.replace(
                tzinfo=next(iter(event_latest.values())).tzinfo
            )
        ordered_events = sorted(event_latest.keys(), key=lambda ev: event_latest[ev], reverse=True)
        drop_events = set(ordered_events[cap:])
        if not drop_events:
            return
        changed = False
        for b in bundles:
            if b.event_dir not in drop_events:
                continue
            bdir = self.store.bundle_path(b.event_dir, b.match_dir)
            if await asyncio.to_thread(self._remove_bundle_strict, bdir, b.bundle_id):
                self._evicted_bundle_ids.add(b.bundle_id)
                self.evicted_count = len(self._evicted_bundle_ids)
                changed = True
        if changed:
            await asyncio.to_thread(self._save_evicted_ids)
            await self._emit_catalog_changed()

    async def _send_heartbeat(
        self,
        client: httpx.AsyncClient,
        *,
        status: str,
        bundle: MatchManifest | None = None,
        progress_pct: float = 0.0,
        files_synced: int = 0,
        detail: str = "",
        free_bytes: int | None = None,
        total_bytes: int | None = None,
        raise_on_transport_error: bool = False,
    ) -> None:
        if free_bytes is None or total_bytes is None:
            free_bytes, total_bytes = await asyncio.to_thread(self.disk_metrics)
        try:
            await send_signed_cart_request(
                client,
                self.cart_url,
                self.config.pairing_token,
                "POST",
                f"{self.cart_url}/api/debrief/heartbeat",
                json={
                    "device_id": self.config.device_id,
                    "label": self.config.label,
                    "status": status,
                    "synced_bundle_id": bundle.bundle_id if bundle else None,
                    "synced_display_name": bundle.display_name if bundle else None,
                    "progress_pct": progress_pct,
                    "files_synced": files_synced,
                    "detail": detail,
                    "disk_free_bytes": free_bytes,
                    "disk_total_bytes": total_bytes,
                    "evicted_count": self.evicted_count,
                    "agent_version": __version__,
                },
                timeout=httpx.Timeout(connect=2.0, read=3.0, write=3.0, pool=2.0),
            )
        except PermissionError:
            raise
        except (httpx.TransportError, OSError):
            if raise_on_transport_error:
                raise
        except Exception:
            pass

    async def _reconcile_cart_edits(self, client: httpx.AsyncClient) -> None:
        """Apply Cart-originated deletes/moves out of matches without wiping past events."""
        try:
            resp = await send_signed_cart_request(
                client,
                self.cart_url,
                self.config.pairing_token,
                "GET",
                f"{self.cart_url}/api/edits",
                params={"role": "debrief", "device_id": self.config.device_id, "limit": 500},
                verify_response=bool(self.config.pairing_token.strip()),
            )
            if resp.status_code != 200:
                return
            ops = [BundleEditOp.model_validate(item) for item in resp.json()]
        except PermissionError:
            raise
        except Exception:
            return

        changed = False
        new_ids_recorded = False
        for op in ops:
            if op.op_id in self._applied_edit_ids:
                continue

            local = self.store.get_bundle(op.src_bundle_id)
            if local is None:
                self._record_applied_edit_id(op.op_id)
                new_ids_recorded = True
                continue
            bdir, _manifest = local
            if op.op_type in ("delete_bundle", "reassign_bundle"):
                if not self._remove_bundle_strict(bdir, op.src_bundle_id):
                    continue
                self._record_applied_edit_id(op.op_id)
                new_ids_recorded = True
                changed = True
            elif op.op_type in ("delete_file", "move_file") and op.src_relative_path:
                try:
                    removed = self.store.delete_file(op.src_bundle_id, op.src_relative_path)
                except OSError as exc:
                    logger.warning(
                        "Deferring edit op %s because %s/%s is locked: %s",
                        op.op_id,
                        op.src_bundle_id,
                        op.src_relative_path,
                        exc,
                    )
                    continue
                self._record_applied_edit_id(op.op_id)
                new_ids_recorded = True
                if removed:
                    changed = True
            else:
                self._record_applied_edit_id(op.op_id)
                new_ids_recorded = True

        if new_ids_recorded:
            await asyncio.to_thread(self._save_applied_edit_ids)
        if changed:
            await self._emit_catalog_changed()

    def _select_bundle_entries(
        self,
        rmanifest: MatchManifest,
        *,
        pending_transcode: set[str],
        pending_transcode_files: set[tuple[str, str]] | None = None,
    ) -> list[BundleFileEntry]:
        mp4_rels = {
            f.relative_path.replace("\\", "/")
            for f in rmanifest.files
            if f.category == "limelight_video" and f.original_filename.lower().endswith(".mp4")
        }
        is_converting = rmanifest.bundle_id in pending_transcode
        selected: list[BundleFileEntry] = []
        for entry in rmanifest.files:
            norm_rel = entry.relative_path.replace("\\", "/")
            if pending_transcode_files and (rmanifest.bundle_id, norm_rel) in pending_transcode_files:
                continue
            filename = norm_rel.rsplit("/", 1)[-1]
            orig_name = (
                entry.original_filename.replace("\\", "/").rsplit("/", 1)[-1]
                if entry.original_filename
                else ""
            )
            if entry.category in ("robot_log", "ds_log") and (
                is_wpilog_overflow_segment(filename)
                or (orig_name and is_wpilog_overflow_segment(orig_name))
                or (entry.wpilog_segment is not None and entry.wpilog_segment >= 2)
            ):
                logger.debug(
                    "Skipping wpilog overflow segment in %s: %s (original=%r, segment=%r)",
                    rmanifest.bundle_id,
                    entry.relative_path,
                    entry.original_filename,
                    entry.wpilog_segment,
                )
                continue
            if (
                entry.category == "limelight_video"
                and entry.original_filename.lower().endswith(".avi")
            ):
                expected_mp4 = str(Path(entry.relative_path).with_suffix(".mp4")).replace("\\", "/")
                if expected_mp4 in mp4_rels or is_converting:
                    continue
            selected.append(entry)
        return selected

    async def _estimate_missing_bytes(
        self,
        rmanifest: MatchManifest,
        entries: list[BundleFileEntry],
        *,
        heartbeat_cb: Callable[[], Awaitable[None]] | None = None,
    ) -> int:
        bdir = self.store.bundle_path(rmanifest.event_dir, rmanifest.match_dir)
        missing = 0
        last_hb_mono = self._monotonic_fn()
        for entry in entries:
            try:
                dest = safe_join(bdir, entry.relative_path)
            except UnsafePathError:
                continue
            try:
                st = dest.stat()
            except OSError:
                st = None
            if st is not None and stat.S_ISREG(st.st_mode) and st.st_size == entry.size_bytes:
                if heartbeat_cb is not None and (self._monotonic_fn() - last_hb_mono) >= 2.5:
                    last_hb_mono = self._monotonic_fn()
                    await heartbeat_cb()
                if await self._cached_file_sha256(dest, st.st_size, st.st_mtime_ns) == entry.sha256:
                    continue
            missing += int(entry.size_bytes)
        return missing

    def _reconcile_bundle_stale_files(
        self,
        rmanifest: MatchManifest,
        expected_entries: list[BundleFileEntry],
        pending_transcode_files: set[tuple[str, str]] | None = None,
    ) -> bool:
        bdir = self.store.bundle_path(rmanifest.event_dir, rmanifest.match_dir)
        remote_rels = {f.relative_path.replace("\\", "/") for f in rmanifest.files}
        expected_rels = {e.relative_path.replace("\\", "/") for e in expected_entries}
        local_m = self.store.load_manifest(bdir)
        if local_m is None:
            return False
        local_rels = {lf.relative_path.replace("\\", "/") for lf in local_m.files}
        pending_refs = pending_transcode_files if pending_transcode_files is not None else self._pending_transcode_files
        changed = False
        for lf in list(local_m.files):
            norm_rel = lf.relative_path.replace("\\", "/")
            if norm_rel in expected_rels:
                continue
            # Keep already-synced files locally while Cart is transcoding their replacement.
            if norm_rel in remote_rels and pending_refs and (rmanifest.bundle_id, norm_rel) in pending_refs:
                continue
            # Keep raw .avi locally until transcoded .mp4 has verified on disk.
            if (
                lf.category == "limelight_video"
                and lf.original_filename.lower().endswith(".avi")
                and norm_rel in remote_rels
            ):
                expected_mp4 = PurePosixPath(norm_rel).with_suffix(".mp4").as_posix()
                try:
                    mp4_on_disk = safe_join(bdir, expected_mp4).is_file()
                except UnsafePathError:
                    mp4_on_disk = False
                if expected_mp4 not in local_rels or not mp4_on_disk:
                    continue
            try:
                s_path = safe_join(bdir, lf.relative_path)
                for k in [k for k in self._sha256_cache if k[0] == str(s_path)]:
                    self._sha256_cache.pop(k, None)
            except UnsafePathError:
                pass
            try:
                if self.store.delete_file(rmanifest.bundle_id, lf.relative_path):
                    changed = True
            except OSError as exc:
                logger.debug(
                    "Deferring stale file removal for %s/%s (%s)",
                    rmanifest.bundle_id,
                    lf.relative_path,
                    exc,
                )
        return changed

    async def _sync_single_bundle(
        self,
        client: httpx.AsyncClient,
        rmanifest: MatchManifest,
        entries: list[BundleFileEntry],
        *,
        protected_bundle_ids: set[str],
        cart_active_event: str | None,
        is_latest_phase: bool,
        backfill_heartbeat: dict[str, Any] | None = None,
        should_yield: Callable[[], Awaitable[bool]] | None = None,
    ) -> tuple[int, bool, bool]:
        """Download missing files for one bundle. Returns (pulled_count, had_404, stop_cycle).

        During backfill, `backfill_heartbeat` is reported instead of this bundle's own progress so
        Cart keeps showing the newest match's status, and `should_yield` is checked before each
        download so a newly arrived match never waits for the whole backfill.
        """
        pulled = 0
        had_missing = False

        async def _report_progress(
            filename: str, bytes_done: int, files_done: int, *, raise_on_transport_error: bool = False
        ) -> None:
            if backfill_heartbeat is not None:
                await self._send_heartbeat(
                    client,
                    **backfill_heartbeat,
                    raise_on_transport_error=raise_on_transport_error,
                )
                return
            await self._send_heartbeat(
                client,
                status="syncing",
                bundle=rmanifest,
                progress_pct=min(99.0, (bytes_done / total_bundle_bytes) * 100.0),
                files_synced=files_done,
                detail=f"Pulling {rmanifest.display_name}: {filename}",
                raise_on_transport_error=raise_on_transport_error,
            )

        async def _hash_keepalive() -> None:
            if backfill_heartbeat is not None:
                await self._send_heartbeat(
                    client, **backfill_heartbeat, raise_on_transport_error=True
                )
            elif is_latest_phase:
                is_already_synced = (
                    self.link_state == "docked_ready"
                    and self.last_synced_bundle_id == rmanifest.bundle_id
                )
                hb_status = "ready" if is_already_synced else "idle"
                await self._send_heartbeat(
                    client,
                    status=hb_status,
                    bundle=rmanifest,
                    detail=(
                        f"{rmanifest.display_name} synced · Ready to grab"
                        if is_already_synced
                        else f"Checking {rmanifest.display_name}..."
                    ),
                    raise_on_transport_error=True,
                )

        missing_bytes = await self._estimate_missing_bytes(
            rmanifest, entries, heartbeat_cb=_hash_keepalive
        )
        if missing_bytes > 0:
            if is_latest_phase:
                await self._set_link_state("docked_syncing")
            ok_space, free_bytes, total_bytes = await self._ensure_space_for_bytes(
                missing_bytes,
                protected_bundle_ids=protected_bundle_ids | {rmanifest.bundle_id},
                cart_active_event=cart_active_event,
            )
            if not ok_space:
                msg = (
                    f"Low disk space ({round((free_bytes or 0) / (1024**3), 1)} GB free) "
                    f"for {rmanifest.display_name}"
                )
                logger.warning(msg)
                if is_latest_phase:
                    await self._set_link_state("error", error=msg)
                    await self._send_heartbeat(
                        client,
                        status="error",
                        bundle=rmanifest,
                        detail=msg,
                        free_bytes=free_bytes,
                        total_bytes=total_bytes,
                    )
                else:
                    await self._set_link_state(self.link_state, error=msg)
                return pulled, had_missing, True

        try:
            bdir, local_m = self.store.ensure_bundle(
                event_code=rmanifest.event_code,
                season_year=rmanifest.season_year,
                match_type=rmanifest.match_type,
                match_number=rmanifest.match_number,
                display_name=rmanifest.display_name,
                event_dir=rmanifest.event_dir,
                match_dir=rmanifest.match_dir,
                bundle_id=rmanifest.bundle_id,
                bundle_kind=rmanifest.bundle_kind,
                drive_approval=rmanifest.drive_approval,
                custom_label=rmanifest.custom_label,
            )
            if local_m.created_at != rmanifest.created_at:
                local_m.created_at = rmanifest.created_at
                self.store.save_manifest(bdir, local_m)
        except UnsafePathError:
            return 0, False, False

        total_bundle_bytes = max(1, sum(max(0, int(e.size_bytes)) for e in entries))
        done_files = 0
        done_bytes = 0
        for entry in entries:
            try:
                dest = safe_join(bdir, entry.relative_path)
            except UnsafePathError:
                continue
            try:
                st = dest.stat()
            except OSError:
                st = None
            if st is not None and stat.S_ISREG(st.st_mode) and st.st_size == entry.size_bytes:
                if await self._cached_file_sha256(dest, st.st_size, st.st_mtime_ns) == entry.sha256:
                    done_files += 1
                    done_bytes += max(0, int(entry.size_bytes))
                    continue

            if should_yield is not None and await should_yield():
                if pulled > 0:
                    await self._emit_catalog_changed()
                return pulled, had_missing, True

            await _report_progress(entry.original_filename, done_bytes, done_files)
            last_hb_mono = self._monotonic_fn()
            encoded_rel = quote_rel_path(entry.relative_path)
            file_url = f"{self.cart_url}/api/bundles/{quote_seg(rmanifest.bundle_id)}/files/{encoded_rel}"
            dl_params = {"role": "debrief", "device_id": self.config.device_id}
            pairing_error = False
            try:
                try:
                    dl_headers, _ = await signed_cart_headers(
                        client,
                        self.cart_url,
                        self.config.pairing_token,
                        "GET",
                        file_url,
                        params=dl_params,
                    )
                except PermissionError:
                    pairing_error = True
                    raise
                async with client.stream(
                    "GET",
                    file_url,
                    params=dl_params,
                    headers=dl_headers,
                ) as sresp:
                    sresp.raise_for_status()
                    writer = StreamingAtomicWriter(
                        dest, expected_size=entry.size_bytes, expected_sha256=entry.sha256
                    )
                    try:
                        await asyncio.to_thread(writer.open)
                        async for chunk in sresp.aiter_bytes(chunk_size=1024 * 1024):
                            await asyncio.to_thread(writer.write, chunk)
                            now_hb = self._monotonic_fn()
                            if (now_hb - last_hb_mono) >= 2.5:
                                last_hb_mono = now_hb
                                try:
                                    await _report_progress(
                                        entry.original_filename,
                                        done_bytes + writer.bytes_written,
                                        done_files,
                                        raise_on_transport_error=True,
                                    )
                                except PermissionError:
                                    pairing_error = True
                                    raise
                        await asyncio.to_thread(writer.commit)
                    except BaseException:
                        await asyncio.to_thread(writer.abort)
                        raise
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    logger.warning(
                        "Skipping missing Cart file (%s/%s): HTTP 404",
                        rmanifest.bundle_id,
                        entry.relative_path,
                    )
                    had_missing = True
                    continue
                if exc.response.status_code == 403:
                    msg = await _pairing_http_error_msg(exc.response, self.config.pairing_token)
                else:
                    msg = f"Cart HTTP {exc.response.status_code} on {entry.original_filename}"
                logger.warning(msg)
                if is_latest_phase:
                    await self._set_link_state("error", error=msg)
                    await self._send_heartbeat(client, status="error", bundle=rmanifest, detail=msg)
                else:
                    await self._set_link_state(self.link_state, error=msg)
                return pulled, True, True
            except ValueError as exc:
                msg = f"Integrity check failed for {entry.original_filename}: {exc}"
                logger.warning(msg)
                if is_latest_phase:
                    await self._set_link_state("error", error=msg)
                    await self._send_heartbeat(client, status="error", bundle=rmanifest, detail=msg)
                else:
                    await self._set_link_state(self.link_state, error=msg)
                return pulled, True, True
            except OSError as exc:
                if pairing_error and isinstance(exc, PermissionError):
                    raise
                msg = f"Disk write error on {rmanifest.display_name}: {exc}"
                logger.warning(msg)
                if is_latest_phase:
                    await self._set_link_state("error", error=msg)
                else:
                    await self._set_link_state(self.link_state, error=msg)
                return pulled, had_missing, True

            try:
                st_new = dest.stat()
                self._store_cached_sha256(dest, st_new.st_size, st_new.st_mtime_ns, writer.sha256)
            except OSError:
                pass
            await asyncio.to_thread(
                self.store.record_file, bdir, entry, reset_downstream_sync=False
            )
            pulled += 1
            done_files += 1
            done_bytes += max(0, int(entry.size_bytes))

        if self._reconcile_bundle_stale_files(rmanifest, entries) or pulled > 0:
            await self._emit_catalog_changed()

        return pulled, had_missing, False

    async def _handle_disconnect(self) -> None:
        now = self._monotonic_fn()
        self._consecutive_disconnects += 1
        await self._set_link_state("undocked", error=None)

        if self.config.auto_configure_usb_nic and (now - self._last_nic_heal_mono) >= 2.0:
            self._last_nic_heal_mono = now
            try:
                configured = await asyncio.to_thread(self._nic_heal_fn, self.config.debrief_ip, 24)
                if configured:
                    self._nic_just_configured = True
            except Exception:
                pass

        if (
            self._docked_since_mono is not None
            and self._consecutive_disconnects >= max(1, int(self.config.disconnect_probe_threshold))
        ):
            docked_seconds = now - self._docked_since_mono
            self._docked_since_mono = None
            self._last_acked_signature = None
            self._last_acked_manifest_updated_at = None
            if (
                self.config.auto_open_on_disconnect
                and docked_seconds >= float(self.config.min_dock_seconds_for_auto_open)
                and (now - self._last_auto_open_mono) >= float(self.config.auto_open_cooldown_seconds)
            ):
                self._last_auto_open_mono = now
                root_url = self._player_root_url()
                logger.info("Cart disconnected after %.1fs dock -> opening Video Browser (%s)", docked_seconds, root_url)
                try:
                    await asyncio.to_thread(self._open_browser_fn, root_url)
                except Exception as exc:
                    logger.warning("Failed to launch Video Browser on disconnect: %s", exc)

    async def sync_once(self, *, http_client: httpx.AsyncClient | None = None) -> int:
        async with self._sync_lock:
            return await self._sync_once_locked(http_client=http_client)

    async def _fetch_cart_bundles(
        self, client: httpx.AsyncClient
    ) -> tuple[list[MatchManifest], set[str]]:
        """List Cart matches (active event first, then newest) and bundle IDs still transcoding."""
        params: dict[str, str] = {"role": "debrief", "device_id": self.config.device_id}
        if self.config.include_test_runs:
            params["include_test_runs"] = "1"
        resp = await send_signed_cart_request(
            client,
            self.cart_url,
            self.config.pairing_token,
            "GET",
            f"{self.cart_url}/api/bundles",
            params=params,
            verify_response=bool(self.config.pairing_token.strip()),
        )
        resp.raise_for_status()

        cart_active_event = resp.headers.get("x-cart-active-event") or None
        if cart_active_event:
            self.cart_active_event = cart_active_event
        pending_hdr = resp.headers.get("x-cart-transcode-pending-bundles", "")
        pending_transcode = {b.strip() for b in pending_hdr.split(",") if b.strip()}
        pending_files: set[tuple[str, str]] = set()
        raw_pf = resp.headers.get("x-cart-transcode-pending-files", "")
        if raw_pf:
            try:
                parsed_pf = json.loads(raw_pf)
                if isinstance(parsed_pf, list):
                    for pair in parsed_pf:
                        if isinstance(pair, list) and len(pair) == 2:
                            pending_files.add((str(pair[0]), str(pair[1]).replace("\\", "/")))
            except Exception as exc:
                logger.debug("Ignoring malformed X-Cart-Transcode-Pending-Files header: %s", exc)
        self._pending_transcode_files = pending_files

        manifests = [MatchManifest.model_validate(item) for item in resp.json()]
        manifests = [
            m for m in manifests if self.config.include_test_runs or m.bundle_kind == "match"
        ]
        # Rank by created_at: Cart bumps updated_at whenever Pit or the shuttle SSD copies a match,
        # which would make an old match look like the one the crew is waiting for.
        manifests.sort(
            key=lambda m: (
                m.event_dir == (self.cart_active_event or ""),
                m.created_at,
                m.updated_at,
            ),
            reverse=True,
        )
        return manifests, pending_transcode

    def _newest_target_signature(
        self, manifests: list[MatchManifest], pending_transcode: set[str]
    ) -> tuple[str, bool, tuple[tuple[str, str], ...]] | None:
        """Identify the match Phase 1 would sync now, including its files and transcode state."""
        for m in manifests:
            if m.bundle_id in self._evicted_bundle_ids:
                continue
            entries = self._select_bundle_entries(
                m,
                pending_transcode=pending_transcode,
                pending_transcode_files=self._pending_transcode_files,
            )
            return (
                m.bundle_id,
                m.bundle_id in pending_transcode,
                tuple((e.relative_path, e.sha256) for e in entries),
            )
        return None

    async def _sync_once_locked(self, *, http_client: httpx.AsyncClient | None = None) -> int:
        if not self._startup_cleaned:
            self._startup_cleaned = True
            await asyncio.to_thread(self.cleanup_startup_parts)

        own_client = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.0, read=8.0, write=5.0, pool=2.0)
        )
        pulled = 0
        try:
            if self.config.pairing_token.strip():
                await verify_cart_pairing(client, self.cart_url, self.config.pairing_token)
            manifests, pending_transcode = await self._fetch_cart_bundles(client)

            now = self._monotonic_fn()
            last_cart_check_mono = now
            self._consecutive_disconnects = 0
            was_undocked = self._docked_since_mono is None
            if was_undocked:
                await self._send_heartbeat(
                    client,
                    status="idle",
                    detail="Docked · Checking matches...",
                    raise_on_transport_error=True,
                )
                self._docked_since_mono = now

            await self._reconcile_cart_edits(client)

            # Prune deleted/reassigned bundles inside Cart's current Active Event ONLY when
            # Cart actually advertises at least one bundle in that active event — never wipe
            # every local match just because a Cart was cleared, swapped, or returned empty.
            has_active_event_bundles = bool(
                self.cart_active_event
                and any(m.event_dir == self.cart_active_event for m in manifests)
            )
            valid_active_ids = {m.bundle_id for m in manifests}
            pruned_any = False
            if has_active_event_bundles and self.cart_active_event:
                for local_b in self.store.list_bundles():
                    if (
                        local_b.event_dir == self.cart_active_event
                        and local_b.bundle_id not in valid_active_ids
                    ):
                        bdir = self.store.bundle_path(local_b.event_dir, local_b.match_dir)
                        if self._remove_bundle_strict(bdir, local_b.bundle_id):
                            pruned_any = True
            if pruned_any:
                await self._emit_catalog_changed()

            if not manifests:
                self._last_acked_signature = None
                self._last_acked_manifest_updated_at = None
                await self._set_link_state("docked_ready", error=None)
                await self._send_heartbeat(
                    client, status="idle", detail="Docked · Waiting for match"
                )
                return 0

            # Prune evicted IDs that Cart no longer advertises unless disk is still full.
            targets = [m for m in manifests if m.bundle_id not in self._evicted_bundle_ids]
            if not targets:
                await self._set_link_state(
                    "error", error=self.last_error or "Low disk space on debrief laptop"
                )
                await self._send_heartbeat(
                    client,
                    status="error",
                    bundle=manifests[0],
                    detail=self.last_error or "Low disk space on debrief laptop",
                )
                return 0

            latest = targets[0]
            latest_entries = self._select_bundle_entries(
                latest,
                pending_transcode=pending_transcode,
                pending_transcode_files=self._pending_transcode_files,
            )
            protected = {latest.bundle_id}
            if latest.bundle_id in pending_transcode:
                await self._set_link_state("docked_syncing")

            # Phase 1: Pull newest match first & ACK immediately so flight crew can grab tablet fast.
            p1, had_404, low_space_latest = await self._sync_single_bundle(
                client,
                latest,
                latest_entries,
                protected_bundle_ids=protected,
                cart_active_event=self.cart_active_event,
                is_latest_phase=True,
            )
            pulled += p1
            if low_space_latest:
                return pulled

            free_bytes, total_bytes = await asyncio.to_thread(self.disk_metrics)
            latest_heartbeat: dict[str, Any] = {
                "status": "syncing",
                "bundle": latest,
                "files_synced": len(latest_entries),
            }
            already_acked = False
            if latest.bundle_id in pending_transcode:
                latest_heartbeat["progress_pct"] = 92.0
                latest_heartbeat["detail"] = (
                    f"Waiting for {latest.display_name} video conversion..."
                )
            elif had_404:
                latest_heartbeat["progress_pct"] = 90.0
                latest_heartbeat["detail"] = (
                    f"{latest.display_name} partial sync · waiting for missing file"
                )
            else:
                has_pending_field = any(
                    bid == latest.bundle_id for bid, _ in self._pending_transcode_files
                )
                latest_heartbeat["status"] = "ready"
                latest_heartbeat["progress_pct"] = 100.0
                latest_heartbeat["detail"] = (
                    f"{latest.display_name} synced · Ready (field video converting)"
                    if has_pending_field
                    else f"{latest.display_name} synced · Ready to grab"
                )
                sig = (
                    f"{latest.bundle_id}:{len(latest_entries)}:"
                    f"{','.join(f.sha256[:8] for f in latest_entries)}"
                )
                needs_reack = (
                    latest.sync_state.debrief_devices != "complete"
                    and latest.updated_at != self._last_acked_manifest_updated_at
                )
                if p1 > 0 or sig != self._last_acked_signature or needs_reack:
                    ack_resp = await send_signed_cart_request(
                        client,
                        self.cart_url,
                        self.config.pairing_token,
                        "POST",
                        f"{self.cart_url}/api/debrief/ack",
                        json={
                            "device_id": self.config.device_id,
                            "label": self.config.label,
                            "bundle_id": latest.bundle_id,
                            "files_synced": len(latest_entries),
                            "disk_free_bytes": free_bytes,
                            "disk_total_bytes": total_bytes,
                            "evicted_count": self.evicted_count,
                            "agent_version": __version__,
                        },
                    )
                    ack_resp.raise_for_status()
                    self._last_acked_signature = sig
                    self._last_acked_manifest_updated_at = latest.updated_at
                    already_acked = True
                self.last_synced_bundle_id = latest.bundle_id
                await self._set_link_state("docked_ready", error=None)
            if not already_acked:
                await self._send_heartbeat(
                    client, **latest_heartbeat, free_bytes=free_bytes, total_bytes=total_bytes
                )

            phase1_signature = self._newest_target_signature(manifests, pending_transcode)
            recheck_seconds = max(0.5, float(self.config.poll_interval_seconds))

            async def _newest_target_changed() -> bool:
                nonlocal last_cart_check_mono
                now_check = self._monotonic_fn()
                if (now_check - last_cart_check_mono) < recheck_seconds:
                    return False
                last_cart_check_mono = now_check
                try:
                    current, current_pending = await self._fetch_cart_bundles(client)
                except (httpx.HTTPStatusError, ValueError) as exc:
                    # The newest match is already safe; a failed check must not end the backfill.
                    logger.debug("Skipping mid-backfill Cart check: %s", exc)
                    return False
                if self._newest_target_signature(current, current_pending) == phase1_signature:
                    return False
                logger.info("Pausing backfill: Cart has a newer or updated match")
                return True

            # Phase 2: Backfill earlier matches while still docked (never delaying latest ACK).
            for older in targets[1:]:
                if older.bundle_id in self._evicted_bundle_ids:
                    continue
                older_entries = self._select_bundle_entries(
                    older,
                    pending_transcode=pending_transcode,
                    pending_transcode_files=self._pending_transcode_files,
                )
                p_old, _old_404, stop_backfill = await self._sync_single_bundle(
                    client,
                    older,
                    older_entries,
                    protected_bundle_ids=protected,
                    cart_active_event=self.cart_active_event,
                    is_latest_phase=False,
                    backfill_heartbeat=latest_heartbeat,
                    should_yield=_newest_target_changed,
                )
                pulled += p_old
                if stop_backfill:
                    break

            await self._enforce_max_retained_events(self.cart_active_event)
            return pulled
        except PermissionError as exc:
            logger.warning("Debrief pairing verification failed: %s", exc)
            await self._set_link_state("error", error=str(exc))
            return pulled
        except (httpx.TransportError, OSError):
            await self._handle_disconnect()
            return pulled
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403:
                msg = await _pairing_http_error_msg(exc.response, self.config.pairing_token)
            else:
                msg = f"Cart HTTP {exc.response.status_code}: {exc.request.url.path}"
            logger.warning("Debrief sync HTTP error: %s", msg)
            await self._set_link_state("error", error=msg)
            return pulled
        finally:
            if own_client:
                await client.aclose()

    async def run(self) -> None:
        logger.info(
            "Debrief agent '%s' (%s) watching %s -> %s",
            self.config.label,
            __version__,
            self.cart_url,
            self.store.root,
        )
        await asyncio.to_thread(self.cleanup_startup_parts)
        self._startup_cleaned = True
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as exc:
                logger.warning("Debrief sync loop error: %s", exc)
            if self._nic_just_configured:
                self._nic_just_configured = False
                sleep_seconds = 0.3
            else:
                sleep_seconds = max(0.5, float(self.config.poll_interval_seconds))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_seconds)
            except asyncio.TimeoutError:
                pass


def quote_rel_path(rel_path: str) -> str:
    from urllib.parse import quote

    return quote(rel_path.replace("\\", "/"), safe="/")


def quote_seg(segment: str) -> str:
    from urllib.parse import quote

    return quote(segment, safe="")
