"""Regression tests for Items 3 & 8: PowerShell 5.1 hardening, OTA rollback, fail-closed verification, and hive/LAN fixes."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".pytest_cache"}


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _iter_repo_ps1() -> list[Path]:
    return sorted(
        p
        for p in REPO_ROOT.rglob("*.ps1")
        if not any(part in _SKIP_DIRS for part in p.parts)
    )


def test_all_ps1_ps51_safe_and_guarded_stderr_merges() -> None:
    for ps1 in _iter_repo_ps1():
        text = ps1.read_text(encoding="utf-8")
        rel = str(ps1.relative_to(REPO_ROOT))
        assert "-Encoding utf8NoBOM" not in text, f"{rel} uses PS 7+ -Encoding utf8NoBOM"
        assert "??=" not in text, f"{rel} uses PS 7+ ??= operator"
        assert "-AsByteStream" not in text, f"{rel} uses PS 7+ -AsByteStream"

        # Every 2>&1 inside an ErrorActionPreference = "Stop" script must execute under Continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if "2>&1" not in line:
                continue
            window_start = max(1, lineno - 12)
            context = "\n".join(text.splitlines()[window_start - 1 : lineno])
            assert '$ErrorActionPreference = "Continue"' in context, (
                f"{rel}:{lineno} uses 2>&1 without a surrounding $ErrorActionPreference = \"Continue\" guard"
            )


def test_install_ps1_hardening_uac_verify_and_rollback() -> None:
    text = _read("install.ps1")
    for flag in (
        "-Repo",
        "-InstallRoot",
        "-DataRoot",
        "-ArchiveRoot",
        "-GitHubToken",
        "-NonInteractive",
        "-ForceConfig",
        "-SkipShortcuts",
        "-ProgressFile",
        "-ConfigOverridesJson",
        "-ReplaceAddress",
    ):
        assert flag in text.split("Start-Process -FilePath")[0].split("Read-YesNo -Prompt \"Re-launch")[1], (
            f"UAC relaunch missing forwarded param {flag}"
        )

    assert '$ExistingMeta.repo' in text
    assert 'release-manifest.json' in text
    assert 'missing required $($zipAsset.name).sha256' in text
    assert 'missing required $($zipAsset.name).sig' in text
    assert 'require_valid_release_signature' in text
    assert "SkipServiceRegistration = $true" not in text
    assert "$startedOk = Start-And-WaitService" in text
    assert "Post-update verification failed" in text
    assert "-Rollback" in text


def test_deploy_provisioners_and_lifecycle_scripts_hardened() -> None:
    deploy_ps1 = _read("deploy/deploy.ps1")
    assert deploy_ps1.count("-InstallRoot $InstallRoot -DataRoot $DataRoot") >= 2
    assert "Remove-Item -Path 'C:\\Windows\\Temp\\t118_unpack' -Recurse -Force" in deploy_ps1
    assert "if ($OldTarget -or -not $NoStart)" in deploy_ps1

    cart_prov = _read("deploy/provision-cart-win11.ps1")
    assert r"current\bin\ffmpeg.exe" in cart_prov
    assert r"platform-tools" in cart_prov
    assert "(?m)^ffmpeg_executable\\s*:.*$" in cart_prov
    assert '{ param($m) "ffmpeg_executable: $FFmpegExe" }' in cart_prov
    assert re.search(r"\[\\x00-\\x1f\\x7f\]", cart_prov)
    assert "(?m)^\" + [regex]::Escape($k)" in cart_prov
    # Overrides must run at top level OUTSIDE the Keep-existing else branch so fresh configs get them too
    assert re.search(r"(?m)^if \(\$ConfigOverridesJson -and \(Test-Path \$ConfigOverridesJson\)\)", cart_prov)

    pit_prov = _read("deploy/provision-pit-win11.ps1")
    assert "(?m)^rclone_executable" in pit_prov
    assert "(?m)^advantagescope_exe" in pit_prov
    assert "(?m)^\" + [regex]::Escape($k)" in pit_prov
    assert re.search(r"\[\\x00-\\x1f\\x7f\]", pit_prov)
    assert re.search(r"(?m)^if \(\$ConfigOverridesJson -and \(Test-Path \$ConfigOverridesJson\)\)", pit_prov)

    update_ps1 = _read("deploy/update.ps1")
    assert "try {" in update_ps1 and "catch {" in update_ps1

    uninstall_ps1 = _read("deploy/uninstall.ps1")
    assert "function Test-IsAdmin" in uninstall_ps1
    assert "-Verb RunAs" in uninstall_ps1

    kiosk_ps1 = _read("deploy/enable-cart-kiosk.ps1")
    assert "function Invoke-RegHiveCommand" in kiosk_ps1
    assert "[GC]::Collect()" in kiosk_ps1
    assert "[GC]::WaitForPendingFinalizers()" in kiosk_ps1
    assert "-Verb RunAs" in kiosk_ps1

    verify_ps1 = _read("deploy/verify-node.ps1")
    assert '(Join-Path $DataRoot "bin")' in verify_ps1
    assert '(Join-Path $DataRoot "platform-tools")' in verify_ps1
    assert 'Team118-*' in verify_ps1

    diag_ps1 = _read("deploy/diagnose-link.ps1")
    assert "AddMilliseconds($TimeoutMs)" in diag_ps1
    assert '$robotPrefix.' in diag_ps1

    lan_ps1 = _read("deploy/lan-address.ps1")
    assert "foreach ($dnsTarget in $dnsTargets)" in lan_ps1
    assert "Set-AdapterPinnedLan -AdapterName $AdapterName -Ip $TeamIp" in lan_ps1
    assert "rolled back to original static $pinIp/$pinPrefix" in lan_ps1
    assert "or $State.mode -eq 'replaced'" not in lan_ps1
