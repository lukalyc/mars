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
from .sync_engine import PitSyncEngine, verify_cart_pairing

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
        self._service_urls: dict[str, list[str]] = {}
        self._url_failures: dict[str, int] = {}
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
            removed_urls = self._service_urls.pop(name, [])
            still_referenced = {u for urls in self._service_urls.values() for u in urls}
            for u in removed_urls:
                if u not in still_referenced:
                    self._discovered_urls.discard(u)
                    self._url_failures.pop(u, None)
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
                self._url_failures.pop(url, None)

        if candidate_urls:
            self._service_urls[name] = list(candidate_urls)

        for url in candidate_urls:
            try:
                await self.sync_engine.sync_from_cart_http(url)
                self._url_failures.pop(url, None)
                return
            except Exception as exc:
                logger.debug("Cart sync after mDNS announcement failed (%s): %s", url, exc)

    def _record_failure(self, url: str) -> None:
        if url not in self._discovered_urls:
            return
        count = self._url_failures.get(url, 0) + 1
        if count >= 3:
            self._discovered_urls.discard(url)
            self._url_failures.pop(url, None)
        else:
            self._url_failures[url] = count

    def _build_candidates(self) -> list[str]:
        candidates: list[str] = []
        seen: set[str] = set()

        def _add(raw_url: str | None) -> None:
            if not raw_url:
                return
            normalized = raw_url.rstrip("/")
            if normalized and normalized not in seen:
                seen.add(normalized)
                candidates.append(normalized)

        _add(self.sync_engine.status.cart_url)
        _add(self.config.cart_hub_url)
        for url in sorted(self._discovered_urls):
            _add(url)

        # Last-resort conventional address. mDNS is multicast, and plenty of venue/lab
        # switches filter it; falling back to the cart's documented 10.TE.AM.250 keeps the
        # pair working on those networks without any manual configuration.
        team = self.config.team_number
        conventional = f"http://10.{team // 100}.{team % 100}.250:{CART_HUB_DEFAULT_PORT}"
        if self.sync_engine.is_cart_url_allowed(conventional):
            _add(conventional)
        return candidates

    async def _probe_url(self, client: httpx.AsyncClient, url: str) -> bool:
        if not self.sync_engine.is_cart_url_allowed(url):
            return False
        try:
            token = self.sync_engine.config.pairing_token.strip()
            if token:
                await verify_cart_pairing(client, url, token)
                return True
            resp = await client.get(f"{url}/api/health")
            return resp.status_code == 200
        except (PermissionError, httpx.HTTPError, OSError):
            return False

    async def poll_once(self) -> int:
        candidates = self._build_candidates()
        if not candidates:
            return 0

        total_pulled = 0
        any_reachable = False

        async def _try_sync_candidate(url: str) -> bool:
            nonlocal total_pulled
            try:
                pulled = await self.sync_engine.sync_from_cart_http(url)
                self._url_failures.pop(url, None)
                total_pulled += pulled
                return True
            except PermissionError as exc:
                logger.warning("Cart poll rejected untrusted host (%s): %s", url, exc)
            except (httpx.ConnectError, httpx.TimeoutException, OSError):
                self._record_failure(url)
            except Exception as exc:
                logger.warning("Cart poll error (%s): %s", url, exc)
            return False

        async with httpx.AsyncClient(timeout=2.0) as probe_client:
            # Fast path: probe and sync primary candidate (known cart_url or configured cart_hub_url)
            primary = candidates[0]
            if await self._probe_url(probe_client, primary):
                if await _try_sync_candidate(primary):
                    any_reachable = True
            else:
                self._record_failure(primary)

            rest = candidates[1:]
            if not any_reachable and rest:
                tasks = {
                    asyncio.create_task(self._probe_url(probe_client, url)): url
                    for url in rest
                }
                pending = set(tasks.keys())
                try:
                    while pending:
                        done, pending = await asyncio.wait(
                            pending, return_when=asyncio.FIRST_COMPLETED
                        )
                        for task in done:
                            url = tasks[task]
                            ok = False
                            try:
                                ok = task.result() is True
                            except Exception:
                                ok = False
                            if not ok:
                                self._record_failure(url)
                                continue
                            if await _try_sync_candidate(url):
                                any_reachable = True
                                break
                        if any_reachable:
                            break
                finally:
                    for p in pending:
                        p.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)

        if not any_reachable and (
            self.sync_engine.status.cart_connected or self.sync_engine.status.cart_url is not None
        ):
            self.sync_engine.status.cart_connected = False
            self.sync_engine.status.cart_url = None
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
