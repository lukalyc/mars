"""Wired USB-C Ethernet auto-configuration for multi-dock Cart connections.

ThinkPad X12 debrief laptops may plug into any of the Cart's 3 USB-C GbE dongles,
each with a distinct USB hardware MAC address (creating a separate Windows interface
with APIPA 169.254.x.x). Running as LocalSystem allows assigning this unit's static
10.TE.AM.245-247 address in ActiveStore (never persistently disabling DHCP) onto
whichever unconfigured wired dongle comes online, while leaving Wi-Fi, Bluetooth,
virtual adapters, and any adapter carrying a default gateway or usable IPv4 lease
strictly untouched.

To avoid draining ThinkPad battery or stuttering video playback while undocked, a
lightweight IPv4 snapshot (via Windows iphlpapi GetIpAddrTable, falling back to
getaddrinfo) gates PowerShell execution so powershell.exe is only spawned when the
host's IPv4 address set actually changes (or on retry intervals).
"""

from __future__ import annotations

import ctypes
import ipaddress
import logging
import platform
import socket
import subprocess
import time

logger = logging.getLogger(__name__)

_last_ip_snapshot: frozenset[str] | None = None
_last_ps_attempt_mono: float = -1e9
_PS_RETRY_INTERVAL_SECONDS = 20.0


def _reset_nic_cache() -> None:
    """Reset the IPv4 change-detection cache (used by unit tests)."""
    global _last_ip_snapshot, _last_ps_attempt_mono
    _last_ip_snapshot = None
    _last_ps_attempt_mono = -1e9


def _subnet_prefix(ip_text: str) -> str:
    addr = ipaddress.IPv4Address(ip_text.strip())
    octets = str(addr).split(".")
    return ".".join(octets[:3]) + "."


def _windows_ipv4_snapshot() -> frozenset[str] | None:
    """Enumerate all Windows IPv4 interface addresses (including APIPA 169.254.x.x)."""
    if platform.system() != "Windows":
        return None
    try:
        iphlpapi = ctypes.windll.iphlpapi  # type: ignore[attr-defined]

        class _MIB_IPADDRROW(ctypes.Structure):
            _fields_ = [
                ("dwAddr", ctypes.c_uint32),
                ("dwIndex", ctypes.c_uint32),
                ("dwMask", ctypes.c_uint32),
                ("dwBCastAddr", ctypes.c_uint32),
                ("dwReasmSize", ctypes.c_uint32),
                ("unused1", ctypes.c_uint16),
                ("wType", ctypes.c_uint16),
            ]

        size = ctypes.c_uint32(0)
        rc = iphlpapi.GetIpAddrTable(None, ctypes.byref(size), False)
        if rc not in (0, 122) or size.value < 4:
            return None
        buf = (ctypes.c_byte * size.value)()
        rc = iphlpapi.GetIpAddrTable(ctypes.byref(buf), ctypes.byref(size), False)
        if rc != 0:
            return None
        num_entries = ctypes.c_uint32.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(_MIB_IPADDRROW)
        addrs: set[str] = set()
        for i in range(num_entries):
            offset = 4 + (i * row_size)
            if offset + row_size > size.value:
                break
            row = _MIB_IPADDRROW.from_buffer(buf, offset)
            ip = socket.inet_ntoa(row.dwAddr.to_bytes(4, "little"))
            if ip and ip != "0.0.0.0" and not ip.startswith("127."):
                addrs.add(ip)
        return frozenset(addrs)
    except Exception:
        return None


def _current_ipv4_snapshot() -> frozenset[str]:
    win_addrs = _windows_ipv4_snapshot()
    if win_addrs is not None:
        return win_addrs
    addrs: set[str] = set()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        for info in infos:
            ip = str(info[4][0]).strip()
            if ip and ip != "0.0.0.0" and not ip.startswith("127."):
                addrs.add(ip)
    except OSError:
        pass
    return frozenset(addrs)


def _build_nic_config_ps_script(target_ip: str, prefix_len: int, team_prefix: str) -> str:
    return f"""
$ErrorActionPreference = "Stop"
$targetIp = "{target_ip}"
$prefixLen = {prefix_len}
$teamPrefix = "{team_prefix}"
$changed = $false

$adapters = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object {{
    $_.Status -eq "Up" -and
    $_.Name -notmatch "Wi-Fi|Wireless|Bluetooth|vEthernet|Hyper-V|WSL|Loopback|TAP|WireGuard" -and
    $_.InterfaceDescription -notmatch "Wi-Fi|Wireless|Bluetooth|802\\.11|Virtual|Loopback"
}})

foreach ($nic in $adapters) {{
    $alias = $nic.Name
    $ips = @(Get-NetIPAddress -InterfaceAlias $alias -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object {{ $_.IPAddress }})
    if ($ips -contains $targetIp) {{
        continue
    }}
    if (@($ips | Where-Object {{ $_.StartsWith($teamPrefix) }}).Count -gt 0) {{
        continue
    }}
    # Never alter an adapter carrying a default gateway or usable IPv4 lease (shop/home/school LAN).
    $hasGateway = @(Get-NetRoute -InterfaceAlias $alias -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue).Count -gt 0
    if ($hasGateway) {{
        continue
    }}
    $usable = @($ips | Where-Object {{ $_ -notlike "127.*" -and $_ -notlike "169.254.*" }})
    if ($usable.Count -gt 0) {{
        continue
    }}

    # Use ActiveStore only so DHCP is NEVER permanently disabled if this USB dongle is
    # later plugged into a shop or home LAN.
    Get-NetIPAddress -InterfaceAlias $alias -AddressFamily IPv4 -PolicyStore ActiveStore -ErrorAction SilentlyContinue |
        Where-Object {{ $_.PrefixOrigin -ne "WellKnown" }} |
        Remove-NetIPAddress -Confirm:$false -PolicyStore ActiveStore -ErrorAction SilentlyContinue
    Set-NetIPInterface -InterfaceAlias $alias -AddressFamily IPv4 -Dhcp Disabled -PolicyStore ActiveStore -ErrorAction Stop
    New-NetIPAddress -InterfaceAlias $alias -IPAddress $targetIp -PrefixLength $prefixLen -PolicyStore ActiveStore -ErrorAction Stop | Out-Null
    Write-Output ("CONFIGURED:" + $alias)
    $changed = $true
    break
}}
if (-not $changed) {{ Write-Output "NOCHANGE" }}
"""


def ensure_usb_ethernet_static_ip(debrief_ip: str, prefix_length: int = 24) -> bool:
    """Assign static 10.TE.AM.x in ActiveStore to an unconfigured Up wired USB Ethernet dongle."""
    global _last_ip_snapshot, _last_ps_attempt_mono

    if platform.system() != "Windows":
        return False

    try:
        target_ip = str(ipaddress.IPv4Address(debrief_ip.strip()))
    except ValueError:
        logger.warning("Skipping USB NIC auto-config: invalid IP %r", debrief_ip)
        return False

    now = time.monotonic()
    snapshot = _current_ipv4_snapshot()
    if target_ip in snapshot:
        _last_ip_snapshot = snapshot
        return False
    if (
        _last_ip_snapshot is not None
        and snapshot == _last_ip_snapshot
        and (now - _last_ps_attempt_mono) < _PS_RETRY_INTERVAL_SECONDS
    ):
        return False

    _last_ip_snapshot = snapshot
    _last_ps_attempt_mono = now

    team_prefix = _subnet_prefix(target_ip)
    prefix_len = max(8, min(30, int(prefix_length)))
    ps_script = _build_nic_config_ps_script(target_ip, prefix_len, team_prefix)

    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                ps_script,
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode != 0:
            logger.warning(
                "USB Ethernet auto-config exited with code %d: %s",
                proc.returncode,
                err or out or "unknown error",
            )
            return False
        if "CONFIGURED:" in out:
            logger.info("Auto-configured Cart USB Ethernet adapter with %s/%d (%s)", target_ip, prefix_len, out)
            _last_ip_snapshot = _current_ipv4_snapshot()
            return True
    except Exception as exc:
        logger.warning("USB Ethernet auto-config failed: %s", exc)
    return False
