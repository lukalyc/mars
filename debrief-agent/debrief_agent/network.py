"""Wired USB-C Ethernet auto-configuration for multi-dock Cart connections.

ThinkPad X12 debrief laptops may plug into any of the Cart's 3 USB-C GbE dongles,
each with a distinct USB hardware MAC address (creating a separate Windows interface
with APIPA 169.254.x.x). Running as LocalSystem allows assigning this unit's static
10.TE.AM.245-247 address onto whichever wired dongle comes online, while leaving
Wi-Fi and internet-carrying adapters strictly untouched.
"""

from __future__ import annotations

import ipaddress
import logging
import platform
import subprocess

logger = logging.getLogger(__name__)


def _subnet_prefix(ip_text: str) -> str:
    addr = ipaddress.IPv4Address(ip_text.strip())
    octets = str(addr).split(".")
    return ".".join(octets[:3]) + "."


def ensure_usb_ethernet_static_ip(debrief_ip: str, prefix_length: int = 24) -> bool:
    """Assign static 10.TE.AM.x to an unconfigured Up wired USB Ethernet dongle on Windows."""
    if platform.system() != "Windows":
        return False

    try:
        target_ip = str(ipaddress.IPv4Address(debrief_ip.strip()))
    except ValueError:
        logger.warning("Skipping USB NIC auto-config: invalid IP %r", debrief_ip)
        return False

    team_prefix = _subnet_prefix(target_ip)
    prefix_len = max(8, min(30, int(prefix_length)))

    ps_script = f"""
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
    # Never alter an adapter that already has another team static IP or a default gateway (shop/home LAN).
    if (@($ips | Where-Object {{ $_.StartsWith($teamPrefix) }}).Count -gt 0) {{
        continue
    }}
    $hasGateway = @(Get-NetRoute -InterfaceAlias $alias -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue).Count -gt 0
    if ($hasGateway) {{
        continue
    }}
    $usable = @($ips | Where-Object {{ $_ -notlike "127.*" -and $_ -notlike "169.254.*" }})
    if ($usable.Count -gt 0) {{
        continue
    }}

    Get-NetIPAddress -InterfaceAlias $alias -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {{ $_.PrefixOrigin -ne "WellKnown" }} |
        Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
    Set-NetIPInterface -InterfaceAlias $alias -AddressFamily IPv4 -Dhcp Disabled -ErrorAction SilentlyContinue
    New-NetIPAddress -InterfaceAlias $alias -IPAddress $targetIp -PrefixLength $prefixLen -PolicyStore ActiveStore -ErrorAction Stop | Out-Null
    Write-Output ("CONFIGURED:" + $alias)
    $changed = $true
    break
}}
if (-not $changed) {{ Write-Output "NOCHANGE" }}
"""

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
        if "CONFIGURED:" in out:
            logger.info("Auto-configured Cart USB Ethernet adapter with %s/%d (%s)", target_ip, prefix_len, out)
            return True
    except Exception as exc:
        logger.debug("USB Ethernet auto-config skipped/failed: %s", exc)
    return False
