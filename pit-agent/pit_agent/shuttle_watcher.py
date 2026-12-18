"""Cross-platform Shuttle SSD (`FRC_SHUTTLE`) volume watcher for Windows 11 & Linux."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from frc_match_core import list_candidate_volume_roots

from .config import PitConfig
from .sync_engine import PitSyncEngine

logger = logging.getLogger(__name__)


class ShuttleDriveWatcher:
    """Watches Windows 11 drive letters & extra paths for `.frc-shuttle.json`."""

    def __init__(self, config: PitConfig, sync_engine: PitSyncEngine) -> None:
        self.config = config
        self.sync_engine = sync_engine
        self._stop_event = asyncio.Event()
        self._last_seen_mount: Path | None = None

    def _find_shuttle_root_sync(self) -> Path | None:
        candidates = list_candidate_volume_roots(
            self.config.extra_shuttle_watch_dirs,
            scan_system_drives=self.config.scan_system_drives,
        )
        for root in candidates:
            if self.sync_engine.validate_shuttle_marker(root) is not None:
                return root
        return None

    async def scan_once(self) -> int:
        shuttle_root = await asyncio.to_thread(self._find_shuttle_root_sync)

        if shuttle_root is None:
            if self._last_seen_mount is not None or self.sync_engine.status.shuttle_syncing:
                self._last_seen_mount = None
                self.sync_engine.status.shuttle_connected = False
                self.sync_engine.status.shuttle_syncing = False
                self.sync_engine.status.shuttle_mount = None
                self.sync_engine.status.shuttle_safe_to_remove = False
                self.sync_engine.status.shuttle_detail = "Insert FRC_SHUTTLE SSD if cart is rushed"
                await self.sync_engine._notify()
            return 0

        self._last_seen_mount = shuttle_root
        return await self.sync_engine.sync_from_shuttle_dir(shuttle_root)

    async def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.scan_once()
            except Exception as exc:
                logger.exception("ShuttleDriveWatcher error: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.config.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
