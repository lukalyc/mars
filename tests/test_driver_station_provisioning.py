"""Tests for Driver Station companion provisioning, WinSW XML, safe ACLs, and emergency stop/start shortcuts."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_ascii_no_bom(rel: str) -> str:
    raw = (REPO_ROOT / rel).read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {rel}"
    bad = [(i, b) for i, b in enumerate(raw) if b > 127]
    assert not bad, f"Non-ASCII byte in {rel} at offset {bad[0][0]}: 0x{bad[0][1]:02x}"
    return raw.decode("ascii")


def test_driver_station_winsw_xml() -> None:
    xml_rel = "deploy/winsw/Team118-DsCompanion.xml"
    text = _read_ascii_no_bom(xml_rel)
    root = ET.fromstring(text)
    assert root.findtext("id") == "Team118-DsCompanion"
    args = root.findtext("arguments") or ""
    assert "-m tools.ds_log_pusher --config" in args
    assert '--config "C:\\ProgramData\\Team118\\ds-config.yaml"' in args
    env_names = {el.attrib.get("name", "") for el in root.findall("env")}
    assert "PYTHONPATH" in env_names
    assert (root.findtext("priority") or "") == "BelowNormal"
    assert "5 sec" in (root.findtext("stoptimeout") or "")


def test_driver_station_wired_across_lifecycle_scripts_and_ci() -> None:
    role_and_service_files = (
        "install.ps1",
        "deploy/deploy.ps1",
        "deploy/verify-node.ps1",
        ".github/workflows/release.yml",
        "tools/test-installer-ota-smoke.ps1",
    )
    for rel in role_and_service_files:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "DriverStation" in text, f"Missing DriverStation in {rel}"
        assert "Team118-DsCompanion" in text, f"Missing Team118-DsCompanion in {rel}"

    uninstall = (REPO_ROOT / "deploy/uninstall.ps1").read_text(encoding="utf-8")
    assert "Team118-DsCompanion" in uninstall

    for rel in ("deploy/update.ps1", "deploy/collect-diag.ps1"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "DriverStation" in text, f"Missing DriverStation in {rel}"

    build_release = (REPO_ROOT / "deploy/build-release.ps1").read_text(encoding="utf-8")
    assert "ds_log_pusher.py" in build_release
    assert "__init__.py" in build_release

    release_yml = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    # Outer step runs under pwsh, so passing -Create*Shortcuts:$false to powershell -File
    # stringifies $false to "False" and breaks [bool] binding.
    joined_yml = re.sub(r"`\r?\n\s*", " ", release_yml)
    for line in joined_yml.splitlines():
        if "powershell" in line and "-File" in line:
            assert "-CreateDesktopShortcuts:$false" not in line, line
            assert "-CreateStartMenuShortcuts:$false" not in line, line
    assert "-CreateDesktopShortcuts:`$false" in release_yml
    assert "-CreateStartMenuShortcuts:`$false" in release_yml


def test_driver_station_provisioner_never_touches_nics_or_ds_settings() -> None:
    prov = _read_ascii_no_bom("deploy/provision-driver-station-win11.ps1")
    for forbidden in (
        "Set-TeamLanAddress",
        "lan-address.ps1",
        "New-NetIPAddress",
        "Set-NetIPInterface",
        "Disable-NetAdapter",
        "GamepadMappings.txt",
        "VidPidIgnoreList.json",
        "DriverStationDashboardSettings.json",
    ):
        assert forbidden not in prov, f"Forbidden DS/NIC modification token '{forbidden}' found in provisioner"


def test_driver_station_power_lock_and_usb_policy() -> None:
    prov = _read_ascii_no_bom("deploy/provision-driver-station-win11.ps1")
    for expected in (
        "powercfg /h off",
        "monitor-timeout-dc 0",
        "CONSOLELOCK",
        "NoLockScreen",
        "ScreenSaveActive",
        "48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0",
    ):
        assert expected in prov, f"Missing #106 DS policy token '{expected}' in provision-driver-station-win11.ps1"


def test_driver_station_safe_sc_sdset_ace() -> None:
    prov = _read_ascii_no_bom("deploy/provision-driver-station-win11.ps1")
    assert "sc.exe" in prov and "sdset" in prov
    assert "(A;;CCLCSWRPWPLORC;;;IU)" in prov

    iu_aces = re.findall(r"\(A;;([A-Z]+);;;IU\)", prov)
    assert iu_aces, "Expected at least one interactive-user (IU) ACE in sc.exe sdset"
    forbidden_rights = {"DC", "WD", "WO", "SD"}
    for rights_str in iu_aces:
        assert len(rights_str) % 2 == 0, f"Malformed ACE rights string: {rights_str}"
        pairs = {rights_str[i : i + 2] for i in range(0, len(rights_str), 2)}
        overlap = pairs & forbidden_rights
        assert not overlap, f"Unsafe ACE right(s) {sorted(overlap)} granted to IU in {rights_str}"


def test_ds_emergency_stop_and_start_scripts() -> None:
    for rel in ("deploy/ds-emergency-stop.ps1", "deploy/ds-start-companion.ps1"):
        text = _read_ascii_no_bom(rel)
        assert "Team118-DsCompanion" in text, f"Missing service name in {rel}"
        assert "Format-Win32Arg" in text, f"Missing Format-Win32Arg in {rel}"
        assert "Format-QuotedArg" not in text, f"Old Format-QuotedArg helper remains in {rel}"
        assert "-Verb RunAs" in text, f"Missing UAC elevation fallback in {rel}"
        assert "-ElevatedRetry" in text, f"Missing -ElevatedRetry guard in {rel}"
        assert "Win32_Process" in text, f"Missing Win32_Process sweep in {rel}"
        assert not re.search(r"-match\s+['\"]ds_log_pusher['\"]", text), (
            f"Broad unanchored ds_log_pusher regex in {rel}"
        )
        assert r"tools\.ds_log_pusher" in text or r"ds_log_pusher\.py" in text, (
            f"Expected narrow ds_log_pusher regex in {rel}"
        )
        proc_fn_match = re.search(r"function\s+Get-CompanionProcesses\s*\{(.*?)\n\}", text, re.DOTALL)
        assert proc_fn_match is not None, f"Missing Get-CompanionProcesses in {rel}"
        proc_fn_body = proc_fn_match.group(1)
        assert not re.search(r"catch\s*\{\s*\$raw\s*=\s*@\(\)\s*\}", proc_fn_body), (
            f"Get-CompanionProcesses silently swallows enumeration errors in {rel}"
        )
        assert re.search(
            r"\b(?:Enum(?:eration)?(?:Ok|Succeeded|Success|Failed)|Enumerated|Query(?:Ok|Succeeded|Failed)|ProcEnumOk|Ok)\s*=",
            proc_fn_body,
            re.IGNORECASE,
        ), f"Get-CompanionProcesses must track process enumeration success in {rel}"
        assert "[CONFIRMED]" in text, f"Missing [CONFIRMED] banner in {rel}"
        assert "-NoPause" in text, f"Missing -NoPause switch in {rel}"
        # Zero-UAC fast path attempts service control before falling back to RunAs.
        runas_idx = text.index("-Verb RunAs")
        assert re.search(r"(Stop-Service|Start-Service|sc\.exe)", text[:runas_idx]), (
            f"Expected zero-UAC service command before -Verb RunAs fallback in {rel}"
        )


def test_install_ps1_driver_station_start_menu_prompt_omits_dashboard() -> None:
    install = _read_ascii_no_bom("install.ps1")
    match = re.search(
        r'\$startMenuPrompt\s*=\s*if\s*\(\$Role\s*-eq\s*"DriverStation"\)\s*\{(.*?)\}\s*else',
        install,
        re.DOTALL,
    )
    assert match is not None, "Missing DriverStation $startMenuPrompt branch in install.ps1"
    assert "Dashboard" not in match.group(1)


def test_uninstall_cleans_up_driver_station_service_and_shortcuts() -> None:
    uninstall = _read_ascii_no_bom("deploy/uninstall.ps1")
    assert "Team118-DsCompanion" in uninstall
    assert "STOP Team 118 MARS (Emergency).lnk" in uninstall
    assert "START Team 118 MARS (Driver Station).lnk" in uninstall
