"""Tests for Debrief Laptop (ThinkPad X12 Gen 1) provisioning, installer, and PS 5.1 safety."""

from __future__ import annotations

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _all_ps1_files() -> list[Path]:
    return sorted(
        p
        for p in REPO_ROOT.rglob("*.ps1")
        if not any(part in {"node_modules", ".build-cache", "releases", ".git"} for part in p.parts)
    )


def test_debrief_role_wired_across_installer_deploy_and_winsw() -> None:
    install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
    assert '"Debrief"' in install_ps1
    assert "[3] Debrief Laptop" in install_ps1
    assert "debrief-config.yaml" in install_ps1
    assert "Team118-DebriefAgent" in install_ps1
    assert "provision-debrief-win11.ps1" in install_ps1
    assert r"C:\FRC_DebriefData" in install_ps1

    for rel in (
        "deploy/deploy.ps1",
        "deploy/update.ps1",
        "deploy/verify-node.ps1",
        "deploy/uninstall.ps1",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "Debrief" in text, rel
        if rel in ("deploy/deploy.ps1", "deploy/uninstall.ps1"):
            assert "Team118-DebriefAgent" in text, rel
        elif rel == "deploy/verify-node.ps1":
            assert "8095" in text and "debrief-config.yaml" in text, rel

    winsw_path = REPO_ROOT / "deploy" / "winsw" / "Team118-DebriefAgent.xml"
    assert winsw_path.is_file()
    tree = ET.parse(winsw_path)
    root = tree.getroot()
    assert root.findtext("id") == "Team118-DebriefAgent"
    assert root.findtext("executable") is not None
    args = root.findtext("arguments") or ""
    assert "-m debrief_agent.app" in args
    assert "debrief-config.yaml" in args


def test_thinkpad_x12_power_policy_and_toggleable_wifi() -> None:
    prov = (REPO_ROOT / "deploy" / "provision-debrief-win11.ps1").read_text(encoding="utf-8")
    for expected in (
        "[int]$BatteryScreenTimeoutMin = 15",
        "standby-timeout-ac 0",
        "standby-timeout-dc 0",
        "monitor-timeout-ac 0",
        "monitor-timeout-dc $BatteryScreenTimeoutMin",
        "hibernate-timeout-ac 0",
        "hibernate-timeout-dc 0",
        "powercfg /h off",
        "5ca83367-6e45-459f-a27b-476b1d01c936 0",
        "48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0",
    ):
        assert expected in prov

    # Debrief laptops stay toggleable on Wi-Fi so operators can re-enable internet for install.ps1 updates.
    assert "Disable-NetAdapter" not in prov


def test_airplane_mode_reminders_present_across_installer_update_and_verify() -> None:
    install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "Airplane Mode ON" in install_ps1

    update_ps1 = (REPO_ROOT / "deploy" / "update.ps1").read_text(encoding="utf-8")
    assert "Airplane Mode ON" in update_ps1

    verify_ps1 = (REPO_ROOT / "deploy" / "verify-node.ps1").read_text(encoding="utf-8")
    assert "Competition Airplane Mode (Wi-Fi/BT off)" in verify_ps1


def test_all_powershell_scripts_are_ascii_and_bom_free() -> None:
    ps_files = _all_ps1_files()
    assert len(ps_files) >= 10
    for path in ps_files:
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {path.relative_to(REPO_ROOT)}"
        bad_bytes = [(i, b) for i, b in enumerate(raw) if b >= 128]
        assert not bad_bytes, (
            f"Non-ASCII byte(s) in {path.relative_to(REPO_ROOT)} "
            f"(first at offset {bad_bytes[0][0]}: 0x{bad_bytes[0][1]:02x})"
        )


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh not installed")
def test_all_powershell_scripts_parse_cleanly() -> None:
    ps_cmd = (
        '$ErrorActionPreference = "Stop"; '
        '$files = Get-ChildItem -Recurse -Filter "*.ps1" | '
        'Where-Object { $_.FullName -notmatch "node_modules|\\\\.build-cache|releases" }; '
        'foreach ($f in $files) { '
        '$t = $null; $e = $null; '
        '[System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$t, [ref]$e) | Out-Null; '
        'if ($e -and $e.Count -gt 0) { throw "Parse error in $($f.FullName): $($e[0].Message)" } '
        '}; Write-Output ("PARSED_" + $files.Count)'
    )
    proc = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", ps_cmd],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"pwsh AST parse failed:\n{proc.stdout}\n{proc.stderr}"
    assert "PARSED_" in proc.stdout
