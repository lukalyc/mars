"""Driver Station background pusher syncing `.dslog` & `.dsevents` to Cart Hub over Ethernet.

Watches the standard FRC Driver Station log directory (`C:\\Users\\Public\\Documents\\FRC\\Log Files`)
and pushes recent unsynced `.dslog` / `.dsevents` files to `http://10.1.18.250:8080/api/ds/upload`
whenever the Driver Station laptop is plugged into the Robot Cart switch.

Usage:
    python -m tools.ds_log_pusher --cart-url http://10.1.18.250:8080
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path

import httpx
from frc_match_core import is_ds_log

logger = logging.getLogger(__name__)
DEFAULT_DS_LOG_DIR = Path(r"C:\Users\Public\Documents\FRC\Log Files")


class DsLogPusher:
    """Watches a Driver Station log directory and pushes recent `.dslog`/`.dsevents` to Cart Hub."""

    def __init__(
        self,
        *,
        cart_url: str = "http://10.1.18.250:8080",
        log_dir: Path = DEFAULT_DS_LOG_DIR,
        max_age_hours: float = 24.0,
        poll_interval: float = 3.0,
    ) -> None:
        self.cart_url = cart_url.rstrip("/")
        self.log_dir = log_dir
        self.max_age_hours = max_age_hours
        self.poll_interval = poll_interval
        self._pushed_keys: set[tuple[str, int]] = set()
        self._stop_event = asyncio.Event()

    def discover_candidates(self) -> list[Path]:
        if not self.log_dir.is_dir():
            return []
        cutoff = time.time() - (self.max_age_hours * 3600.0) if self.max_age_hours > 0 else 0.0
        candidates: list[Path] = []
        for path in self.log_dir.iterdir():
            if not path.is_file() or not is_ds_log(path.name):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            if cutoff > 0 and st.st_mtime < cutoff:
                continue
            if (path.name, st.st_size) in self._pushed_keys:
                continue
            candidates.append(path)
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates

    async def sync_once(self, *, http_client: httpx.AsyncClient | None = None) -> int:
        candidates = self.discover_candidates()
        if not candidates:
            return 0
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(3.0, read=60.0))
        pushed = 0
        try:
            for path in candidates:
                size = path.stat().st_size
                with open(path, "rb") as fh:
                    resp = await client.post(
                        f"{self.cart_url}/api/ds/upload",
                        files={"file": (path.name, fh, "application/octet-stream")},
                    )
                resp.raise_for_status()
                self._pushed_keys.add((path.name, size))
                pushed += 1
                logger.info("Uploaded DS log %s (%.1f KB) to %s", path.name, size / 1024, self.cart_url)
            return pushed
        except (httpx.ConnectError, httpx.TimeoutException, OSError):
            return pushed
        finally:
            if own_client:
                await client.aclose()

    async def run(self) -> None:
        logger.info("Watching DS logs in %s -> %s", self.log_dir, self.cart_url)
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as exc:
                logger.warning("DS log push error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Team 118 Driver Station Log Pusher")
    parser.add_argument("--cart-url", default="http://10.1.18.250:8080")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_DS_LOG_DIR)
    parser.add_argument("--max-age-hours", type=float, default=24.0)
    parser.add_argument("--poll-interval", type=float, default=3.0)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    pusher = DsLogPusher(
        cart_url=args.cart_url,
        log_dir=args.log_dir,
        max_age_hours=args.max_age_hours,
        poll_interval=args.poll_interval,
    )
    asyncio.run(pusher.run())


if __name__ == "__main__":
    main()
