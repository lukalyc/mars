"""Tests for Item 16: CI workflow gates, release workflow hardening, checksum verification, and cut-release sync."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tomllib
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
    assert "-e ./debrief-agent" in install_cmd
    assert "ruff check shared cart-hub/backend pit-agent debrief-agent tools tests e2e" in install_cmd
    assert "pytest shared/tests cart-hub/backend/tests pit-agent/tests debrief-agent/tests tests -v" in install_cmd
    bash_steps = [s for s in py_steps if "bash -n cart-hub/system/install-ubuntu.sh" in s.get("run", "")]
    assert len(bash_steps) == 1
    assert bash_steps[0].get("if") == "matrix.os == 'ubuntu-latest'"
    py_ffmpeg_steps = [
        s for s in py_steps if "ffmpeg" in s.get("run", "") and s.get("if") == "matrix.os == 'ubuntu-latest'"
    ]
    assert py_ffmpeg_steps

    fe_job = jobs["frontend-builds"]
    fe_steps = fe_job["steps"]
    fe_runs = "\n".join(s.get("run", "") for s in fe_steps)
    assert "cmp -s cart-hub/frontend/src/index.css pit-agent/dashboard/src/index.css" in fe_runs
    assert "cmp -s cart-hub/frontend/src/sky.ts pit-agent/dashboard/src/sky.ts" in fe_runs
    for shared_ui_file in (
        "shared-ui/theme.css",
        "shared-ui/sky.ts",
        "shared-ui/matchLabel.ts",
        "shared-ui/springCore.ts",
        "shared-ui/assets/team-118-mark.svg",
    ):
        assert f"test -f {shared_ui_file}" in fe_runs
    parity_steps = [s for s in fe_steps if s.get("name") == "Verify shared UI theme parity"]
    assert len(parity_steps) == 1
    parity_run = parity_steps[0]["run"]
    assert re.search(
        r"""legacy_svgs="\$\(find\s+shared-ui\s+cart-hub/frontend\s+pit-agent/dashboard\s+"""
        r"""-path\s+'\*/node_modules'\s+-prune\s+-o\s+-type\s+f\s+"""
        r"""\\\(\s+-name\s+'stars-far\.svg'\s+-o\s+-name\s+'stars-near\.svg'\s+\\\)\s+-print\)"\s*""",
        parity_run,
    )
    guard_match = re.search(r'if \[ -n "\$legacy_svgs" \]; then\s+(.*?)\nfi\b', parity_run, re.DOTALL)
    assert guard_match is not None
    assert "exit 1" in guard_match.group(1)
    ffmpeg_idx = next(i for i, s in enumerate(fe_steps) if "ffmpeg" in s.get("run", ""))
    debrief_fe_steps = [s for s in fe_steps if s.get("working-directory") == "debrief-agent/player"]
    assert len(debrief_fe_steps) == 1
    assert "npm ci" in debrief_fe_steps[0]["run"]
    assert "npm run build" in debrief_fe_steps[0]["run"]
    web_steps = [s for s in fe_steps if s.get("working-directory") == "web-portal"]
    assert len(web_steps) == 1
    for cmd in ("npm ci", "npm run test:api", "npm run build"):
        assert cmd in web_steps[0]["run"]
    field_recorder_steps = [s for s in fe_steps if s.get("working-directory") == "field-recorder"]
    assert len(field_recorder_steps) == 1
    assert "npm run check && npm test && npm run test:smoke" in field_recorder_steps[0]["run"]
    fr_idx = next(i for i, s in enumerate(fe_steps) if s.get("working-directory") == "field-recorder")
    assert ffmpeg_idx < fr_idx

    ps_job = jobs["powershell-syntax"]
    ps_runs = "\n".join(s.get("run", "") for s in ps_job["steps"])
    assert "test-lan-policy.ps1" in ps_runs
    assert "test-installer-ota-smoke.ps1" in ps_runs
    assert "$LASTEXITCODE" in ps_runs

    e2e_job = jobs["playwright-e2e"]
    assert e2e_job["runs-on"] == "ubuntu-latest"
    e2e_steps = e2e_job["steps"]
    e2e_runs = "\n".join(s.get("run", "") for s in e2e_steps)
    assert "-e ./debrief-agent" in e2e_runs
    assert "npm --prefix cart-hub/frontend run build" in e2e_runs
    assert "npm --prefix pit-agent/dashboard run build" in e2e_runs
    assert "npm --prefix debrief-agent/player run build" in e2e_runs
    assert "npm --prefix web-portal ci" in e2e_runs
    assert "npm --prefix web-portal run build" in e2e_runs
    assert "npx playwright install --with-deps chromium" in e2e_runs
    build_idx = next(i for i, s in enumerate(e2e_steps) if "npm --prefix web-portal run build" in s.get("run", ""))
    test_idx = next(
        i for i, s in enumerate(e2e_steps) if s.get("working-directory") == "e2e" and s.get("run") == "npm test"
    )
    assert build_idx < test_idx
    test_steps = [s for s in e2e_steps if s.get("working-directory") == "e2e" and s.get("run") == "npm test"]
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
    assert "-e ./debrief-agent" in verify_runs
    assert "ruff check shared cart-hub/backend pit-agent debrief-agent tools tests e2e" in verify_runs
    assert "pytest shared/tests cart-hub/backend/tests pit-agent/tests debrief-agent/tests tests -v" in verify_runs
    assert "test-lan-policy.ps1" in verify_runs
    web_steps = [s for s in verify["steps"] if s.get("working-directory") == "web-portal"]
    assert len(web_steps) == 1
    for cmd in ("npm ci", "npm run test:api", "npm run build"):
        assert cmd in web_steps[0]["run"]
    field_recorder_steps = [s for s in verify["steps"] if s.get("working-directory") == "field-recorder"]
    assert len(field_recorder_steps) == 1
    for cmd in ("npm run check", "npm test"):
        assert cmd in field_recorder_steps[0]["run"]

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
        "deploy/provision-debrief-win11.ps1",
        "deploy/provision-field-recorder-win11.ps1",
        "deploy/provision-driver-station-win11.ps1",
        "deploy/ds-emergency-stop.ps1",
        "deploy/ds-start-companion.ps1",
        "deploy/enable-cart-kiosk.ps1",
        "deploy/verify-node.ps1",
        "deploy/update.ps1",
        "deploy/uninstall.ps1",
        "deploy/winsw/Team118-CartHub.xml",
        "deploy/winsw/Team118-PitAgent.xml",
        "deploy/winsw/Team118-DebriefAgent.xml",
        "deploy/winsw/Team118-FieldRecorder.xml",
        "deploy/winsw/Team118-DsCompanion.xml",
        "field-recorder/recorder.mjs",
        "tools/__init__.py",
        "tools/ds_log_pusher.py",
        "bin/node.exe",
        "bin/ffprobe.exe",
        "frontend/cart-hub/index.html",
        "frontend/pit-agent/index.html",
        "frontend/debrief-agent/index.html",
        "python/python.exe",
        "wheelhouse/frc_match_core-",
        "wheelhouse/cart_hub-",
        "wheelhouse/pit_agent-",
        "wheelhouse/debrief_agent-",
    ):
        assert required_entry in build_runs
    assert "-Role Debrief" in build_runs
    assert "http://127.0.0.1:18095/api/health" in build_runs
    assert "-Role FieldRecorder" in build_runs
    assert "http://127.0.0.1:11855/api/health" in build_runs
    assert "-Role DriverStation" in build_runs
    assert "Team118-DsCompanion" in build_runs

    smoke_step = next(s["run"] for s in build_pub["steps"] if "-Role FieldRecorder" in s.get("run", ""))
    fr_start = smoke_step.index("-Role FieldRecorder")
    ds_start = smoke_step.index("-Role DriverStation")
    assert fr_start < ds_start
    fr_section = smoke_step[fr_start:ds_start]
    assert re.search(r'verify-node\.ps1"\)\s*`\s*-Role FieldRecorder -Port 11855', fr_section)
    assert "http://127.0.0.1:11855/api/library" in fr_section
    assert '"ROBONAUTS MATCH RECORDER"' in fr_section
    assert "finally {" in fr_section
    fr_finally = fr_section.split("finally {", 1)[1]
    assert "Remove-Item Env:RECORDER_CONFIG" in fr_finally

    ds_section = smoke_step[ds_start:]
    assert "fastapi" in ds_section and "uvicorn" in ds_section
    assert "tools.ds_log_pusher" in ds_section
    assert "httpx" in ds_section and "frc_match_core" in ds_section
    assert "provision-driver-station-win11.ps1" in ds_section
    assert "tools.ds_log_pusher --help" in ds_section
    assert re.search(r'verify-node\.ps1"\)\s*`\s*-Role DriverStation -Port 0', ds_section)
    assert "finally {" in ds_section
    ds_finally = ds_section.split("finally {", 1)[1]
    assert "Env:PYTHONPATH" in ds_finally


def test_build_release_and_cut_release_structure() -> None:
    expected_version = tomllib.loads((REPO_ROOT / "shared" / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["version"]
    build_ps1 = (REPO_ROOT / "deploy" / "build-release.ps1").read_text(encoding="utf-8")
    assert f'[string]$Version = "{expected_version}"' in build_ps1
    for token in (
        "$ToolChecksumsFile",
        "$RequirePinnedChecksums",
        "function Get-FileSha256Hex",
        "function Assert-FileSha256",
        "function Import-ToolChecksumOverrides",
        "function Resolve-RemoteSha256",
        "function Resolve-GitHubAssetSha256",
        "function Enable-Tls12Plus",
        "-DisableKeepAlive",
        "/releases/download/$PythonStandaloneTag/SHA256SUMS",
        "Resolve-GitHubAssetSha256 -ReleaseApiUrl $PythonStandaloneReleaseApiUrl",
        "tool_sha256",
        "debrief-agent",
        "field-recorder",
        "ffprobe.exe",
        "node.exe",
        "node_bundled",
    ):
        assert token in build_ps1
    assert '"$PythonStandaloneUrl.sha256"' not in build_ps1

    cut_ps1 = (REPO_ROOT / "tools" / "cut-release.ps1").read_text(encoding="utf-8")
    assert "ruff check shared cart-hub/backend pit-agent debrief-agent tools tests e2e" in cut_ps1
    for token in (
        "npm run test:api",
        "npm run build",
        r"web-portal\package.json",
        r"cart-hub\backend\cart_hub\__init__.py",
        r"pit-agent\pit_agent\__init__.py",
        r"debrief-agent\debrief_agent\__init__.py",
        r"debrief-agent\player\package.json",
        r"deploy\build-release.ps1",
        r"shared-ui\theme.css",
        r"shared-ui\sky.ts",
        r"shared-ui\matchLabel.ts",
        r"shared-ui\springCore.ts",
        r"shared-ui\assets\team-118-mark.svg",
    ):
        assert token in cut_ps1

    fr_match = re.search(
        r"\$fieldRecorderDir\s*=.*?Push-Location\s+\$fieldRecorderDir\s*(.*?)Pop-Location",
        cut_ps1,
        flags=re.DOTALL,
    )
    assert fr_match is not None, "Expected field-recorder Push-Location ... Pop-Location block in tools/cut-release.ps1"
    fr_block = fr_match.group(1)
    assert "& $npmCmd.Source run check" in fr_block
    assert "& $npmCmd.Source test" in fr_block
    check_idx = fr_block.index("& $npmCmd.Source run check")
    test_idx = fr_block.index("& $npmCmd.Source test")
    assert "$LASTEXITCODE" in fr_block[check_idx:test_idx], "Missing $LASTEXITCODE guard after field-recorder run check"
    assert "$LASTEXITCODE" in fr_block[test_idx:], "Missing $LASTEXITCODE guard after field-recorder test"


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


_NATIVE_TOOLS = {
    "python",
    "python3",
    "pip",
    "pip3",
    "ruff",
    "pytest",
    "npm",
    "npx",
    "node",
    "powershell",
    "pwsh",
    "gh",
    "git",
    "bash",
    "tar",
    "robocopy",
    "scp",
    "ssh",
    "cmd",
}


def _strip_gha_and_herestrings(script: str) -> str:
    import re

    cleaned = re.sub(r"\$\{\{.*?\}\}", "GHA_EXPR", script, flags=re.DOTALL)
    # Strip PowerShell here-strings (@' ... '@ and @" ... "@) so embedded markdown/YAML is ignored
    cleaned = re.sub(
        r"(?ms)@(['\"])[ \t]*\r?\n(?:.*?\r?\n)?^\1@",
        lambda m: m.group(1) * 2,
        cleaned,
    )
    return cleaned


def _split_pwsh_statements(text: str) -> list[str]:
    """Tokenize PowerShell text into top-level statement strings separated by ;, newlines, {, }."""
    tokens: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(text)
    in_single = False
    in_double = False
    paren_depth = 0

    def _flush() -> None:
        s = "".join(buf).strip()
        buf.clear()
        if s:
            tokens.append(s)

    while i < n:
        ch = text[i]
        if in_single:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    buf.append(text[i + 1])
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "`" and i + 1 < n:
                buf.append(ch)
                buf.append(text[i + 1])
                i += 2
                continue
            buf.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "#":
            # Line comment outside quotes
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "`" and i + 1 < n:
            if text[i + 1] in "\r\n":
                i += 2
                if i < n and text[i - 1] == "\r" and text[i] == "\n":
                    i += 1
                buf.append(" ")
                continue
            buf.append(ch)
            buf.append(text[i + 1])
            i += 2
            continue
        if ch == "(":
            paren_depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")" and paren_depth > 0:
            paren_depth -= 1
            buf.append(ch)
            i += 1
            continue

        if paren_depth == 0:
            if ch in "{};":
                _flush()
                if ch in "{}":
                    tokens.append(ch)
                i += 1
                continue
            if ch in "\r\n":
                _flush()
                i += 1
                continue
        buf.append(ch)
        i += 1

    _flush()
    return tokens


def _parse_pwsh_block(tokens: list[str], idx: int = 0, stop_on_brace: bool = False) -> tuple[list[dict], int]:
    import re

    nodes: list[dict] = []
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if tok == "}":
            if stop_on_brace:
                return nodes, idx + 1
            idx += 1
            continue
        if tok == "{":
            body, idx = _parse_pwsh_block(tokens, idx + 1, stop_on_brace=True)
            nodes.append({"kind": "block", "body": body})
            continue

        m_ctrl = re.match(r"^(if|elseif|else|try|catch|finally|foreach|for|while)\b(.*)$", tok, re.IGNORECASE)
        if m_ctrl and idx + 1 < n and tokens[idx + 1] == "{":
            kw = m_ctrl.group(1).lower()
            header = m_ctrl.group(2).strip()
            body, idx = _parse_pwsh_block(tokens, idx + 2, stop_on_brace=True)
            if kw in ("if", "elseif", "else"):
                if kw == "if":
                    nodes.append({"kind": "if_chain", "branches": [(header, body)]})
                elif nodes and nodes[-1]["kind"] == "if_chain":
                    nodes[-1]["branches"].append((header, body))
                else:
                    nodes.append({"kind": "if_chain", "branches": [(header, body)]})
            else:
                nodes.append({"kind": kw, "header": header, "body": body})
            continue

        nodes.append({"kind": "stmt", "text": tok})
        idx += 1
    return nodes, idx


def _extract_top_level_assign(stmt: str) -> tuple[str | None, str]:
    in_single = False
    in_double = False
    paren = 0
    i = 0
    while i < len(stmt):
        ch = stmt[i]
        if in_single:
            if ch == "'":
                if i + 1 < len(stmt) and stmt[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "`" and i + 1 < len(stmt):
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "(":
            paren += 1
        elif ch == ")" and paren > 0:
            paren -= 1
        elif ch == "=" and paren == 0:
            lhs = stmt[:i].strip()
            if lhs.startswith("$") and all(c.isalnum() or c in "_$" for c in lhs):
                return lhs, stmt[i + 1 :].strip()
        i += 1
    return None, stmt.strip()


def _statement_invokes_native(stmt: str) -> bool:
    import re

    _lhs, rhs = _extract_top_level_assign(stmt)
    cand = rhs.strip()
    while cand.startswith("(") and cand.endswith(")"):
        cand = cand[1:-1].strip()
    if cand.startswith("@"):
        return False

    # Split top-level pipeline stages
    stages: list[str] = []
    cur: list[str] = []
    in_s = False
    in_d = False
    paren = 0
    i = 0
    while i < len(cand):
        ch = cand[i]
        if in_s:
            cur.append(ch)
            if ch == "'":
                if i + 1 < len(cand) and cand[i + 1] == "'":
                    cur.append(cand[i + 1])
                    i += 2
                    continue
                in_s = False
            i += 1
            continue
        if in_d:
            if ch == "`" and i + 1 < len(cand):
                cur.append(ch)
                cur.append(cand[i + 1])
                i += 2
                continue
            cur.append(ch)
            if ch == '"':
                in_d = False
            i += 1
            continue
        if ch == "'":
            in_s = True
        elif ch == '"':
            in_d = True
        elif ch == "(":
            paren += 1
        elif ch == ")" and paren > 0:
            paren -= 1
        elif ch == "|" and paren == 0:
            stages.append("".join(cur).strip())
            cur.clear()
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        stages.append("".join(cur).strip())

    for stage in stages:
        s = stage.strip()
        if not s:
            continue
        is_amp = False
        if s.startswith("& "):
            is_amp = True
            s = s[2:].strip()
        elif s.startswith("&"):
            is_amp = True
            s = s[1:].strip()
        if not s:
            continue
        first = s.split()[0].strip("\"'")
        stem = Path(first.replace("\\", "/")).stem.lower()
        suffix = Path(first.replace("\\", "/")).suffix.lower()
        if is_amp and (first.startswith("$") or stem in _NATIVE_TOOLS or suffix in {".exe", ".ps1", ".cmd", ".bat"}):
            return True
        if stem in _NATIVE_TOOLS or suffix in {".exe", ".ps1", ".cmd", ".bat"}:
            # Exclude bare variable comparisons/assignments like $python = ...
            if re.match(r"^[A-Za-z0-9_.\\/-]+$", first):
                return True
    return False


def _is_exitcode_guard(nodes: list[dict], next_idx: int) -> bool:
    import re

    if next_idx >= len(nodes):
        return False
    nxt = nodes[next_idx]
    if nxt["kind"] == "if_chain":
        header = nxt["branches"][0][0]
        return "$lastexitcode" in header.lower()
    if nxt["kind"] == "stmt":
        text = nxt["text"]
        if re.match(r"^exit\b.*\$LASTEXITCODE\b", text, re.IGNORECASE):
            return True
        lhs, rhs = _extract_top_level_assign(text)
        if lhs and "$lastexitcode" in rhs.lower():
            if next_idx + 1 < len(nodes) and nodes[next_idx + 1]["kind"] == "if_chain":
                header = nodes[next_idx + 1]["branches"][0][0]
                return lhs.lower() in header.lower()
    return False


def _find_unguarded_pwsh_native_calls(script: str) -> list[str]:
    tokens = _split_pwsh_statements(_strip_gha_and_herestrings(script))
    ast_nodes, _ = _parse_pwsh_block(tokens, 0, stop_on_brace=False)
    violations: list[str] = []

    def _walk(nodes: list[dict], is_top_level: bool, next_sibling_is_guard: bool) -> None:
        if is_top_level and len(nodes) == 1 and nodes[0]["kind"] == "stmt":
            return
        for idx, node in enumerate(nodes):
            kind = node["kind"]
            has_guard_after = _is_exitcode_guard(nodes, idx + 1)
            at_block_tail = idx == len(nodes) - 1
            if kind == "stmt":
                if _statement_invokes_native(node["text"]):
                    if not has_guard_after and not (at_block_tail and next_sibling_is_guard):
                        violations.append(node["text"])
            elif kind == "if_chain":
                for _header, branch_body in node["branches"]:
                    _walk(branch_body, is_top_level=False, next_sibling_is_guard=has_guard_after)
            else:
                _walk(node["body"], is_top_level=False, next_sibling_is_guard=False)

    _walk(ast_nodes, is_top_level=True, next_sibling_is_guard=False)
    return violations


def _iter_windows_workflow_steps() -> list[tuple[str, str, str, str]]:
    """Return (workflow_name, job_id, step_name, run_script) for every Windows/PowerShell workflow step."""
    steps_out: list[tuple[str, str, str, str]] = []
    for rel in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
        wf = _load_yaml(rel)
        for job_id, job in wf.get("jobs", {}).items():
            runs_on = str(job.get("runs-on", "")).lower()
            matrix_os = [str(o).lower() for o in job.get("strategy", {}).get("matrix", {}).get("os", [])]
            win_capable = ("windows" in runs_on) or any("windows" in o for o in matrix_os)
            default_shell = str((job.get("defaults") or {}).get("run", {}).get("shell", "")).strip().lower()
            for step in job.get("steps", []):
                run_script = step.get("run")
                if not run_script:
                    continue
                shell = str(step.get("shell") or default_shell or "").strip().lower()
                step_if = str(step.get("if") or "").lower()
                if shell in ("pwsh", "powershell"):
                    is_pwsh = True
                elif not shell and win_capable:
                    is_pwsh = not (
                        "ubuntu" in step_if or "linux" in step_if or "!= 'windows" in step_if
                    )
                else:
                    is_pwsh = False
                if is_pwsh:
                    steps_out.append((rel, job_id, step.get("name", "<unnamed>"), run_script))
    return steps_out


def test_windows_workflow_steps_do_not_swallow_native_exit_codes() -> None:
    # Negative self-tests proving analyzer catches every swallowed-exit-code anti-pattern
    assert _find_unguarded_pwsh_native_calls("ruff check .\npytest .\n")
    assert _find_unguarded_pwsh_native_calls("python -m pip install a\npython -m pip install b\n")
    assert _find_unguarded_pwsh_native_calls(
        "powershell -File deploy.ps1\nif (-not (Test-Path x)) { throw 'missing' }\n"
    )
    assert _find_unguarded_pwsh_native_calls(
        "if ($exists) {\n  & gh release upload a\n  & gh release edit b\n}\n"
        "if ($LASTEXITCODE -ne 0) { throw 'fail' }\n"
    )
    assert _find_unguarded_pwsh_native_calls("ruff check .\nWrite-Host $LASTEXITCODE\npytest .\n")

    # Positive self-tests
    assert _find_unguarded_pwsh_native_calls("ruff check shared") == []
    assert (
        _find_unguarded_pwsh_native_calls(
            "ruff check .\nif ($LASTEXITCODE -ne 0) { throw 'ruff failed' }\npytest .\n"
            "if ($LASTEXITCODE -ne 0) { throw 'pytest failed' }\n"
        )
        == []
    )
    assert (
        _find_unguarded_pwsh_native_calls(
            "if ($exists) {\n  & gh release upload a\n"
            "  if ($LASTEXITCODE -ne 0) { throw 'upload failed' }\n"
            "  & gh release edit b\n}\n"
            "else {\n  & gh @createArgs\n}\n"
            "if ($LASTEXITCODE -ne 0) { throw 'publish failed' }\n"
        )
        == []
    )

    win_steps = _iter_windows_workflow_steps()
    assert win_steps, "Expected Windows/PowerShell workflow steps in ci.yml and release.yml"
    for wf_name, job_id, step_name, run_script in win_steps:
        violations = _find_unguarded_pwsh_native_calls(run_script)
        assert not violations, (
            f"Swallowed native exit code(s) in {wf_name} [{job_id} -> {step_name}]: {violations}"
        )


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh not installed")
def test_pwsh_ast_exit_code_guards_workflows_and_release_scripts(tmp_path: Path) -> None:
    import re

    # Structural workflow checks ensuring critical commands cannot mask each other
    ci = _load_yaml(".github/workflows/ci.yml")
    py_steps = ci["jobs"]["python-tests"]["steps"]
    multi_pip_steps = [
        s["name"]
        for s in py_steps
        if s.get("run", "").count("pip install") > 1 and "$LASTEXITCODE" not in s.get("run", "")
    ]
    assert not multi_pip_steps, f"ci.yml has unguarded multi-pip step(s): {multi_pip_steps}"

    rel = _load_yaml(".github/workflows/release.yml")
    verify_steps = rel["jobs"]["verify"]["steps"]
    for step in verify_steps:
        r = step.get("run", "")
        if "ruff check" in r and "pytest" in r:
            assert "$LASTEXITCODE" in r, "release.yml verify runs ruff and pytest together without $LASTEXITCODE"

    publish_steps = [
        s.get("run", "")
        for s in rel["jobs"]["build-and-publish"]["steps"]
        if "gh release upload" in s.get("run", "")
    ]
    assert len(publish_steps) == 1
    pub_run = publish_steps[0]
    upload_idx = pub_run.index("gh release upload")
    edit_idx = pub_run.index("gh release edit")
    assert "$LASTEXITCODE" in pub_run[upload_idx:edit_idx], (
        "release.yml must check $LASTEXITCODE after gh release upload before gh release edit"
    )

    smoke_steps = [
        s.get("run", "")
        for s in rel["jobs"]["build-and-publish"]["steps"]
        if "-File .\\deploy\\deploy.ps1" in s.get("run", "")
    ]
    assert len(smoke_steps) == 1
    smoke_run = smoke_steps[0]
    deploy_idx = smoke_run.index("deploy.ps1")
    next_stmt_window = smoke_run[deploy_idx : deploy_idx + 260]
    assert "$LASTEXITCODE" in next_stmt_window, (
        "release.yml smoke test must check $LASTEXITCODE right after deploy.ps1"
    )

    targets: list[dict[str, str | bool]] = []
    for wf_name, job_id, step_name, run_script in _iter_windows_workflow_steps():
        sanitized = re.sub(r"\$\{\{.*?\}\}", "GHA_EXPR", run_script, flags=re.DOTALL)
        targets.append(
            {
                "label": f"{wf_name}::{job_id}::{step_name}",
                "text": sanitized,
                "is_workflow": True,
            }
        )
    for rel_ps1 in ("tools/cut-release.ps1", "deploy/build-release.ps1"):
        targets.append(
            {
                "label": rel_ps1,
                "text": (REPO_ROOT / rel_ps1).read_text(encoding="utf-8"),
                "is_workflow": False,
            }
        )

    targets_json = tmp_path / "ast_targets.json"
    targets_json.write_text(json.dumps(targets), encoding="utf-8")

    auditor_ps1 = tmp_path / "audit_exit_codes.ps1"
    auditor_ps1.write_text(
        """
param([Parameter(Mandatory=$true)][string]$TargetsPath)
$ErrorActionPreference = "Stop"

$NativeTools = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
foreach ($t in @("python","python3","pip","pip3","ruff","pytest","npm","npx","node","powershell","pwsh","gh","git","bash","tar","robocopy","scp","ssh","cmd")) {
    [void]$NativeTools.Add($t)
}

function Test-NativeCommandAst {
    param([System.Management.Automation.Language.CommandAst]$CmdAst)
    if ($null -eq $CmdAst -or $CmdAst.CommandElements.Count -eq 0) { return $false }
    $firstEl = $CmdAst.CommandElements[0]
    if ($firstEl -is [System.Management.Automation.Language.ScriptBlockExpressionAst]) { return $false }
    $rawName = $CmdAst.GetCommandName()
    $isAmp = ($CmdAst.InvocationOperator -eq [System.Management.Automation.Language.TokenKind]::Ampersand)
    if ($rawName) {
        $norm = $rawName.Replace('\\', '/')
        $stem = [System.IO.Path]::GetFileNameWithoutExtension($norm)
        $ext = [System.IO.Path]::GetExtension($norm)
        if ($NativeTools.Contains($stem) -or ($ext -in @(".exe", ".ps1", ".cmd", ".bat"))) {
            return $true
        }
        return $false
    }
    if ($isAmp) {
        # Dynamic invocation such as & $pyExe or & $npmCmd.Source or & $StagedPythonExe
        return $true
    }
    return $false
}

function Test-StmtInvokesNative {
    param([System.Management.Automation.Language.StatementAst]$Stmt)
    if ($Stmt -is [System.Management.Automation.Language.IfStatementAst] -or
        $Stmt -is [System.Management.Automation.Language.TryStatementAst] -or
        $Stmt -is [System.Management.Automation.Language.LoopStatementAst] -or
        $Stmt -is [System.Management.Automation.Language.FunctionDefinitionAst]) {
        return $false
    }
    $cmds = $Stmt.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] }, $false)
    foreach ($c in $cmds) {
        if (Test-NativeCommandAst $c) { return $true }
    }
    return $false
}

function Test-AstMentionsVar {
    param([System.Management.Automation.Language.Ast]$Node, [string]$VarName)
    if ($null -eq $Node) { return $false }
    $vars = $Node.FindAll({ param($n) $n -is [System.Management.Automation.Language.VariableExpressionAst] }, $true)
    foreach ($v in $vars) {
        if ($v.VariablePath.UserPath -ieq $VarName) { return $true }
    }
    return $false
}

function Test-IsExitCodeGuardStmt {
    param(
        [object[]]$Stmts,
        [int]$NextIdx
    )
    if ($NextIdx -ge $Stmts.Count) { return $false }
    $nxt = $Stmts[$NextIdx]
    if ($nxt -is [System.Management.Automation.Language.IfStatementAst]) {
        if ($nxt.Clauses.Count -gt 0 -and (Test-AstMentionsVar $nxt.Clauses[0].Item1 "LASTEXITCODE")) {
            return $true
        }
    }
    if ($nxt -is [System.Management.Automation.Language.ExitStatementAst]) {
        if (Test-AstMentionsVar $nxt.Pipeline "LASTEXITCODE") { return $true }
    }
    if ($nxt -is [System.Management.Automation.Language.AssignmentStatementAst]) {
        if (Test-AstMentionsVar $nxt.Right "LASTEXITCODE") {
            if ($nxt.Left -is [System.Management.Automation.Language.VariableExpressionAst]) {
                $captured = $nxt.Left.VariablePath.UserPath
                if (($NextIdx + 1) -lt $Stmts.Count) {
                    $after = $Stmts[$NextIdx + 1]
                    if ($after -is [System.Management.Automation.Language.IfStatementAst] -and $after.Clauses.Count -gt 0) {
                        if (Test-AstMentionsVar $after.Clauses[0].Item1 $captured) { return $true }
                    }
                }
            }
        }
    }
    return $false
}

function Find-UnguardedInStatements {
    param(
        [object[]]$Stmts,
        [bool]$IsTopWorkflowBlock,
        [bool]$NextSiblingIsGuard
    )
    $bad = @()
    if ($null -eq $Stmts -or $Stmts.Count -eq 0) { return $bad }
    if ($IsTopWorkflowBlock -and $Stmts.Count -eq 1 -and (Test-StmtInvokesNative $Stmts[0])) {
        return $bad
    }
    for ($i = 0; $i -lt $Stmts.Count; $i++) {
        $stmt = $Stmts[$i]
        $guardAfter = Test-IsExitCodeGuardStmt -Stmts $Stmts -NextIdx ($i + 1)
        $atTail = ($i -eq ($Stmts.Count - 1))
        if (Test-StmtInvokesNative $stmt) {
            if (-not $guardAfter -and -not ($atTail -and $NextSiblingIsGuard)) {
                $bad += "Line $($stmt.Extent.StartLineNumber): $($stmt.Extent.Text.Trim())"
            }
        }
        elseif ($stmt -is [System.Management.Automation.Language.FunctionDefinitionAst]) {
            if ($stmt.Body.EndBlock) {
                $bad += Find-UnguardedInStatements -Stmts @($stmt.Body.EndBlock.Statements) -IsTopWorkflowBlock $false -NextSiblingIsGuard $false
            }
        }
        elseif ($stmt -is [System.Management.Automation.Language.IfStatementAst]) {
            foreach ($clause in $stmt.Clauses) {
                $bad += Find-UnguardedInStatements -Stmts @($clause.Item2.Statements) -IsTopWorkflowBlock $false -NextSiblingIsGuard $guardAfter
            }
            if ($stmt.ElseClause) {
                $bad += Find-UnguardedInStatements -Stmts @($stmt.ElseClause.Statements) -IsTopWorkflowBlock $false -NextSiblingIsGuard $guardAfter
            }
        }
        elseif ($stmt -is [System.Management.Automation.Language.TryStatementAst]) {
            $bad += Find-UnguardedInStatements -Stmts @($stmt.Body.Statements) -IsTopWorkflowBlock $false -NextSiblingIsGuard $false
            foreach ($cc in $stmt.CatchClauses) {
                $bad += Find-UnguardedInStatements -Stmts @($cc.Body.Statements) -IsTopWorkflowBlock $false -NextSiblingIsGuard $false
            }
            if ($stmt.Finally) {
                $bad += Find-UnguardedInStatements -Stmts @($stmt.Finally.Statements) -IsTopWorkflowBlock $false -NextSiblingIsGuard $false
            }
        }
        elseif ($stmt -is [System.Management.Automation.Language.LoopStatementAst]) {
            $bad += Find-UnguardedInStatements -Stmts @($stmt.Body.Statements) -IsTopWorkflowBlock $false -NextSiblingIsGuard $false
        }
    }
    return $bad
}

$items = Get-Content -Path $TargetsPath -Raw | ConvertFrom-Json
$failures = @()
foreach ($item in $items) {
    $tokens = $null
    $errs = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseInput($item.text, [ref]$tokens, [ref]$errs)
    if ($errs -and $errs.Count -gt 0) {
        $failures += "$($item.label): parse error line $($errs[0].Extent.StartLineNumber): $($errs[0].Message)"
        continue
    }
    $topStmts = if ($ast.EndBlock) { @($ast.EndBlock.Statements) } else { @() }
    $unguarded = @(Find-UnguardedInStatements -Stmts $topStmts -IsTopWorkflowBlock ([bool]$item.is_workflow) -NextSiblingIsGuard $false)
    foreach ($u in $unguarded) {
        $failures += "$($item.label) -> $u"
    }
}
if ($failures.Count -gt 0) {
    Write-Error ($failures -join "`n")
    exit 1
}
Write-Output "AST_GUARDS_OK"
""",
        encoding="utf-8",
    )

    neg_json = tmp_path / "neg_targets.json"
    neg_json.write_text(
        json.dumps(
            [
                {
                    "label": "neg_ruff_pytest",
                    "text": "ruff check .\npytest .\n",
                    "is_workflow": True,
                },
                {
                    "label": "neg_decoy_write_host",
                    "text": "ruff check .\nWrite-Host $LASTEXITCODE\npytest .\n",
                    "is_workflow": True,
                },
            ]
        ),
        encoding="utf-8",
    )
    neg_proc = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(auditor_ps1), "-TargetsPath", str(neg_json)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert neg_proc.returncode != 0
    assert "neg_ruff_pytest" in neg_proc.stderr and "neg_decoy_write_host" in neg_proc.stderr

    proc = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(auditor_ps1), "-TargetsPath", str(targets_json)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"pwsh AST exit-code audit failed:\n{proc.stdout}\n{proc.stderr}"
    assert "AST_GUARDS_OK" in proc.stdout
