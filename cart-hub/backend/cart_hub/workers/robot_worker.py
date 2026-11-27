"""Robot log ingestion adapter & worker (roboRIO SFTP -> Cart NVMe)."""

from __future__ import annotations

import asyncio
import logging
import stat
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import asyncssh
from frc_match_core import (
    BundleFileEntry,
    StreamingAtomicWriter,
    is_boot_stub,
    parse_wpilog_filename,
)
from frc_match_core.models import utc_now

from ..config import CartConfig
from ..state import CartRuntimeState

logger = logging.getLogger(__name__)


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


ProgressCb = Callable[[int, int, float], None]


class RobotLogAdapter(ABC):
    """Abstract interface for pulling robot logs (roboRIO SFTP now, Systemcore later)."""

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

    async def _connect(self, config: CartConfig) -> asyncssh.SSHClientConnection:
        return await asyncssh.connect(
            config.roborio_host,
            port=config.roborio_port,
            username=config.roborio_username,
            password=config.roborio_password,
            known_hosts=None,
            connect_timeout=3.0,
        )

    async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
        discovered: list[RemoteLogFile] = []
        seen_keys: set[tuple[str, int]] = set()

        async with await self._connect(config) as conn:
            async with conn.start_sftp_client() as sftp:
                for directory in config.roborio_log_paths:
                    try:
                        entries = await sftp.readdir(directory)
                    except (asyncssh.SFTPError, OSError):
                        continue

                    for entry in entries:
                        name = entry.filename
                        if not isinstance(name, str) or not name.endswith(".wpilog"):
                            continue
                        attrs = entry.attrs
                        if attrs.permissions is not None and stat.S_ISDIR(attrs.permissions):
                            continue
                        size = int(attrs.size or 0)
                        mtime = float(attrs.mtime or 0.0)
                        dedup_key = (name, size)
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)

                        parsed = parse_wpilog_filename(name)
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
                            )
                        )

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
        async with await self._connect(config) as conn:
            async with conn.start_sftp_client() as sftp:
                async with StreamingAtomicWriter(dest, expected_size=remote_file.size_bytes) as writer:
                    async with sftp.open(remote_file.remote_path, "rb") as remote_handle:
                        while True:
                            chunk = await remote_handle.read(256 * 1024)
                            if not chunk:
                                break
                            writer.write(chunk)
                            if progress_cb is not None:
                                elapsed = max(0.001, time.monotonic() - started)
                                speed_mbps = (writer.bytes_written / (1024 * 1024)) / elapsed
                                progress_cb(writer.bytes_written, remote_file.size_bytes, speed_mbps)
                return writer.bytes_written, writer.sha256


class RobotLogWorker:
    """Monitors roboRIO connectivity and pulls unsynced `.wpilog` files automatically."""

    def __init__(self, state: CartRuntimeState, adapter: RobotLogAdapter | None = None) -> None:
        self.state = state
        self.adapter = adapter or RoboRioSftpAdapter()
        self._stop_event = asyncio.Event()
        self._sync_lock = asyncio.Lock()
        self._was_connected = False
        self._cached_remote_logs: list[RemoteLogFile] = []

    @property
    def source_id(self) -> str:
        return f"roborio:{self.state.config.roborio_host}"

    async def list_remote_logs(self) -> list[RemoteLogFile]:
        cfg = self.state.config
        logs = await self.adapter.list_logs(cfg)
        for item in logs:
            item.on_cart = await self.state.ledger.is_ingested(
                self.source_id, item.filename, item.size_bytes
            )
        self._cached_remote_logs = logs
        return logs

    async def sync_once(self, force_manual_paths: list[str] | None = None) -> int:
        """Probe roboRIO and pull unsynced matching logs. Returns number of files downloaded."""
        async with self._sync_lock:
            cfg = self.state.config
            rio = self.state.roborio_state

            if not await self.adapter.is_reachable(cfg):
                if self._was_connected:
                    self._was_connected = False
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
            if freshly_connected or rio.status == "idle":
                rio.status = "connecting"
                rio.files_completed = 0
                rio.progress_pct = 0.0
                rio.error = None
                rio.detail = "Scanning /U/logs..."
                await self.state.notify(force=True)

            try:
                logs = await self.list_remote_logs()
            except Exception as exc:
                logger.warning("Failed to list roboRIO logs: %s", exc)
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
                fms_unsynced = [item for item in unsynced if item.is_fms] if cfg.auto_pull_fms_logs else []
                if cfg.fms_log_max_age_days > 0:
                    cutoff_epoch = time.time() - (cfg.fms_log_max_age_days * 86_400)
                    fms_unsynced = [
                        item
                        for item in fms_unsynced
                        if item.mtime_epoch <= 0 or item.mtime_epoch >= cutoff_epoch
                    ]
                if fms_unsynced:
                    # Pull newest-first so the just-finished match finishes immediately and sets ActiveMatchSession
                    to_pull = fms_unsynced
                elif cfg.auto_pull_non_fms_logs and unsynced:
                    to_pull = [unsynced[0]]
                else:
                    to_pull = []

                non_fms_avail = [item for item in unsynced if not item.is_fms]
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

            downloaded_count = 0
            for idx, remote_file in enumerate(to_pull):
                await self._download_one(remote_file, activate_session=(idx == 0))
                downloaded_count += 1

            rio.status = "complete"
            rio.progress_pct = 100.0
            rio.eta_seconds = 0.0
            rio.detail = f"Done · {rio.current_file or to_pull[-1].filename}"
            self.state.shuttle_sync_event.set()
            await self.state.notify(force=True)
            return downloaded_count

    async def _download_one(self, remote_file: RemoteLogFile, *, activate_session: bool = True) -> None:
        cfg = self.state.config
        rio = self.state.roborio_state
        parsed = parse_wpilog_filename(remote_file.filename)

        if parsed and parsed.is_fms:
            bdir, manifest = await self.state.resolve_bundle_for_fms_log(
                parsed, activate_session=activate_session
            )
        elif parsed:
            bdir, manifest = self.state.store.ensure_bundle(
                event_code="UNMATCHED",
                season_year=parsed.season_year,
                match_type=None,
                match_number=None,
                display_name=f"TEST_{parsed.time_str[:4]}",
                event_dir="UNMATCHED",
                match_dir=parsed.match_dir,
                bundle_id=f"UNMATCHED_{parsed.match_dir}",
            )
        else:
            bdir, manifest = await self.state.get_or_create_active_bundle()

        rel_path = f"robot/{remote_file.filename}"
        dest = bdir / rel_path

        rio.status = "transferring"
        rio.current_file = remote_file.filename
        rio.bytes_total = remote_file.size_bytes
        rio.bytes_done = 0
        rio.progress_pct = 0.0
        rio.error = None
        rio.detail = f"Pulling {remote_file.filename}"
        await self.state.notify(force=True)

        loop = asyncio.get_running_loop()

        def on_progress(done: int, total: int, speed_mbps: float) -> None:
            rio.bytes_done = done
            rio.bytes_total = total
            rio.speed_mbps = round(speed_mbps, 2)
            rio.progress_pct = round((done / total) * 100.0, 1) if total > 0 else 100.0
            if speed_mbps > 0.05 and total > done:
                rio.eta_seconds = round(((total - done) / (1024 * 1024)) / speed_mbps, 1)
            else:
                rio.eta_seconds = 0.0
            loop.create_task(self.state.notify(force=False))

        bytes_written, sha256 = await self.adapter.download_log(cfg, remote_file, dest, on_progress)

        entry = BundleFileEntry(
            relative_path=rel_path,
            category="robot_log",
            source_device=f"roborio-{cfg.roborio_host}",
            original_filename=remote_file.filename,
            size_bytes=bytes_written,
            sha256=sha256,
            ingested_at=utc_now(),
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
