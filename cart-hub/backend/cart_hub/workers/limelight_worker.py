"""Limelight Rewind HTTP pull worker with flush-stability waiting."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from frc_match_core import (
    BundleFileEntry,
    MatchManifest,
    SortDecision,
    StreamingAtomicWriter,
    extract_capture_timestamp,
)
from frc_match_core.config import LimelightConfig
from frc_match_core.models import FileCategory, utc_now
from frc_match_core.storage import UnsafePathError, _unique_dest_path, safe_join, safe_path_segment

from ..state import STAGING_BUNDLE_ID, CartRuntimeState

logger = logging.getLogger(__name__)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


class LimelightWorker:
    """Polls all configured Limelights concurrently and pulls new Rewind clips."""

    def __init__(
        self,
        state: CartRuntimeState,
        *,
        on_video_ingested: Callable[[str, BundleFileEntry], Awaitable[Any]] | None = None,
    ) -> None:
        self.state = state
        self._on_video_ingested = on_video_ingested
        self._stop_event = asyncio.Event()
        self._sync_lock = asyncio.Lock()
        self._last_seen_sizes: dict[tuple[str, str], tuple[int, float]] = {}

    async def _fetch_recordings(
        self, client: httpx.AsyncClient, base_url: str
    ) -> list[dict[str, Any]]:
        try:
            resp = await client.get(f"{base_url}/recording-list")
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, list):
                    return payload
        except (httpx.ConnectError, httpx.TimeoutException, OSError):
            raise
        except Exception:
            pass

        resp = await client.get(f"{base_url}/videolist")
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):
            return []
        return [
            {
                "video": item.get("name"),
                "manifest": None,
                "bootlog": None,
                "size": _safe_int(item.get("size"), 0),
            }
            for item in payload
            if item.get("name")
        ]

    async def _wait_until_flushed(
        self,
        client: httpx.AsyncClient,
        ll_cfg: LimelightConfig,
        video_name: str,
        initial_size: int,
    ) -> tuple[dict[str, Any], int, bool]:
        """Wait until a Limelight recording stops growing in byte size before downloading."""
        cfg = self.state.config
        ll_state = self.state.limelight_states[ll_cfg.name]
        base_url = f"http://{ll_cfg.host}:{ll_cfg.port}"

        latest_entry: dict[str, Any] = {"video": video_name, "size": initial_size}
        if cfg.limelight_flush_max_wait <= 0:
            return latest_entry, initial_size, True

        deadline = time.monotonic() + cfg.limelight_flush_max_wait
        prev_size = initial_size

        # Mark flushing BEFORE the initial sleep so safe-to-power-off cannot remain True while waiting
        ll_state.status = "flushing"
        ll_state.current_file = video_name
        ll_state.detail = f"Flushing rewind buffer ({initial_size // (1024 * 1024)} MB)..."
        await self.state.notify(force=True)

        # Check at least once across flush_poll_interval so actively flushing clips stabilize
        while time.monotonic() < deadline:
            await asyncio.sleep(cfg.limelight_flush_poll_interval)
            recs = await self._fetch_recordings(client, base_url)
            matching = next((r for r in recs if r.get("video") == video_name), None)
            if matching is None:
                return latest_entry, prev_size, False
            latest_entry = matching
            new_size = _safe_int(matching.get("size"), prev_size)
            if new_size > prev_size:
                ll_state.status = "flushing"
                ll_state.current_file = video_name
                ll_state.detail = f"Flushing rewind buffer ({new_size // (1024 * 1024)} MB)..."
                await self.state.notify(force=True)
                prev_size = new_size
                continue
            return latest_entry, new_size, True

        return latest_entry, prev_size, False

    async def _download_limelight_file(
        self,
        client: httpx.AsyncClient,
        ll_cfg: LimelightConfig,
        filename: str,
        category: FileCategory,
        expected_size: int | None = None,
        target_bundle: tuple[Path, MatchManifest, SortDecision] | None = None,
        stage_reason: str | None = None,
        dest_filename_override: str | None = None,
    ) -> tuple[Path, MatchManifest, SortDecision]:
        ll_state = self.state.limelight_states[ll_cfg.name]
        base_url = f"http://{ll_cfg.host}:{ll_cfg.port}"
        source_id = f"limelight:{ll_cfg.name}"

        captured_at, _ = extract_capture_timestamp(filename)
        if captured_at is not None and captured_at.year < 2020:
            captured_at = None

        if target_bundle is not None:
            bdir, manifest, decision = target_bundle
        else:
            async with self.state.session_lock:
                active_lbl = self.state.active_match_label
                if stage_reason is not None or active_lbl is None:
                    bdir, manifest = self.state.ensure_staging_bundle()
                    decision = SortDecision(
                        target_kind="staged",
                        event_code=manifest.event_code,
                        season_year=manifest.season_year,
                        display_name=manifest.display_name,
                        event_dir=manifest.event_dir,
                        match_dir=manifest.match_dir,
                        bundle_id=manifest.bundle_id,
                        confidence="needs_review",
                        reason=stage_reason or "No Active Match set",
                    )
                else:
                    bdir, manifest = self.state.ensure_active_match_bundle()
                    now_utc = utc_now()
                    old_cam = any(
                        f.category == "limelight_video"
                        and f.source_device == source_id
                        and (
                            now_utc
                            - (
                                f.ingested_at
                                if f.ingested_at.tzinfo
                                else f.ingested_at.replace(tzinfo=timezone.utc)
                            )
                        )
                        > timedelta(minutes=5)
                        for f in manifest.files
                    )
                    if old_cam:
                        bdir, manifest = self.state.ensure_staging_bundle()
                        decision = SortDecision(
                            target_kind="staged",
                            event_code=manifest.event_code,
                            season_year=manifest.season_year,
                            display_name=manifest.display_name,
                            event_dir=manifest.event_dir,
                            match_dir=manifest.match_dir,
                            bundle_id=manifest.bundle_id,
                            confidence="needs_review",
                            reason=f"{active_lbl} already has {ll_cfg.name} video — verify match",
                        )
                    else:
                        decision = SortDecision(
                            target_kind="match",
                            event_code=manifest.event_code,
                            season_year=manifest.season_year,
                            match_type=manifest.match_type,
                            match_number=manifest.match_number,
                            display_name=manifest.display_name,
                            event_dir=manifest.event_dir,
                            match_dir=manifest.match_dir,
                            bundle_id=manifest.bundle_id,
                            confidence="verified",
                            reason=f"Active match ({active_lbl})",
                        )
        # Recording names come from the network device: never let them leave the bundle folder
        safe_remote_name = safe_path_segment(filename)
        safe_local_name = safe_path_segment(dest_filename_override or filename)
        rel_path = f"limelight/{safe_path_segment(ll_cfg.name)}/{safe_local_name}"
        dest = _unique_dest_path(safe_join(bdir, rel_path))
        rel_path = dest.relative_to(bdir).as_posix()

        ll_state.status = "transferring"
        ll_state.current_file = filename
        ll_state.bytes_done = 0
        ll_state.bytes_total = expected_size or 0
        ll_state.progress_pct = 0.0
        ll_state.detail = f"Pulling {filename}"
        await self.state.notify(force=True)

        started = time.monotonic()
        async with client.stream("GET", f"{base_url}/recording/{safe_remote_name}") as resp:
            resp.raise_for_status()
            total_hdr = _safe_int(resp.headers.get("content-length"), expected_size or 0)
            ll_state.bytes_total = total_hdr
            writer = StreamingAtomicWriter(
                dest, expected_size=total_hdr if total_hdr > 0 else None
            )
            try:
                await asyncio.to_thread(writer.open)
                async for chunk in resp.aiter_bytes(chunk_size=256 * 1024):
                    await asyncio.to_thread(writer.write, chunk)
                    elapsed = max(0.001, time.monotonic() - started)
                    speed = (writer.bytes_written / (1024 * 1024)) / elapsed
                    ll_state.bytes_done = writer.bytes_written
                    ll_state.speed_mbps = round(speed, 2)
                    if total_hdr > 0:
                        ll_state.progress_pct = round((writer.bytes_written / total_hdr) * 100.0, 1)
                        ll_state.eta_seconds = (
                            round(((total_hdr - writer.bytes_written) / (1024 * 1024)) / speed, 1)
                            if speed > 0.05
                            else 0.0
                        )
                    await self.state.notify(force=False)
                await asyncio.to_thread(writer.commit)
            except BaseException:
                await asyncio.to_thread(writer.abort)
                raise

        entry = BundleFileEntry(
            relative_path=rel_path,
            category=category,
            source_device=source_id,
            original_filename=filename,
            size_bytes=writer.bytes_written,
            sha256=writer.sha256,
            ingested_at=utc_now(),
            captured_at=captured_at,
            sort_confidence=decision.confidence,
            sort_reason=decision.reason,
            suggested_match_label=decision.suggested_match_label,
            suggested_event_code=decision.suggested_event_code,
        )
        updated_manifest = self.state.store.record_file(bdir, entry)
        captured_epoch = captured_at.timestamp() if captured_at is not None else time.time()
        await self.state.ledger.mark_ingested(
            source_id=source_id,
            original_name=filename,
            size_bytes=writer.bytes_written,
            mtime_epoch=captured_epoch,
            sha256=writer.sha256,
            bundle_id=updated_manifest.bundle_id,
            relative_path=rel_path,
        )
        # Some LimelightOS builds report combined video+manifest size or slightly different
        # JSON metadata than HTTP Content-Length. Record the reported size as an alias so the
        # next poll does not re-download the same clip endlessly.
        if (
            expected_size is not None
            and expected_size > 0
            and expected_size != writer.bytes_written
        ):
            await self.state.ledger.mark_ingested(
                source_id=source_id,
                original_name=filename,
                size_bytes=expected_size,
                mtime_epoch=captured_epoch,
                sha256=writer.sha256,
                bundle_id=updated_manifest.bundle_id,
                relative_path=rel_path,
            )
        if category == "limelight_video":
            if decision.target_kind != "staged":
                await self.state.record_arrival(
                    manifest=updated_manifest,
                    relative_path=rel_path,
                    filename=filename,
                    category=category,
                    sort_confidence=decision.confidence,
                    sort_reason=decision.reason,
                    suggested_match_label=decision.suggested_match_label,
                    captured_at=captured_at,
                )
                if self._on_video_ingested is not None:
                    await self._on_video_ingested(updated_manifest.bundle_id, entry)
        return bdir, updated_manifest, decision

    async def sync_limelight(self, ll_cfg: LimelightConfig) -> int:
        if not self.state.config.auto_pull_limelights:
            return 0
        if ll_cfg.name not in self.state.limelight_states:
            self.state.rebuild_limelight_states()
        ll_state = self.state.limelight_states[ll_cfg.name]
        base_url = f"http://{ll_cfg.host}:{ll_cfg.port}"
        source_id = f"limelight:{ll_cfg.name}"
        probe_gen = self.state.robot_connect_gen

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(2.0, read=60.0)) as client:
                recordings = await self._fetch_recordings(client, base_url)
                if not ll_state.connected:
                    ll_state.connected = True
                    ll_state.status = "connecting"
                    ll_state.files_completed = 0
                    ll_state.progress_pct = 0.0
                    ll_state.error = None
                    ll_state.detail = "Scanning recordings..."
                    await self.state.notify(force=False)
                else:
                    ll_state.error = None

                if not recordings:
                    prev_gen = self.state.limelight_probed_gen.get(ll_cfg.name, -1)
                    changed = (
                        ll_state.status != "complete"
                        or ll_state.detail != "Connected · No recordings"
                        or prev_gen < probe_gen
                    )
                    ll_state.status = "complete"
                    ll_state.current_file = None
                    ll_state.progress_pct = 100.0
                    ll_state.detail = "Connected · No recordings"
                    self.state.mark_limelight_probed(ll_cfg.name, probe_gen)
                    await self.state.notify(force=changed)
                    return 0

                unsynced_recs: list[tuple[dict[str, Any], str, int]] = []
                for rec in recordings:
                    video_name = rec.get("video")
                    if not isinstance(video_name, str) or not video_name:
                        continue
                    reported_size = _safe_int(rec.get("size"), 0)
                    already = (
                        await self.state.ledger.is_ingested_by_name(source_id, video_name)
                        if reported_size <= 0
                        else await self.state.ledger.is_ingested(source_id, video_name, reported_size)
                    )
                    if already:
                        continue
                    unsynced_recs.append((rec, video_name, reported_size))

                staged_found = self.state.store.get_bundle(STAGING_BUNDLE_ID)
                has_staged = bool(staged_found and staged_found[1].files)
                active_lbl = self.state.active_match_label
                stage_reason: str | None = None
                if active_lbl is None:
                    stage_reason = "No Active Match set"
                elif has_staged:
                    stage_reason = "Pending match triage"
                elif len(unsynced_recs) >= 2:
                    stage_reason = "Multiple Limelight clips detected"

                pulled = 0
                clip_errors: list[str] = []
                still_flushing = False
                for _rec, video_name, reported_size in unsynced_recs:
                    try:
                        stable_rec, stable_size, flushed = await self._wait_until_flushed(
                            client, ll_cfg, video_name, reported_size
                        )
                        if not flushed:
                            still_flushing = True
                            logger.warning(
                                "Limelight %s clip %s still flushing after max wait; deferring download",
                                ll_cfg.name,
                                video_name,
                            )
                            continue
                        already_stable = (
                            await self.state.ledger.is_ingested_by_name(source_id, video_name)
                            if stable_size <= 0
                            else await self.state.ledger.is_ingested(source_id, video_name, stable_size)
                        )
                        if already_stable:
                            continue

                        parent_bundle = await self._download_limelight_file(
                            client,
                            ll_cfg,
                            video_name,
                            "limelight_video",
                            expected_size=stable_size,
                            stage_reason=stage_reason,
                        )
                        pulled += 1
                    except (httpx.ConnectError, httpx.TimeoutException, OSError, asyncio.CancelledError):
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Limelight %s failed clip %s: %s", ll_cfg.name, video_name, exc
                        )
                        clip_errors.append(f"{video_name}: {exc}")
                        continue

                    _, updated_manifest, _ = parent_bundle
                    video_rel = next(
                        (
                            f.relative_path
                            for f in reversed(updated_manifest.files)
                            if f.category == "limelight_video" and f.original_filename == video_name
                        ),
                        None,
                    )
                    video_stem = Path(video_rel).stem if video_rel else Path(video_name).stem
                    orig_stem = Path(video_name).stem

                    manifest_name = stable_rec.get("manifest")
                    if isinstance(manifest_name, str) and manifest_name:
                        try:
                            dest_override = (
                                f"{video_stem}_manifest.jsonl"
                                if video_stem != orig_stem and manifest_name.endswith("_manifest.jsonl")
                                else None
                            )
                            await self._download_limelight_file(
                                client,
                                ll_cfg,
                                manifest_name,
                                "limelight_manifest",
                                target_bundle=parent_bundle,
                                dest_filename_override=dest_override,
                            )
                        except (httpx.ConnectError, httpx.TimeoutException, OSError, asyncio.CancelledError):
                            raise
                        except Exception as exc:
                            logger.debug("Optional manifest fetch skipped (%s): %s", manifest_name, exc)

                    bootlog_name = stable_rec.get("bootlog")
                    if isinstance(bootlog_name, str) and bootlog_name:
                        try:
                            dest_override = (
                                f"{video_stem}_bootlog.txt.gz"
                                if video_stem != orig_stem and bootlog_name.endswith("_bootlog.txt.gz")
                                else None
                            )
                            await self._download_limelight_file(
                                client,
                                ll_cfg,
                                bootlog_name,
                                "limelight_bootlog",
                                target_bundle=parent_bundle,
                                dest_filename_override=dest_override,
                            )
                        except (httpx.ConnectError, httpx.TimeoutException, OSError, asyncio.CancelledError):
                            raise
                        except Exception as exc:
                            logger.debug("Optional bootlog fetch skipped (%s): %s", bootlog_name, exc)

                if pulled > 0:
                    ll_state.files_completed += pulled
                    self.state.shuttle_sync_event.set()
                if clip_errors:
                    ll_state.status = "error"
                    ll_state.current_file = None
                    ll_state.error = clip_errors[-1]
                    ll_state.detail = f"Transfer error ({len(clip_errors)} failed)"
                    self.state.mark_limelight_probed(ll_cfg.name, probe_gen)
                    await self.state.notify(force=True)
                    return pulled

                if still_flushing:
                    ll_state.status = "flushing"
                    ll_state.detail = "Waiting for Limelight rewind flush..."
                    self.state.mark_limelight_probed(ll_cfg.name, probe_gen)
                    await self.state.notify(force=True)
                    return pulled

                new_detail = (
                    f"Done · {ll_state.files_completed} clip{'s' if ll_state.files_completed != 1 else ''}"
                    if ll_state.files_completed > 0
                    else "Connected · Up to date"
                )
                prev_gen = self.state.limelight_probed_gen.get(ll_cfg.name, -1)
                changed = (
                    pulled > 0
                    or ll_state.status != "complete"
                    or ll_state.detail != new_detail
                    or ll_state.error is not None
                    or prev_gen < probe_gen
                )
                ll_state.status = "complete"
                ll_state.current_file = None
                ll_state.progress_pct = 100.0
                ll_state.eta_seconds = 0.0
                ll_state.error = None
                ll_state.detail = new_detail
                self.state.mark_limelight_probed(ll_cfg.name, probe_gen)
                if changed:
                    await self.state.notify(force=True)
                return pulled

        except (httpx.ConnectError, httpx.TimeoutException, OSError):
            prev_gen = self.state.limelight_probed_gen.get(ll_cfg.name, -1)
            self.state.mark_limelight_probed(ll_cfg.name, probe_gen)
            if (
                ll_state.connected
                or ll_state.status != "idle"
                or ll_state.detail != "Waiting for robot tether"
                or prev_gen < probe_gen
            ):
                ll_state.connected = False
                ll_state.status = "idle"
                ll_state.files_completed = 0
                ll_state.current_file = None
                ll_state.bytes_done = 0
                ll_state.bytes_total = 0
                ll_state.progress_pct = 0.0
                ll_state.speed_mbps = 0.0
                ll_state.eta_seconds = None
                ll_state.error = None
                ll_state.detail = "Waiting for robot tether"
                await self.state.notify(force=True)
            return 0
        except (Exception, UnsafePathError) as exc:
            logger.warning("Limelight %s error: %s", ll_cfg.name, exc)
            ll_state.status = "error"
            ll_state.current_file = None
            ll_state.error = str(exc)
            ll_state.detail = "Transfer error"
            await self.state.notify(force=True)
            return 0

    async def sync_once(self) -> int:
        async with self._sync_lock:
            self.state.rebuild_limelight_states()
            results = await asyncio.gather(
                *(self.sync_limelight(ll) for ll in self.state.config.limelights)
            )
            return sum(results)

    async def run(self) -> None:
        while not self._stop_event.is_set():
            self.state.limelight_probe_event.clear()
            try:
                await self.sync_once()
            except Exception as exc:
                logger.exception("LimelightWorker error: %s", exc)
            if self._stop_event.is_set():
                break
            if self.state.limelight_probe_event.is_set():
                continue
            stop_wait = asyncio.create_task(self._stop_event.wait())
            probe_wait = asyncio.create_task(self.state.limelight_probe_event.wait())
            try:
                _, pending = await asyncio.wait(
                    {stop_wait, probe_wait},
                    timeout=self.state.config.probe_interval_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            except asyncio.CancelledError:
                stop_wait.cancel()
                probe_wait.cancel()
                raise

    def stop(self) -> None:
        self._stop_event.set()
