"""Robot log ingestion adapter & worker (roboRIO SFTP -> Cart NVMe)."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import stat
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import asyncssh
from frc_match_core import (
    BundleFileEntry,
    StagedFileItem,
    compute_file_sha256,
    extract_capture_timestamp,
    group_staged_runs,
    inspect_wpilog,
    is_boot_stub,
    is_hoot_log,
    is_tbd_temp_wpilog,
    is_wpilog_filename,
    parse_wpilog_filename,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import (
    MIN_FREE_LOG_BYTES,
    DiskSpaceError,
    _replace_with_retry,
    _unique_dest_path,
    ensure_disk_space,
    safe_join,
    safe_path_segment,
)

from ..config import CartConfig
from ..state import STAGING_BUNDLE_ID, CartRuntimeState

logger = logging.getLogger(__name__)

# Timestamps prior to 2020-01-01T00:00:00Z indicate a roboRIO with a dead/uninitialized RTC battery.
_DEAD_RTC_EPOCH = 1_577_836_800.0
SFTP_OP_TIMEOUT_SECONDS = 15.0
SFTP_TRANSFER_TIMEOUT_SECONDS = 180.0


@dataclass(slots=True)
class RemoteLogFile:
    """Metadata describing a remote log file discovered on the robot."""

    filename: str
    remote_path: str
    size_bytes: int
    mtime_epoch: float
    is_fms: bool
    is_stub: bool
    event_code: str | None = None
    match_id: str | None = None
    on_cart: bool = False
    log_kind: str = "wpilog"  # "wpilog" | "hoot"


ProgressCb = Callable[[int, int, float], None]


class RobotLogAdapter(ABC):
    """Abstract interface for pulling robot logs (roboRIO SFTP now, Systemcore later)."""

    @asynccontextmanager
    async def open_session(self, config: CartConfig) -> AsyncIterator[None]:
        """Optional shared transport session context across list + batch downloads."""
        yield

    @abstractmethod
    async def is_reachable(self, config: CartConfig) -> bool:
        """Fast probe checking whether the robot log host is reachable."""

    @abstractmethod
    async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
        """List `.wpilog` files available on the robot."""

    @abstractmethod
    async def download_log(
        self,
        config: CartConfig,
        remote_file: RemoteLogFile,
        dest: Path,
        progress_cb: ProgressCb | None = None,
    ) -> tuple[int, str]:
        """Download a log atomically into `dest`, returning `(bytes_written, sha256)`."""


class RoboRioSftpAdapter(RobotLogAdapter):
    """SFTP adapter pulling WPILib DataLogManager `.wpilog` files from a roboRIO."""

    def __init__(self) -> None:
        self._session_conn: asyncssh.SSHClientConnection | None = None
        self._session_sftp: asyncssh.SFTPClient | None = None
        self._in_session = False

    async def is_reachable(self, config: CartConfig) -> bool:
        try:
            conn_coro = asyncio.open_connection(config.roborio_host, config.roborio_port)
            _, writer = await asyncio.wait_for(conn_coro, timeout=1.0)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return True
        except Exception:
            return False

    async def _connect_with_creds(
        self, config: CartConfig, username: str, password: str
    ) -> asyncssh.SSHClientConnection:
        return await asyncssh.connect(
            config.roborio_host,
            port=config.roborio_port,
            username=username,
            password=password,
            known_hosts=None,
            client_keys=[],
            gss_auth=False,
            gss_kex=False,
            preferred_auth=["none", "password", "keyboard-interactive"],
            connect_timeout=3.0,
            login_timeout=5.0,
            keepalive_interval=5.0,
            keepalive_count_max=3,
        )

    async def _connect(self, config: CartConfig) -> asyncssh.SSHClientConnection:
        try:
            return await self._connect_with_creds(
                config, config.roborio_username, config.roborio_password
            )
        except asyncssh.PermissionDenied:
            fb_user = config.roborio_fallback_username.strip()
            if fb_user and fb_user != config.roborio_username:
                logger.info(
                    "SFTP login as %r denied on %s; retrying with fallback user %r",
                    config.roborio_username,
                    config.roborio_host,
                    fb_user,
                )
                return await self._connect_with_creds(
                    config, fb_user, config.roborio_fallback_password
                )
            raise

    async def _close_shared_session(self) -> None:
        sftp = self._session_sftp
        conn = self._session_conn
        self._session_sftp = None
        self._session_conn = None
        if sftp is not None:
            try:
                sftp.exit()
                await asyncio.wait_for(sftp.wait_closed(), timeout=2.0)
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
                await asyncio.wait_for(conn.wait_closed(), timeout=2.0)
            except Exception:
                pass

    @asynccontextmanager
    async def open_session(self, config: CartConfig) -> AsyncIterator[None]:
        self._in_session = True
        try:
            yield
        finally:
            self._in_session = False
            await self._close_shared_session()

    async def _get_sftp(
        self, config: CartConfig
    ) -> tuple[asyncssh.SSHClientConnection, asyncssh.SFTPClient, bool]:
        """Return `(conn, sftp, owns_connection)` reusing an active batch session when possible."""
        if self._in_session:
            if self._session_conn is not None and self._session_sftp is not None:
                return self._session_conn, self._session_sftp, False
            conn = await asyncio.wait_for(self._connect(config), timeout=SFTP_OP_TIMEOUT_SECONDS)
            try:
                sftp = await asyncio.wait_for(
                    conn.start_sftp_client(), timeout=SFTP_OP_TIMEOUT_SECONDS
                )
            except Exception:
                conn.close()
                raise
            self._session_conn = conn
            self._session_sftp = sftp
            return conn, sftp, False

        conn = await asyncio.wait_for(self._connect(config), timeout=SFTP_OP_TIMEOUT_SECONDS)
        try:
            sftp = await asyncio.wait_for(
                conn.start_sftp_client(), timeout=SFTP_OP_TIMEOUT_SECONDS
            )
        except Exception:
            conn.close()
            raise
        return conn, sftp, True

    async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
        discovered: list[RemoteLogFile] = []
        seen_keys: set[tuple[str, int]] = set()
        seen_real_dirs: set[str] = set()

        def _record_entry(directory: str, name: str, size: int, mtime: float) -> None:
            if is_tbd_temp_wpilog(name):
                return
            is_wpilog = is_wpilog_filename(name)
            is_hoot = is_hoot_log(name)
            if not (is_wpilog or is_hoot):
                return
            dedup_key = (name, size)
            if dedup_key in seen_keys:
                return
            seen_keys.add(dedup_key)

            parsed = parse_wpilog_filename(name) if is_wpilog else None
            remote_path = f"{directory.rstrip('/')}/{name}"
            discovered.append(
                RemoteLogFile(
                    filename=name,
                    remote_path=remote_path,
                    size_bytes=size,
                    mtime_epoch=mtime,
                    is_fms=bool(parsed and parsed.is_fms),
                    is_stub=is_boot_stub(size, config.min_log_size_bytes),
                    event_code=parsed.event_code if parsed else None,
                    match_id=parsed.match_id if parsed else None,
                    log_kind="hoot" if is_hoot else "wpilog",
                )
            )

        skip_dir_errors = (
            asyncssh.SFTPNoSuchFile,
            asyncssh.SFTPNoSuchPath,
            asyncssh.SFTPPermissionDenied,
            asyncssh.SFTPNotADirectory,
            asyncssh.SFTPLinkLoop,
        )
        conn, sftp, owns = await self._get_sftp(config)
        try:
            for directory in config.roborio_log_paths:
                try:
                    real_dir = await asyncio.wait_for(
                        sftp.realpath(directory), timeout=SFTP_OP_TIMEOUT_SECONDS
                    )
                except skip_dir_errors:
                    continue
                except asyncssh.SFTPOpUnsupported:
                    real_dir = directory
                if real_dir in seen_real_dirs:
                    continue
                seen_real_dirs.add(real_dir)

                try:
                    entries = await asyncio.wait_for(
                        sftp.readdir(directory), timeout=SFTP_OP_TIMEOUT_SECONDS
                    )
                except skip_dir_errors:
                    continue

                subdirs_to_scan: list[tuple[float, str]] = []
                for entry in entries:
                    name = entry.filename
                    if not isinstance(name, str) or name in (".", ".."):
                        continue
                    attrs = entry.attrs
                    if attrs.permissions is not None and stat.S_ISDIR(attrs.permissions):
                        if not name.startswith("."):
                            subdirs_to_scan.append(
                                (float(attrs.mtime or 0.0), f"{directory.rstrip('/')}/{name}")
                            )
                        continue
                    _record_entry(
                        directory,
                        name,
                        int(attrs.size or 0),
                        float(attrs.mtime or 0.0),
                    )

                # Scan 1-level nested subdirectories for CTRE .hoot logs (e.g. /home/lvuser/logs/<timestamp>/*.hoot)
                # Inspect the 8 newest subdirs by mtime so roboRIO scan latency stays fast (<1s)
                subdirs_to_scan.sort(key=lambda item: (item[0], item[1]), reverse=True)
                for _sub_mtime, subdir in subdirs_to_scan[:8]:
                    try:
                        sub_entries = await asyncio.wait_for(
                            sftp.readdir(subdir), timeout=SFTP_OP_TIMEOUT_SECONDS
                        )
                    except skip_dir_errors:
                        continue
                    for sub_entry in sub_entries:
                        sname = sub_entry.filename
                        if not isinstance(sname, str) or not is_hoot_log(sname):
                            continue
                        sattrs = sub_entry.attrs
                        if sattrs.permissions is not None and stat.S_ISDIR(sattrs.permissions):
                            continue
                        _record_entry(
                            subdir,
                            sname,
                            int(sattrs.size or 0),
                            float(sattrs.mtime or 0.0),
                        )
        except Exception:
            if not owns:
                await self._close_shared_session()
            raise
        finally:
            if owns:
                sftp.exit()
                conn.close()

        discovered.sort(key=lambda item: (item.mtime_epoch, item.filename), reverse=True)
        return discovered

    async def download_log(
        self,
        config: CartConfig,
        remote_file: RemoteLogFile,
        dest: Path,
        progress_cb: ProgressCb | None = None,
    ) -> tuple[int, str]:
        started = time.monotonic()
        dest.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest.parent / f".{dest.name}.{uuid.uuid4().hex[:8]}.part"
        if part_path.exists():
            part_path.unlink(missing_ok=True)

        def _on_sftp_progress(_src: bytes, _dst: bytes, copied: int, total: int) -> None:
            if progress_cb is not None:
                elapsed = max(0.001, time.monotonic() - started)
                speed_mbps = (copied / (1024 * 1024)) / elapsed
                progress_cb(copied, max(total, remote_file.size_bytes), speed_mbps)

        try:
            conn, sftp, owns = await self._get_sftp(config)
            try:
                # Pipelined SFTP get (~6.6 MB/s vs ~3.7-4.8 MB/s serial read on real roboRIO)
                await asyncio.wait_for(
                    sftp.get(
                        remote_file.remote_path,
                        str(part_path),
                        block_size=65536,
                        max_requests=64,
                        progress_handler=_on_sftp_progress,
                    ),
                    timeout=SFTP_TRANSFER_TIMEOUT_SECONDS,
                )
            except BaseException:
                if not owns:
                    await self._close_shared_session()
                raise
            finally:
                if owns:
                    sftp.exit()
                    conn.close()

            bytes_written = part_path.stat().st_size
            # allow_larger: WPILib DataLogManager keeps appending to the active .wpilog while powered on
            if bytes_written < remote_file.size_bytes:
                raise ValueError(
                    f"Size mismatch for {dest.name}: wrote {bytes_written} bytes, "
                    f"expected >= {remote_file.size_bytes}"
                )

            def _verify_and_promote() -> str:
                with open(part_path, "r+b") as fh:
                    os.fsync(fh.fileno())
                digest = compute_file_sha256(part_path)
                _replace_with_retry(part_path, dest)
                return digest

            sha256 = await asyncio.to_thread(_verify_and_promote)
            return bytes_written, sha256
        except BaseException:
            if part_path.exists():
                part_path.unlink(missing_ok=True)
            raise


class RobotLogWorker:
    """Monitors roboRIO connectivity and pulls unsynced `.wpilog` files automatically."""

    def __init__(self, state: CartRuntimeState, adapter: RobotLogAdapter | None = None) -> None:
        self.state = state
        self.adapter = adapter or RoboRioSftpAdapter()
        self._stop_event = asyncio.Event()
        self._sync_lock = asyncio.Lock()
        self._was_connected = False
        self._last_sftp_scan_monotonic = 0.0
        self._idle_rescan_interval = 10.0
        self._consecutive_error_scans = 0
        self._pulled_this_session: set[str] = set()
        self._cached_remote_logs: list[RemoteLogFile] = []

    @property
    def source_id(self) -> str:
        return f"roborio:{self.state.config.roborio_host}"

    async def list_remote_logs(self) -> list[RemoteLogFile]:
        cfg = self.state.config
        t0 = time.monotonic()
        logs = await self.adapter.list_logs(cfg)
        for item in logs:
            if item.filename in self._pulled_this_session:
                item.on_cart = True
            else:
                item.on_cart = await self.state.ledger.is_ingested(
                    self.source_id, item.filename, item.size_bytes
                )
        logger.debug("Listed %d logs on roboRIO in %.2fs", len(logs), time.monotonic() - t0)
        self._cached_remote_logs = logs
        return logs

    async def sync_once(self, force_manual_paths: list[str] | None = None) -> int:
        """Probe roboRIO and pull unsynced matching logs. Returns number of files downloaded."""
        async with self._sync_lock:
            cfg = self.state.config
            rio = self.state.roborio_state

            if not await self.adapter.is_reachable(cfg):
                if self._was_connected:
                    logger.info("roboRIO (%s) disconnected", cfg.roborio_host)
                    self._was_connected = False
                    self._last_sftp_scan_monotonic = 0.0
                    self._consecutive_error_scans = 0
                    self._pulled_this_session.clear()
                    rio.connected = False
                    rio.status = "idle"
                    rio.files_completed = 0
                    rio.current_file = None
                    rio.bytes_done = 0
                    rio.bytes_total = 0
                    rio.progress_pct = 0.0
                    rio.speed_mbps = 0.0
                    rio.eta_seconds = None
                    rio.error = None
                    rio.detail = "Waiting for robot tether"
                    await self.state.notify(force=True)
                return 0

            freshly_connected = not self._was_connected
            self._was_connected = True
            rio.connected = True
            if freshly_connected:
                logger.info("roboRIO (%s) connected; scanning logs...", cfg.roborio_host)
                self.state.trigger_limelight_probe(bump_connect_gen=True)
            if freshly_connected or rio.status == "idle":
                rio.status = "connecting"
                rio.files_completed = 0
                rio.progress_pct = 0.0
                rio.error = None
                rio.detail = "Scanning /U/logs..."
                await self.state.notify(force=True)
            elif (
                force_manual_paths is None
                and (
                    rio.status in ("complete", "attention")
                    or (rio.status == "error" and self._consecutive_error_scans >= 2)
                )
                and (time.monotonic() - self._last_sftp_scan_monotonic) < self._idle_rescan_interval
            ):
                # Robot is still connected & already scanned; avoid opening a fresh SSH/SFTP session every 1.5s
                return 0

            batch_entries: list[BundleFileEntry] = []
            errors: list[str] = []
            downloaded_count = 0
            total_in_batch = 0
            self.state._robot_batch_in_progress = True
            try:
                async with self.adapter.open_session(cfg):
                    try:
                        scan_t0 = time.monotonic()
                        logs = await self.list_remote_logs()
                        self._last_sftp_scan_monotonic = time.monotonic()
                        if freshly_connected:
                            logger.info(
                                "Listed %d logs on roboRIO in %.2fs",
                                len(logs),
                                self._last_sftp_scan_monotonic - scan_t0,
                            )
                    except Exception as exc:
                        logger.warning("Failed to list roboRIO logs: %s", exc)
                        self._last_sftp_scan_monotonic = time.monotonic()
                        self._consecutive_error_scans = max(2, self._consecutive_error_scans + 1)
                        rio.status = "error"
                        rio.error = str(exc)
                        rio.detail = "SFTP list failed"
                        await self.state.notify(force=True)
                        return 0

                    if force_manual_paths is not None:
                        wanted_set = set(force_manual_paths)
                        to_pull = [item for item in logs if item.remote_path in wanted_set]
                    else:
                        unsynced = [item for item in logs if not item.on_cart and not item.is_stub]
                        cutoff_epoch = (
                            time.time() - (cfg.fms_log_max_age_days * 86_400)
                            if cfg.fms_log_max_age_days > 0
                            else 0.0
                        )

                        def _within_age(item: RemoteLogFile) -> bool:
                            return (
                                cutoff_epoch <= 0.0
                                or item.mtime_epoch < _DEAD_RTC_EPOCH
                                or item.mtime_epoch >= cutoff_epoch
                            )

                        fms_unsynced = (
                            [item for item in unsynced if item.log_kind == "wpilog" and item.is_fms and _within_age(item)]
                            if cfg.auto_pull_fms_logs
                            else []
                        )
                        non_fms_recent = (
                            [item for item in unsynced if item.log_kind == "wpilog" and not item.is_fms and _within_age(item)]
                            if cfg.auto_pull_non_fms_logs
                            else []
                        )
                        hoot_recent = (
                            [item for item in unsynced if item.log_kind == "hoot" and _within_age(item)]
                            if cfg.auto_pull_hoot_logs
                            else []
                        )

                        if fms_unsynced or non_fms_recent or hoot_recent:
                            to_pull = fms_unsynced + hoot_recent + non_fms_recent
                        else:
                            to_pull = []

                        active_lbl = self.state.active_match_label

                        def _pull_priority(item: RemoteLogFile) -> tuple[int, float]:
                            if item.log_kind == "wpilog" and item.is_fms:
                                tier = 0 if (active_lbl and item.match_id == active_lbl) else 1
                            elif item.log_kind == "hoot":
                                tier = 2
                            else:
                                tier = 3
                            return (tier, -item.mtime_epoch)

                        to_pull.sort(key=_pull_priority)

                        non_fms_avail = [item for item in unsynced if item.log_kind == "wpilog" and not item.is_fms]
                        rio.extra["available_non_fms"] = [
                            {
                                "filename": item.filename,
                                "remote_path": item.remote_path,
                                "size_bytes": item.size_bytes,
                            }
                            for item in non_fms_avail[:3]
                        ]

                    if not to_pull:
                        if rio.files_completed > 0:
                            rio.status = "complete"
                            rio.progress_pct = 100.0
                            rio.detail = f"Synced ({rio.files_completed} file{'s' if rio.files_completed != 1 else ''})"
                        elif rio.extra.get("available_non_fms"):
                            rio.status = "attention"
                            rio.detail = "Connected · Non-FMS test log ready"
                        else:
                            rio.status = "complete"
                            rio.progress_pct = 100.0
                            rio.detail = "Connected · Up to date"
                        await self.state.notify(force=True)
                        return 0

                    total_in_batch = len(to_pull)
                    for idx, remote_file in enumerate(to_pull):
                        try:
                            ensure_disk_space(
                                cfg.archive_dir,
                                needed_bytes=remote_file.size_bytes,
                                min_free_bytes=MIN_FREE_LOG_BYTES,
                                label="Cart NVMe",
                            )
                        except DiskSpaceError as exc:
                            logger.warning("Stopping roboRIO download due to low disk: %s", exc)
                            self.state.invalidate_disk_usage_cache()
                            self._last_sftp_scan_monotonic = time.monotonic()
                            self._consecutive_error_scans = max(2, self._consecutive_error_scans + 1)
                            rio.status = "error"
                            rio.error = str(exc)
                            rio.detail = "Low disk space on Cart NVMe"
                            await self.state.notify(force=True)
                            return downloaded_count
                        try:
                            entry = await self._download_one(
                                remote_file,
                                batch_index=idx + 1,
                                batch_total=total_in_batch,
                            )
                        except asyncio.CancelledError:
                            raise
                        except OSError as exc:
                            if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                logger.warning(
                                    "Stopping roboRIO download due to ENOSPC on %s: %s",
                                    remote_file.filename,
                                    exc,
                                )
                                self.state.invalidate_disk_usage_cache()
                                self._last_sftp_scan_monotonic = time.monotonic()
                                self._consecutive_error_scans = max(2, self._consecutive_error_scans + 1)
                                rio.status = "error"
                                rio.error = str(exc)
                                rio.detail = "Low disk space on Cart NVMe"
                                await self.state.notify(force=True)
                                return downloaded_count
                            logger.warning(
                                "Failed downloading roboRIO log %s: %s", remote_file.filename, exc
                            )
                            errors.append(f"{remote_file.filename}: {exc}")
                            continue
                        except Exception as exc:
                            logger.warning(
                                "Failed downloading roboRIO log %s: %s", remote_file.filename, exc
                            )
                            errors.append(f"{remote_file.filename}: {exc}")
                            continue
                        batch_entries.append(entry)
                        self._pulled_this_session.add(remote_file.filename)
                        downloaded_count += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Failed connecting to roboRIO SFTP: %s", exc)
                self._last_sftp_scan_monotonic = time.monotonic()
                self._consecutive_error_scans = max(2, self._consecutive_error_scans + 1)
                rio.status = "error"
                rio.error = str(exc)
                rio.detail = "SFTP connect failed"
                await self.state.notify(force=True)
                return downloaded_count
            finally:
                try:
                    if batch_entries:
                        await self._route_downloaded_batch(batch_entries)
                        self.state.shuttle_sync_event.set()
                finally:
                    self.state._robot_batch_in_progress = False

            if errors:
                self._consecutive_error_scans += 1
                rio.status = "error"
                rio.error = errors[-1]
                rio.detail = (
                    f"Partial sync ({downloaded_count}/{total_in_batch}) · {len(errors)} failed"
                    if downloaded_count > 0
                    else f"Transfer error · {errors[-1]}"
                )
                await self.state.notify(force=True)
                return downloaded_count

            self._consecutive_error_scans = 0
            rio.status = "complete"
            rio.progress_pct = 100.0
            rio.eta_seconds = 0.0
            rio.detail = (
                f"Done · {downloaded_count} files"
                if downloaded_count > 1
                else f"Done · {rio.current_file or to_pull[-1].filename}"
            )
            await self.state.notify(force=True)
            return downloaded_count

    async def _route_downloaded_batch(self, batch_entries: list[BundleFileEntry]) -> None:
        """Route freshly downloaded robot logs from `_STAGING_INBOX` deterministically."""
        if not batch_entries:
            return

        active_lbl = self.state.active_match_label
        items = [
            StagedFileItem(
                relative_path=e.relative_path,
                original_filename=e.original_filename,
                category=e.category,
                source_device=e.source_device,
                size_bytes=e.size_bytes,
                captured_at=e.captured_at,
                ingested_at=e.ingested_at,
                fms_match_label=e.fms_match_label,
                fms_event_code=e.fms_event_code,
                wpilog_was_enabled=e.wpilog_was_enabled,
                wpilog_enabled_seconds=e.wpilog_enabled_seconds,
                wpilog_had_auto=e.wpilog_had_auto,
                wpilog_had_teleop=e.wpilog_had_teleop,
                sort_reason=e.sort_reason,
                fms_replay_number=e.fms_replay_number,
                wpilog_segment=e.wpilog_segment,
                has_disabled_fms=e.has_disabled_fms,
                suggested_match_label=e.suggested_match_label,
            )
            for e in batch_entries
        ]
        groups = group_staged_runs(items, active_match_label=active_lbl)

        # 1. Disabled-only non-FMS runs (without attached .hoot logs) -> auto-park in hidden _UNSORTED vault
        remaining_groups = []
        for g in groups:
            has_hoot = any(f.category == "hoot_log" for f in g.files)
            if g.was_enabled is False and g.group_kind != "fms_match" and not has_hoot:
                rels = [f.relative_path for f in g.files]
                async with self.state.session_lock:
                    _, tm = self.state.ensure_unsorted_bundle()
                    _, tm, moved = self.state.store.move_files_batch(
                        STAGING_BUNDLE_ID,
                        rels,
                        target_event_code=tm.event_code,
                        target_season_year=tm.season_year,
                        target_match_type=None,
                        target_match_number=None,
                        target_display_name=tm.display_name,
                        target_bundle_kind="unsorted",
                        target_event_dir=tm.event_dir,
                        target_match_dir=tm.match_dir,
                        sort_confidence="auto",
                        sort_reason="Disabled only (0s enabled) — parked in Unsorted",
                    )
                    for s_rel, d_rel in moved:
                        await self.state.ledger.move_file_records(
                            STAGING_BUNDLE_ID, s_rel, tm.bundle_id, d_rel
                        )
            else:
                remaining_groups.append(g)

        # 2. Enabled non-FMS runs (with .wpilog) -> auto-save to Local-Only Test Run
        fms_groups = []
        orphan_hoot_groups = []
        for g in remaining_groups:
            has_wpilog = any(f.category == "robot_log" for f in g.files)
            if g.group_kind == "non_fms_run" and has_wpilog:
                primary_log = next((f for f in g.files if f.category == "robot_log"), g.files[0])
                robot_ts = primary_log.captured_at or g.timestamp_utc
                ds_match_label: str | None = None
                if robot_ts is not None and robot_ts.year >= 2020:
                    ds_match_label = self.state.find_matching_ds_fms_window(
                        robot_ts, pre_seconds=120.0, post_seconds=300.0
                    )
                rels = [f.relative_path for f in g.files]
                if ds_match_label is not None:
                    rescue_reason = f"Robot log missing FMS stamp — matched DS {ds_match_label} window"
                    async with self.state.session_lock:
                        found = self.state.store.get_bundle(STAGING_BUNDLE_ID)
                        if found is not None:
                            bdir, st_manifest = found
                            st_manifest.files = [
                                f.model_copy(
                                    update={
                                        "sort_confidence": "needs_review",
                                        "sort_reason": rescue_reason,
                                        "suggested_match_label": ds_match_label,
                                    }
                                )
                                if f.relative_path in rels
                                else f
                                for f in st_manifest.files
                            ]
                            st_manifest.updated_at = utc_now()
                            self.state.store.save_manifest(bdir, st_manifest)
                    continue
                async with self.state.session_lock:
                    _, tm = self.state.ensure_test_run_bundle(captured_at=g.timestamp_utc)
                    _, tm, moved = self.state.store.move_files_batch(
                        STAGING_BUNDLE_ID,
                        rels,
                        target_event_code=tm.event_code,
                        target_season_year=tm.season_year,
                        target_match_type=None,
                        target_match_number=None,
                        target_display_name=tm.display_name,
                        target_bundle_kind="test",
                        target_event_dir=tm.event_dir,
                        target_match_dir=tm.match_dir,
                        sort_confidence="auto",
                        sort_reason="Non-FMS test run (local only)",
                    )
                    for s_rel, d_rel in moved:
                        await self.state.ledger.move_file_records(
                            STAGING_BUNDLE_ID, s_rel, tm.bundle_id, d_rel
                        )
                primary_log = next((f for f in g.files if f.category == "robot_log"), g.files[0])
                dst_rel = next((d for s, d in moved if s == primary_log.relative_path), primary_log.relative_path)
                await self.state.record_arrival(
                    manifest=tm,
                    relative_path=dst_rel,
                    filename=primary_log.original_filename,
                    category=primary_log.category,
                    sort_confidence="auto",
                    sort_reason="Non-FMS test run (local only)",
                    suggested_match_label=active_lbl,
                    captured_at=primary_log.captured_at,
                )
            elif g.group_kind == "fms_match":
                fms_groups.append(g)
            else:
                orphan_hoot_groups.append(g)

        # 3. Single FMS run matching Active Match -> route directly to Active Match
        if len(fms_groups) == 1 and active_lbl is not None and fms_groups[0].suggested_match_label == active_lbl:
            g = fms_groups[0]
            rels = [f.relative_path for f in g.files]
            fms_reason = (
                f"Active match ({active_lbl}) — warning: 0s enabled"
                if g.was_enabled is False
                else f"Active match ({active_lbl})"
            )
            async with self.state.session_lock:
                _, tm = self.state.ensure_active_match_bundle()
                _, tm, moved = self.state.store.move_files_batch(
                    STAGING_BUNDLE_ID,
                    rels,
                    target_event_code=tm.event_code,
                    target_season_year=tm.season_year,
                    target_match_type=tm.match_type,
                    target_match_number=tm.match_number,
                    target_display_name=tm.display_name,
                    target_bundle_kind="match",
                    target_event_dir=tm.event_dir,
                    target_match_dir=tm.match_dir,
                    sort_confidence="verified",
                    sort_reason=fms_reason,
                )
                for s_rel, d_rel in moved:
                    await self.state.ledger.move_file_records(
                        STAGING_BUNDLE_ID, s_rel, tm.bundle_id, d_rel
                    )
            primary_log = next((f for f in g.files if f.category == "robot_log"), g.files[0])
            dst_rel = next((d for s, d in moved if s == primary_log.relative_path), primary_log.relative_path)
            await self.state.record_arrival(
                manifest=tm,
                relative_path=dst_rel,
                filename=primary_log.original_filename,
                category=primary_log.category,
                sort_confidence="verified",
                sort_reason=fms_reason,
                captured_at=primary_log.captured_at,
            )
            fms_groups = []

        # 4. Orphan .hoot-only run with no staged FMS runs and Active Match set -> Active Match
        if (
            len(orphan_hoot_groups) == 1
            and not fms_groups
            and active_lbl is not None
        ):
            g = orphan_hoot_groups[0]
            rels = [f.relative_path for f in g.files]
            async with self.state.session_lock:
                _, tm = self.state.ensure_active_match_bundle()
                _, tm, moved = self.state.store.move_files_batch(
                    STAGING_BUNDLE_ID,
                    rels,
                    target_event_code=tm.event_code,
                    target_season_year=tm.season_year,
                    target_match_type=tm.match_type,
                    target_match_number=tm.match_number,
                    target_display_name=tm.display_name,
                    target_bundle_kind="match",
                    target_event_dir=tm.event_dir,
                    target_match_dir=tm.match_dir,
                    sort_confidence="verified",
                    sort_reason=f"Active match ({active_lbl})",
                )
                for s_rel, d_rel in moved:
                    await self.state.ledger.move_file_records(
                        STAGING_BUNDLE_ID, s_rel, tm.bundle_id, d_rel
                    )
            orphan_hoot_groups = []

        # 5. Any remaining FMS or orphan runs stay in _STAGING_INBOX with clear reason
        if fms_groups or orphan_hoot_groups:
            async with self.state.session_lock:
                found = self.state.store.get_bundle(STAGING_BUNDLE_ID)
                if found is not None:
                    bdir, st_manifest = found
                    multi = len(fms_groups) > 1
                    reason_by_rel: dict[str, str] = {}
                    for g in fms_groups:
                        if active_lbl is None:
                            rsn = "No Active Match set"
                        elif g.suggested_match_label and g.suggested_match_label != active_lbl:
                            rsn = f"Robot log says {g.suggested_match_label}, Active Match is {active_lbl}"
                        elif multi:
                            rsn = "Multiple runs detected"
                        else:
                            rsn = "Review and assign to match"
                        if g.was_enabled is False:
                            rsn = f"{rsn} — warning: 0s enabled"
                        for f in g.files:
                            reason_by_rel[f.relative_path] = rsn
                    for g in orphan_hoot_groups:
                        for f in g.files:
                            reason_by_rel[f.relative_path] = (
                                "No Active Match set" if active_lbl is None else "Multiple runs detected"
                            )
                    st_manifest.files = [
                        f.model_copy(update={"sort_reason": reason_by_rel[f.relative_path]})
                        if f.relative_path in reason_by_rel
                        else f
                        for f in st_manifest.files
                    ]
                    self.state.store.save_manifest(bdir, st_manifest)

    async def _download_one(
        self,
        remote_file: RemoteLogFile,
        *,
        batch_index: int = 1,
        batch_total: int = 1,
    ) -> BundleFileEntry:
        cfg = self.state.config
        rio = self.state.roborio_state
        parsed = parse_wpilog_filename(remote_file.filename) if remote_file.log_kind == "wpilog" else None
        category = "hoot_log" if remote_file.log_kind == "hoot" else "robot_log"
        captured_at, _capture_source = extract_capture_timestamp(
            remote_file.filename,
            fallback_mtime_epoch=remote_file.mtime_epoch,
        )
        if captured_at is not None and captured_at.year < 2020:
            captured_at = None
        async with self.state.session_lock:
            bdir, manifest = self.state.ensure_staging_bundle()

        rel_path = f"robot/{safe_path_segment(remote_file.filename)}"
        dest = _unique_dest_path(safe_join(bdir, rel_path))
        rel_path = dest.relative_to(bdir).as_posix()

        rio.status = "transferring"
        rio.current_file = remote_file.filename
        rio.bytes_total = remote_file.size_bytes
        rio.bytes_done = 0
        rio.progress_pct = 0.0
        rio.error = None
        prefix = f"({batch_index}/{batch_total}) " if batch_total > 1 else ""
        rio.detail = f"Pulling {prefix}{remote_file.filename}"
        size_label = (
            f"{remote_file.size_bytes / (1024 * 1024):.1f} MB"
            if remote_file.size_bytes >= 1024 * 1024
            else f"{remote_file.size_bytes / 1024:.1f} KB"
        )
        logger.info(
            "Pulling roboRIO log %s%s (%s) -> %s",
            prefix,
            remote_file.filename,
            size_label,
            manifest.bundle_id,
        )
        await self.state.notify(force=True)

        loop = asyncio.get_running_loop()

        def _schedule_notify() -> None:
            if loop.is_closed():
                return
            loop.create_task(self.state.notify(force=False))

        def on_progress(done: int, total: int, speed_mbps: float) -> None:
            rio.bytes_done = done
            rio.bytes_total = max(total, done)
            rio.speed_mbps = round(speed_mbps, 2)
            rio.progress_pct = round((done / max(total, done)) * 100.0, 1) if max(total, done) > 0 else 100.0
            if speed_mbps > 0.05 and total > done:
                rio.eta_seconds = round(((total - done) / (1024 * 1024)) / speed_mbps, 1)
            else:
                rio.eta_seconds = 0.0
            if not loop.is_closed():
                loop.call_soon_threadsafe(_schedule_notify)

        bytes_written, sha256 = await self.adapter.download_log(cfg, remote_file, dest, on_progress)
        written_label = (
            f"{bytes_written / (1024 * 1024):.1f} MB"
            if bytes_written >= 1024 * 1024
            else f"{bytes_written / 1024:.1f} KB"
        )
        logger.info(
            "Completed roboRIO log %s (%s @ %.1f MB/s, sha256=%s)",
            remote_file.filename,
            written_label,
            rio.speed_mbps,
            sha256[:12],
        )

        insp = await asyncio.to_thread(inspect_wpilog, dest) if category == "robot_log" else None

        entry = BundleFileEntry(
            relative_path=rel_path,
            category=category,
            source_device=f"roborio-{cfg.roborio_host}",
            original_filename=remote_file.filename,
            size_bytes=bytes_written,
            sha256=sha256,
            ingested_at=utc_now(),
            captured_at=captured_at,
            sort_confidence="needs_review",
            sort_reason="Staging for routing",
            fms_match_label=parsed.match_id if (parsed and parsed.is_fms) else None,
            fms_event_code=parsed.event_code if (parsed and parsed.is_fms) else None,
            wpilog_was_enabled=insp.was_enabled if insp else None,
            wpilog_enabled_seconds=insp.enabled_duration_seconds if insp else None,
            wpilog_had_auto=insp.had_autonomous if insp else None,
            wpilog_had_teleop=insp.had_teleop if insp else None,
            wpilog_segment=(parsed.segment_number if parsed and parsed.segment_number >= 2 else None),
            has_disabled_fms=(insp.has_disabled_fms if insp else None),
            wpilog_duration_seconds=(insp.duration_seconds if insp else None),
        )
        self.state.store.record_file(bdir, entry)
        await self.state.ledger.mark_ingested(
            source_id=self.source_id,
            original_name=remote_file.filename,
            size_bytes=bytes_written,
            mtime_epoch=remote_file.mtime_epoch,
            sha256=sha256,
            bundle_id=manifest.bundle_id,
            relative_path=rel_path,
        )
        rio.files_completed += 1
        rio.bytes_done = bytes_written
        rio.progress_pct = 100.0
        return entry

    async def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as exc:
                logger.exception("RobotLogWorker iteration failed: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.state.config.probe_interval_seconds
                )
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
