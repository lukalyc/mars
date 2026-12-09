"""mDNS browser discovering Cart Hub (`_frc-carthub._tcp.local.`) on Pit Ethernet."""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable

import httpx
from zeroconf import ServiceStateChange, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

from .config import PitConfig
from .sync_engine import PitSyncEngine

logger = logging.getLogger(__name__)
SERVICE_TYPE = "_frc-carthub._tcp.local."
# Default Cart Hub HTTP port (cart_hub.config.http_port default); the Pit has no way to
# learn a custom port from an mDNS-less network, so this is the documented convention.
CART_HUB_DEFAULT_PORT = 8080


class CartDiscoveryWatcher:
    """Listens for Cart Hub mDNS announcements (or static fallback URL) and triggers HTTP sync."""

    def __init__(
        self,
        config: PitConfig,
        sync_engine: PitSyncEngine,
        *,
        on_cart_disconnected: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self.sync_engine = sync_engine
        self._on_cart_disconnected = on_cart_disconnected
        self._stop_event = asyncio.Event()
        self._discovered_urls: set[str] = set()
        self._aiozc: AsyncZeroconf | None = None
        self._browser: AsyncServiceBrowser | None = None

    def _on_service_state_change(
        self,
        zeroconf: Zeroconf,
        service_type: str,
        name: str,
        state_change: ServiceStateChange,
    ) -> None:
        loop = asyncio.get_running_loop()
        loop.create_task(self._handle_change(zeroconf, service_type, name, state_change))

    async def _handle_change(
        self,
        zeroconf: Zeroconf,
        service_type: str,
        name: str,
        state_change: ServiceStateChange,
    ) -> None:
        if state_change is ServiceStateChange.Removed:
            return
        if self._aiozc is None:
            return
        info = await self._aiozc.async_get_service_info(service_type, name, timeout=2000)
        if info is None or not info.addresses or info.port is None:
            return

        candidate_urls: list[str] = []
        for raw_addr in info.addresses:
            try:
                ip = socket.inet_ntoa(raw_addr)
            except OSError:
                continue
            if ip.startswith("127.") or ip.startswith("169.254."):
                continue
            url = f"http://{ip}:{info.port}"
            if not self.sync_engine.is_cart_url_allowed(url):
                logger.info("Ignoring untrusted mDNS Cart Hub announcement at %s", url)
                continue
            if url not in candidate_urls:
                candidate_urls.append(url)
                self._discovered_urls.add(url)

        for url in candidate_urls:
            try:
                await self.sync_engine.sync_from_cart_http(url)
                return
            except Exception as exc:
                logger.debug("Cart sync after mDNS announcement failed (%s): %s", url, exc)

    async def poll_once(self) -> int:
        candidates = list(self._discovered_urls)
        if self.config.cart_hub_url:
            candidates.append(self.config.cart_hub_url.rstrip("/"))
        # Last-resort conventional address. mDNS is multicast, and plenty of venue/lab
        # switches filter it; falling back to the cart's documented 10.TE.AM.250 keeps the
        # pair working on those networks without any manual configuration.
        team = self.config.team_number
        conventional = f"http://10.{team // 100}.{team % 100}.250:{CART_HUB_DEFAULT_PORT}"
        if conventional not in candidates and self.sync_engine.is_cart_url_allowed(conventional):
            candidates.append(conventional)
        total_pulled = 0
        any_reachable = False
        for url in candidates:
            try:
                pulled = await self.sync_engine.sync_from_cart_http(url)
                total_pulled += pulled
                any_reachable = True
            except (httpx.ConnectError, httpx.TimeoutException, OSError):
                continue
            except Exception as exc:
                logger.warning("Cart poll error (%s): %s", url, exc)

        if not any_reachable and self.sync_engine.status.cart_connected:
            self.sync_engine.status.cart_connected = False
            self.sync_engine.status.cart_detail = "Waiting for Cart Ethernet"
            if self._on_cart_disconnected is not None:
                await self._on_cart_disconnected()
            await self.sync_engine._notify()
        return total_pulled

    async def run(self) -> None:
        if self.config.enable_mdns:
            try:
                self._aiozc = AsyncZeroconf()
                self._browser = AsyncServiceBrowser(
                    self._aiozc.zeroconf,
                    SERVICE_TYPE,
                    handlers=[self._on_service_state_change],
                )
            except Exception as exc:
                logger.warning("mDNS browser unavailable: %s", exc)
                self._aiozc = None

        try:
            while not self._stop_event.is_set():
                await self.poll_once()
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=self.config.poll_interval_seconds
                    )
                except asyncio.TimeoutError:
                    pass
        finally:
            if self._browser is not None:
                await self._browser.async_cancel()
            if self._aiozc is not None:
                await self._aiozc.async_close()

    def stop(self) -> None:
        self._stop_event.set()
