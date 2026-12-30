"""Regression tests for Windows 11 installer, NIC fallback, WinSW XML, and OTA runner fixes."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from frc_match_core import updater

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_lan_address_netsh_fallback_assigns_mask_before_call() -> None:
    text = _read("deploy/lan-address.ps1")
    assert "mask=(Convert-PrefixLengthToNetmask" not in text
    assert "$mask = Convert-PrefixLengthToNetmask -PrefixLength $PrefixLength" in text
    assert 'add address name="$AdapterName" address=$Ip mask=$mask' in text


def test_debrief_provisioner_respects_replace_address_and_aligns_shortcut_profile() -> None:
    text = _read("deploy/provision-debrief-win11.ps1")
    assert "-ReplaceAddress:$true" not in text
    assert "-ReplaceAddress:$ReplaceAddress" in text
    assert "-Backup $backup" in text
    assert "if ($lan.Ok)" in text
    assert "--user-data-dir=" in text
    assert "--start-fullscreen" in text
    assert "--start-maximized" not in text
    assert r"Team118\DebriefBrowser" in text
    assert text.index("chrome.exe") < text.index("msedge.exe")
    assert "Team118-DebriefBrowser" in text
    assert "launch-debrief-browser.ps1" in text
    assert "System.Net.Sockets.TcpClient" in text
    assert not any(
        "Invoke-WebRequest" in line and not line.lstrip().startswith("#")
        for line in text.splitlines()
    )


def test_install_and_update_wait_for_uac_elevation_and_propagate_exit_code() -> None:
    install_ps1 = _read("install.ps1")
    assert "-Verb RunAs -Wait -PassThru" in install_ps1
    assert "if ($null -eq $elevProc)" in install_ps1
    assert "Administrator elevation was cancelled or failed" in install_ps1
    assert "exit $elevProc.ExitCode" in install_ps1

    update_ps1 = _read("deploy/update.ps1")
    assert "function Test-IsAdmin" in update_ps1
    assert "-Verb RunAs -Wait -PassThru" in update_ps1
    assert ".TrimEnd('\\')" in update_ps1
    assert "if ($null -eq $elevProc)" in update_ps1
    assert "Administrator elevation was cancelled or failed" in update_ps1
    assert "exit $elevProc.ExitCode" in update_ps1


def test_winsw_xml_files_are_strictly_ascii_and_provisioners_read_utf8() -> None:
    for rel in (
        "deploy/winsw/Team118-CartHub.xml",
        "deploy/winsw/Team118-PitAgent.xml",
        "deploy/winsw/Team118-DebriefAgent.xml",
        "deploy/winsw/Team118-DsCompanion.xml",
    ):
        raw = (REPO_ROOT / rel).read_bytes()
        assert all(b < 128 for b in raw), f"Non-ASCII byte in {rel}"

    assert "ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)" in _read("deploy/provision-cart-win11.ps1")
    assert "ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)" in _read("deploy/provision-pit-win11.ps1")
    assert "ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)" in _read("deploy/provision-debrief-win11.ps1")
    assert "ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)" in _read(
        "deploy/provision-driver-station-win11.ps1"
    )


def test_ota_runner_writes_utf8_logs_and_preserves_existing_error_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = tmp_path / "team118-mars-1.3.2.zip"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("deploy/deploy.ps1", "Write-Host ok\n")
        zf.writestr("deploy/install.ps1", "Write-Host ok\n")

    captured: dict[str, Path] = {}
    monkeypatch.setattr(updater.platform, "system", lambda: "Windows")

    def _fake_spawn(runner_ps1: Path, _staging_dir: Path) -> str:
        captured["runner"] = runner_ps1
        return "mock"

    monkeypatch.setattr(updater, "_spawn_detached_powershell", _fake_spawn)

    updater.launch_detached_deploy(
        role="Cart",
        package_path=pkg,
        expected_sha256=None,
        install_root=tmp_path / "install",
        data_root=tmp_path / "data",
    )
    body = captured["runner"].read_text(encoding="utf-8")
    assert "*>>" not in body
    assert "$_ -is [string]" in body
    assert "[System.IO.File]::AppendAllText($logFile" in body
    assert "$utf8NoBom" in body
    assert "$existing.stage -eq 'error' -and $existing.error" in body
    assert "$hasExistingError" in body
    assert "if (-not $hasExistingError)" in body
