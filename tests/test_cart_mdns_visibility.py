"""The Cart Hub must be discoverable, and must say so when it is not.

A cart whose mDNS registration silently failed is invisible to the Pit for the whole
session, with no way to tell from another machine. These tests pin the two behaviours that
make that observable and recoverable: the advertised addresses come from the real NICs (not
from a hostname lookup that may only yield loopback), and /api/health reports the state.
"""

from __future__ import annotations

import socket

import ifaddr
import pytest
from cart_hub import mdns as mdns_mod
from cart_hub.mdns import CartMdnsAdvertiser, _adapter_ipv4_addresses


class _FakeIp:
    def __init__(self, value: str, version: int = 4) -> None:
        self.ip = value
        self.is_IPv4 = version == 4


class _FakeAdapter:
    def __init__(self, ips: list[_FakeIp]) -> None:
        self.ips = ips


class _FakeAsyncZeroconf:
    instances: list[_FakeAsyncZeroconf] = []

    def __init__(self) -> None:
        self.registered = []
        _FakeAsyncZeroconf.instances.append(self)

    async def async_register_service(self, info):  # noqa: ANN001 - test double
        self.registered.append(info)

    async def async_unregister_service(self, info):  # noqa: ANN001 - test double
        pass

    async def async_close(self) -> None:
        pass


def test_adapter_addresses_use_real_nics_and_skip_unusable(monkeypatch: pytest.MonkeyPatch) -> None:
    adapters = [
        _FakeAdapter(
            [
                _FakeIp("127.0.0.1"),
                _FakeIp("169.254.5.6"),
                _FakeIp("10.1.18.250"),
                _FakeIp("192.168.50.14"),
                _FakeIp("::1", version=6),
            ]
        )
    ]
    monkeypatch.setattr(ifaddr, "get_adapters", lambda: adapters)

    assert sorted(socket.inet_ntoa(b) for b in _adapter_ipv4_addresses()) == [
        "10.1.18.250",
        "192.168.50.14",
    ]
    assert sorted(
        socket.inet_ntoa(b) for b in _adapter_ipv4_addresses(exclude_ips={"10.1.18.250"})
    ) == ["192.168.50.14"]


@pytest.mark.asyncio
async def test_loopback_only_hostname_falls_back_to_nic_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If getaddrinfo(hostname) only yields 127.0.0.1, advertise the NIC address instead."""
    monkeypatch.setattr(mdns_mod, "AsyncZeroconf", _FakeAsyncZeroconf)
    monkeypatch.setattr(
        mdns_mod, "_local_ipv4_addresses", lambda **_: [socket.inet_aton("127.0.0.1")]
    )
    monkeypatch.setattr(
        mdns_mod, "_adapter_ipv4_addresses", lambda **_: [socket.inet_aton("192.168.50.14")]
    )
    _FakeAsyncZeroconf.instances.clear()

    adv = CartMdnsAdvertiser(118, 8080)
    await adv.start()

    status = adv.status()
    assert status["registered"] is True
    assert status["addresses"] == ["192.168.50.14"]
    assert status["error"] == ""
    assert status["service"] == "Team118-CartHub._frc-carthub._tcp.local."
    assert _FakeAsyncZeroconf.instances[0].registered[0].port == 8080


@pytest.mark.asyncio
async def test_no_usable_address_is_reported_rather_than_silently_invisible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mdns_mod, "AsyncZeroconf", _FakeAsyncZeroconf)
    monkeypatch.setattr(
        mdns_mod, "_local_ipv4_addresses", lambda **_: [socket.inet_aton("127.0.0.1")]
    )
    monkeypatch.setattr(mdns_mod, "_adapter_ipv4_addresses", lambda **_: [])

    adv = CartMdnsAdvertiser(118, 8080)
    await adv.start()

    status = adv.status()
    assert status["registered"] is False
    assert "no usable IPv4 address" in str(status["error"])
    assert status["addresses"] == []
