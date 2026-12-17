"""Tests for Item 16: CI workflow gates, release workflow hardening, checksum verification, and cut-release sync."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_yaml(rel_path: str) -> dict:
    return yaml.safe_load((REPO_ROOT / rel_path).read_text(encoding="utf-8"))


def test_ci_workflow_gates_and_matrix() -> None:
    ci = _load_yaml(".github/workflows/ci.yml")
    jobs = ci["jobs"]

    py_job = jobs["python-tests"]
    assert set(py_job["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "windows-latest"}
    py_steps = py_job["steps"]
    install_cmd = "\n".join(s.get("run", "") for s in py_steps)
    assert "--no-input --disable-pip-version-check" in install_cmd
    assert "ruff check shared cart-hub/backend pit-agent tools tests e2e" in install_cmd
    assert "pytest shared/tests cart-hub/backend/tests pit-agent/tests tests -v" in install_cmd
    bash_steps = [s for s in py_steps if "bash -n cart-hub/system/install-ubuntu.sh" in s.get("run", "")]
    assert len(bash_steps) == 1
    assert bash_steps[0].get("if") == "matrix.os == 'ubuntu-latest'"

    fe_job = jobs["frontend-builds"]
    fe_runs = "\n".join(s.get("run", "") for s in fe_job["steps"])
    assert "cmp -s cart-hub/frontend/src/index.css pit-agent/dashboard/src/index.css" in fe_runs
    assert "cmp -s cart-hub/frontend/src/sky.ts pit-agent/dashboard/src/sky.ts" in fe_runs
    web_steps = [s for s in fe_job["steps"] if s.get("working-directory") == "web-portal"]
    assert len(web_steps) == 1
    for cmd in ("npm ci", "npm run test:patch", "npm run test:api", "npm run build"):
        assert cmd in web_steps[0]["run"]

    ps_job = jobs["powershell-syntax"]
    ps_runs = "\n".join(s.get("run", "") for s in ps_job["steps"])
    assert "test-lan-policy.ps1" in ps_runs
    assert "$LASTEXITCODE" in ps_runs

    e2e_job = jobs["playwright-e2e"]
    assert e2e_job["runs-on"] == "ubuntu-latest"
    e2e_runs = "\n".join(s.get("run", "") for s in e2e_job["steps"])
    assert "npm --prefix cart-hub/frontend run build" in e2e_runs
    assert "npm --prefix pit-agent/dashboard run build" in e2e_runs
    assert "npx playwright install --with-deps chromium" in e2e_runs
    test_steps = [s for s in e2e_job["steps"] if s.get("working-directory") == "e2e" and s.get("run") == "npm test"]
    assert len(test_steps) == 1
    assert "MARS_PYTHON" in test_steps[0].get("env", {})
    upload_steps = [s for s in e2e_job["steps"] if "actions/upload-artifact" in s.get("uses", "")]
    assert len(upload_steps) == 1
    assert upload_steps[0]["if"] == "failure()"
    assert upload_steps[0]["with"]["path"] == "e2e/test-results"


def test_release_workflow_verify_and_package_assertions() -> None:
    rel = _load_yaml(".github/workflows/release.yml")
    jobs = rel["jobs"]

    verify = jobs["verify"]
    verify_runs = "\n".join(s.get("run", "") for s in verify["steps"])
    assert "ruff check shared cart-hub/backend pit-agent tools tests e2e" in verify_runs
    assert "test-lan-policy.ps1" in verify_runs
    web_steps = [s for s in verify["steps"] if s.get("working-directory") == "web-portal"]
    assert len(web_steps) == 1
    for cmd in ("npm ci", "npm run test:patch", "npm run test:api", "npm run build"):
        assert cmd in web_steps[0]["run"]

    build_pub = jobs["build-and-publish"]
    uses_list = [s.get("uses", "") for s in build_pub["steps"]]
    assert any(u.startswith("actions/setup-python@v5") for u in uses_list)
    assert any(u.startswith("actions/setup-node@v4") for u in uses_list)

    build_runs = "\n".join(s.get("run", "") for s in build_pub["steps"])
    assert ".build-cache\\python\\python.exe" not in build_runs
    assert "python -m venv $signVenv" in build_runs

    for required_entry in (
        "deploy/deploy.ps1",
        "deploy/install.ps1",
        "deploy/lan-address.ps1",
        "deploy/cart-config-migrations.json",
        "deploy/provision-cart-win11.ps1",
        "deploy/provision-pit-win11.ps1",
        "deploy/enable-cart-kiosk.ps1",
        "deploy/verify-node.ps1",
        "deploy/update.ps1",
        "deploy/uninstall.ps1",
        "deploy/winsw/Team118-CartHub.xml",
        "deploy/winsw/Team118-PitAgent.xml",
        "frontend/cart-hub/index.html",
        "frontend/pit-agent/index.html",
        "python/python.exe",
        "wheelhouse/frc_match_core-",
        "wheelhouse/cart_hub-",
        "wheelhouse/pit_agent-",
    ):
        assert required_entry in build_runs


def test_build_release_and_cut_release_structure() -> None:
    build_ps1 = (REPO_ROOT / "deploy" / "build-release.ps1").read_text(encoding="utf-8")
    assert '[string]$Version = "1.2.0"' in build_ps1
    for token in (
        "$ToolChecksumsFile",
        "$RequirePinnedChecksums",
        "function Get-FileSha256Hex",
        "function Assert-FileSha256",
        "function Import-ToolChecksumOverrides",
        "function Resolve-RemoteSha256",
        "function Resolve-GitHubAssetSha256",
        "tool_sha256",
    ):
        assert token in build_ps1

    cut_ps1 = (REPO_ROOT / "tools" / "cut-release.ps1").read_text(encoding="utf-8")
    assert "ruff check shared cart-hub/backend pit-agent tools tests e2e" in cut_ps1
    for token in (
        "npm run test:patch",
        "npm run test:api",
        "npm run build",
        r"web-portal\package.json",
        r"cart-hub\backend\cart_hub\__init__.py",
        r"pit-agent\pit_agent\__init__.py",
        r"deploy\build-release.ps1",
    ):
        assert token in cut_ps1


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh not installed")
def test_build_release_checksum_helpers_behavior(tmp_path: Path) -> None:
    build_script = REPO_ROOT / "deploy" / "build-release.ps1"
    sample_file = tmp_path / "artifact.bin"
    sample_bytes = b"team118-mars-checksum-test"
    sample_file.write_bytes(sample_bytes)
    import hashlib

    expected_sha = hashlib.sha256(sample_bytes).hexdigest()
    checksums_json = tmp_path / "checksums.json"
    checksums_json.write_text(json.dumps({"winsw": expected_sha, "platform_tools": expected_sha}), encoding="utf-8")

    bad_checksums_json = tmp_path / "bad_checksums.json"
    bad_checksums_json.write_text(json.dumps({"unknown_tool": expected_sha}), encoding="utf-8")

    harness = tmp_path / "test_helpers.ps1"
    harness.write_text(
        f"""
$ErrorActionPreference = "Stop"
$tokens = $null
$errs = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{build_script.as_posix()}', [ref]$tokens, [ref]$errs)
if ($errs.Count -gt 0) {{ throw "Parse error: $($errs[0].Message)" }}
$PinnedToolSha256 = [ordered]@{{ winsw = ""; python_standalone = ""; ffmpeg = ""; platform_tools = ""; rclone = "" }}
foreach ($fnName in @("Get-FileSha256Hex", "Assert-FileSha256", "Import-ToolChecksumOverrides")) {{
    $fnAst = $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $fnName }}, $true) | Select-Object -First 1
    if ($null -eq $fnAst) {{ throw "Missing function $fnName" }}
    Invoke-Expression $fnAst.Extent.Text
}}
$actual = Get-FileSha256Hex -Path '{sample_file.as_posix()}'
if ($actual -ne '{expected_sha}') {{ throw "Hash mismatch: $actual" }}
$verified = Assert-FileSha256 -Path '{sample_file.as_posix()}' -ExpectedSha256 '{expected_sha.upper()}' -Label 'artifact.bin'
if ($verified -ne '{expected_sha}') {{ throw "Assert-FileSha256 returned $verified" }}
$mismatchCaught = $false
try {{
    Assert-FileSha256 -Path '{sample_file.as_posix()}' -ExpectedSha256 ('0' * 64) -Label 'artifact.bin' | Out-Null
}}
catch {{
    $mismatchCaught = $true
}}
if (-not $mismatchCaught) {{ throw "Mismatch should have thrown" }}
Import-ToolChecksumOverrides -FilePath '{checksums_json.as_posix()}'
if ($PinnedToolSha256["winsw"] -ne '{expected_sha}' -or $PinnedToolSha256["platform_tools"] -ne '{expected_sha}') {{
    throw "Overrides not loaded"
}}
$badKeyCaught = $false
try {{
    Import-ToolChecksumOverrides -FilePath '{bad_checksums_json.as_posix()}'
}}
catch {{
    $badKeyCaught = $true
}}
if (-not $badKeyCaught) {{ throw "Unknown tool key should have thrown" }}
Write-Output "HELPERS_OK"
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(harness)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"pwsh failed:\n{proc.stdout}\n{proc.stderr}"
    assert "HELPERS_OK" in proc.stdout
