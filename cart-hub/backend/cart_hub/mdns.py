"""mDNS advertisement for Pit PC auto-discovery of the Cart Hub."""

from __future__ import annotations

import asyncio
import logging
import socket

from zeroconf import ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

logger = logging.getLogger(__name__)

SERVICE_TYPE = "_frc-carthub._tcp.local."


def _local_ipv4_addresses(
    exclude_ips: set[str] | None = None,
    exclude_prefixes: tuple[str, ...] = ("127.", "169.254."),
) -> list[bytes]:
    addrs: list[bytes] = []
    seen: set[str] = set()
    blocked = exclude_ips or set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip_str = info[4][0]
            if ip_str in seen or ip_str in blocked:
                continue
            if any(ip_str.startswith(prefix) for prefix in exclude_prefixes):
                continue
            seen.add(ip_str)
            addrs.append(socket.inet_aton(ip_str))
    except OSError:
        pass
    if not addrs:
        addrs.append(socket.inet_aton("127.0.0.1"))
    return addrs


def _adapter_ipv4_addresses(exclude_ips: set[str] | None = None) -> list[bytes]:
    """Real NIC addresses, for when hostname resolution does not return them.

    ``socket.getaddrinfo(socket.gethostname())`` can hand back only 127.0.0.1 (or a stale
    address) depending on DNS/NetBIOS state, which would advertise a Cart Hub nobody can
    reach. Enumerating the adapters directly is the reliable source.
    """
    addrs: list[bytes] = []
    seen: set[str] = set()
    blocked = set(exclude_ips or ())
    try:
        import ifaddr  # shipped with zeroconf

        for adapter in ifaddr.get_adapters():
            for ip in adapter.ips:
                if not ip.is_IPv4:
                    continue
                ip_str = str(ip.ip)
                if ip_str in seen or ip_str in blocked:
                    continue
                if ip_str.startswith("127.") or ip_str.startswith("169.254."):
                    continue
                seen.add(ip_str)
                addrs.append(socket.inet_aton(ip_str))
    except Exception:  # pragma: no cover - adapter enumeration is best effort
        pass
    return addrs


class CartMdnsAdvertiser:
    """Publishes `_frc-carthub._tcp.local.` over the Pit NIC when enabled."""

    def __init__(
        self,
        team_number: int,
        port: int,
        exclude_ips: set[str] | None = None,
    ) -> None:
        self.team_number = team_number
        self.port = port
        self.exclude_ips = set(exclude_ips or ())
        self._robot_prefix = f"10.{team_number // 100}.{team_number % 100}."
        self._aiozc: AsyncZeroconf | None = None
        self._info: ServiceInfo | None = None
        self._lock = asyncio.Lock()
        # Surfaced through /api/health so "the Pit cannot see the cart" is diagnosable
        # without logging into the cart.
        self.registered = False
        self.last_error = ""
        self.advertised: list[str] = []

    @property
    def service_name(self) -> str:
        return f"Team{self.team_number}-CartHub.{SERVICE_TYPE}"

    def status(self) -> dict[str, object]:
        return {
            "registered": self.registered,
            "service": self.service_name,
            "addresses": self.advertised,
            "error": self.last_error,
        }

    async def start(self) -> None:
        async with self._lock:
            if self.registered:
                return
            try:
                self._aiozc = AsyncZeroconf()
                # Prefer direct NIC enumeration (ifaddr) so stale DNS/NetBIOS hostname
                # cache never hides newly added 10.TE.AM.0/24 addresses.
                addresses = _adapter_ipv4_addresses(exclude_ips=self.exclude_ips)
                if not addresses:
                    addresses = [
                        a
                        for a in _local_ipv4_addresses(
                            exclude_ips=self.exclude_ips,
                            exclude_prefixes=("127.", "169.254."),
                        )
                        if not socket.inet_ntoa(a).startswith("127.")
                    ]
                if not addresses:
                    raise RuntimeError("no usable IPv4 address to advertise")
                self._info = ServiceInfo(
                    SERVICE_TYPE,
                    self.service_name,
                    addresses=addresses,
                    port=self.port,
                    properties={
                        b"team": str(self.team_number).encode(),
                        b"version": b"1",
                    },
                    server=f"cart-hub-{self.team_number}.local.",
                )
                await self._aiozc.async_register_service(self._info)
                self.advertised = [socket.inet_ntoa(a) for a in addresses]
                self.registered = True
                self.last_error = ""
                logger.info(
                    "mDNS advertising %s on %s port %s",
                    self.service_name,
                    ", ".join(self.advertised),
                    self.port,
                )
            except Exception as exc:
                self.last_error = str(exc)
                self.registered = False
                logger.warning("mDNS registration skipped: %s", exc)
                if self._aiozc is not None:
                    try:
                        await self._aiozc.async_close()
                    except Exception:
                        pass
                self._aiozc = None

    async def stop(self) -> None:
        async with self._lock:
            self.registered = False
            if self._aiozc is not None and self._info is not None:
                try:
                    await self._aiozc.async_unregister_service(self._info)
                    await self._aiozc.async_close()
                except Exception:
                    pass
                self._aiozc = None
