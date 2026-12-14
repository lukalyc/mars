"""Tests for Quick Wins Bundle C (installer, startup tasks, rclone, dashboard auto-launch, AdvantageScope)."""

from __future__ import annotations

import re
from pathlib import Path

from pit_agent import launcher

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(rel_path: str) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Item 6: find_advantagescope_executable unit tests
# ---------------------------------------------------------------------------


def test_find_advantagescope_configured_path(tmp_path: Path) -> None:
    exe = tmp_path / "CustomAdvantageScope.exe"
    exe.write_bytes(b"MZ")
    found = launcher.find_advantagescope_executable(str(exe))
    assert found == exe


def test_find_advantagescope_wpilib_public_newest_year_first(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "none_local"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "none_pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "none_pfx86"))
    monkeypatch.setattr(launcher, "WPILIB_PUBLIC_ROOT", tmp_path / "wpilib")
    monkeypatch.setattr(launcher.shutil, "which", lambda _name: None)

    exe_2025 = tmp_path / "wpilib" / "2025" / "AdvantageScope" / "AdvantageScope.exe"
    exe_2026 = tmp_path / "wpilib" / "2026" / "AdvantageScope" / "AdvantageScope.exe"
    exe_2025.parent.mkdir(parents=True)
    exe_2026.parent.mkdir(parents=True)
    exe_2025.write_bytes(b"MZ")
    exe_2026.write_bytes(b"MZ")

    found = launcher.find_advantagescope_executable(None)
    assert found == exe_2026


def test_find_advantagescope_missing_returns_none(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "none_local"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "none_pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "none_pfx86"))
    monkeypatch.setattr(launcher, "WPILIB_PUBLIC_ROOT", tmp_path / "no_wpilib")
    monkeypatch.setattr(launcher.shutil, "which", lambda _name: None)

    assert launcher.find_advantagescope_executable(str(tmp_path / "missing.exe")) is None


# ---------------------------------------------------------------------------
# Item 2: Scheduled Task headless -AtStartup + SYSTEM ServiceAccount + zero limit
# ---------------------------------------------------------------------------


def test_scheduled_task_fallbacks_have_system_principal_and_zero_time_limit() -> None:
    for rel in (
        "deploy/provision-cart-win11.ps1",
        "deploy/provision-pit-win11.ps1",
        "pit-agent/windows/install-pit-agent.ps1",
    ):
        text = _read(rel)
        assert "-ExecutionTimeLimit ([TimeSpan]::Zero)" in text, f"Missing zero ExecutionTimeLimit in {rel}"
        assert 'New-ScheduledTaskPrincipal' in text, f"Missing New-ScheduledTaskPrincipal in {rel}"
        assert 'NT AUTHORITY\\SYSTEM' in text, f"Missing NT AUTHORITY\\SYSTEM in {rel}"
        assert 'ServiceAccount' in text, f"Missing ServiceAccount LogonType in {rel}"


# ---------------------------------------------------------------------------
# Item 4b: rclone standardized install path & existing-config migration
# ---------------------------------------------------------------------------


def test_rclone_auto_resolve_and_migration_in_pit_provisioner() -> None:
    pit_prov = _read("deploy/provision-pit-win11.ps1")
    assert 'current\\bin\\rclone.exe' in pit_prov
    assert 'bin\\rclone.exe' in pit_prov
    assert re.search(
        r"\[regex\]::Replace\(\s*\$cfgText\s*,\s*'\(\?m\)\^\\s\*rclone_executable\\s\*:\.\*\$'\s*,\s*\{",
        pit_prov,
    ), "rclone_executable replacement must use a scriptblock evaluator"

    install_ps1 = _read("install.ps1")
    assert "Install-RcloneTool" in install_ps1
    assert "rclone-current-windows-amd64.zip" in install_ps1


# ---------------------------------------------------------------------------
# Item 5: Optional Pit Dashboard auto-launch & uninstall cleanup
# ---------------------------------------------------------------------------


def test_pit_dashboard_autolaunch_and_uninstall_cleanup() -> None:
    pit_prov = _read("deploy/provision-pit-win11.ps1")
    assert "[switch]$SkipDashboardAutoLaunch" in pit_prov
    assert "Team118-PitDashboard" in pit_prov
    assert "launch-pit-dashboard.ps1" in pit_prov
    assert "--app=" in pit_prov
    assert "--kiosk" not in pit_prov

    install_ps1 = _read("install.ps1")
    assert "SkipDashboardAutoLaunch" in install_ps1

    uninstall_ps1 = _read("deploy/uninstall.ps1")
    assert "Team118-PitDashboard" in uninstall_ps1
    assert "launch-pit-dashboard.ps1" in uninstall_ps1


# ---------------------------------------------------------------------------
# Item 6: AdvantageScope existing-config patching, prompt, and verify-node
# ---------------------------------------------------------------------------


def test_advantagescope_existing_config_patch_and_verify() -> None:
    pit_prov = _read("deploy/provision-pit-win11.ps1")
    assert re.search(
        r"\[regex\]::Replace\(\s*\$cfgText\s*,\s*'\(\?m\)\^\\s\*advantagescope_exe\\s\*:\.\*\$'\s*,\s*\{",
        pit_prov,
    ), "advantagescope_exe replacement must use a scriptblock evaluator"

    verify_ps1 = _read("deploy/verify-node.ps1")
    assert "AdvantageScope Desktop" in verify_ps1
    assert "advantagescope_exe" in verify_ps1

    install_ps1 = _read("install.ps1")
    assert "ProgramFiles(x86)" in install_ps1
    assert r"C:\Users\Public\wpilib" in install_ps1
