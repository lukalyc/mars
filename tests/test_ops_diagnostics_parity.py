"""Regression tests for Debrief diagnostics parity, deploy stop polling, and verify-node hardening."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_collect_diag_supports_debrief_health_fallback_and_local_adb() -> None:
    text = _read("deploy/collect-diag.ps1")
    assert '"Debrief"' in text
    assert "@(8080, 8090, 8095)" in text
    assert "/api/diagnostics/bundle" in text
    assert "/api/health" in text
    assert "platform-tools\\adb.exe" in text
    assert "$safeInstall\\current\\deploy\\collect-diag.ps1" in text
    assert ".TrimEnd('\\')" in text


def test_diagnose_link_supports_debrief_service_config_port_and_logs() -> None:
    text = _read("deploy/diagnose-link.ps1")
    assert '"Debrief"' in text
    assert "Team118-DebriefAgent" in text
    assert "debrief-config.yaml" in text
    assert "8095" in text
    assert "@(8080, 8090, 8095)" in text
    assert "cart_url" in text
    assert "240, 245, 246, 247, 250" in text
    assert "debrief-agent.log" in text


def test_deploy_polls_service_and_task_stop_state() -> None:
    text = _read("deploy/deploy.ps1")
    assert '$svc.Status -eq "Stopped"' in text
    assert '$task.State -ne "Running"' in text
    assert "still in state" in text


def test_verify_node_checks_version_service_role_aware_network_tools_and_powercfg() -> None:
    text = _read("deploy/verify-node.ps1")
    assert "Service Version Match" in text
    assert "Background Service ($ServiceName)" in text
    assert "System Clock / Timezone" in text
    assert "Offline (expected for air-gapped $Role node)" in text
    assert "Loopback-only service (no inbound firewall rules required)" in text
    assert "Cart HTTP Firewall Scope" in text
    assert "AdbWinApi.dll" in text
    assert "$adbPath version" in text
    assert "$ffmpegPath -version" in text
    assert "$global:LASTEXITCODE = 0" in text
    assert '$ErrorActionPreference = "Continue"' in text
    assert '"/api/events"' in text
    assert "if (${env:ProgramFiles(x86)})" in text
    assert "Debrief Unit Identity" in text
    assert "Debrief Video Browser (Edge/Chrome)" in text
    assert "not available on this system" in text
    assert "elseif ($Role -eq \"Pit\")" in text
    assert "archive_root\\s*:\\s*\"([^\"\\r\\n]*)\"" in text
    assert "archive_root\\s*:\\s*'([^'\\r\\n]*)'" in text
