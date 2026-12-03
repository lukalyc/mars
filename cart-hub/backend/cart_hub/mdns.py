"""mDNS advertisement for Pit PC auto-discovery of the Cart Hub."""

from __future__ import annotations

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

    async def start(self) -> None:
        try:
            self._aiozc = AsyncZeroconf()
            # Single-NIC flat 10.TE.AM.0/24 architecture: advertise on all non-loopback/non-link-local IPv4s
            addresses = _local_ipv4_addresses(
                exclude_ips=self.exclude_ips,
                exclude_prefixes=("127.", "169.254."),
            )
            self._info = ServiceInfo(
                SERVICE_TYPE,
                f"Team{self.team_number}-CartHub.{SERVICE_TYPE}",
                addresses=addresses,
                port=self.port,
                properties={
                    b"team": str(self.team_number).encode(),
                    b"version": b"1",
                },
                server=f"cart-hub-{self.team_number}.local.",
            )
            await self._aiozc.async_register_service(self._info)
        except Exception as exc:
            logger.warning("mDNS registration skipped: %s", exc)
            self._aiozc = None

    async def stop(self) -> None:
        if self._aiozc is not None and self._info is not None:
            try:
                await self._aiozc.async_unregister_service(self._info)
                await self._aiozc.async_close()
            except Exception:
                pass
            self._aiozc = None
