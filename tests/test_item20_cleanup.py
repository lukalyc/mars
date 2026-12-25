"""Regression tests for Item 20: version alignment, example configs, Linux provisioning, and doc/script cleanup."""

from __future__ import annotations

import inspect
import json
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import cart_hub
import debrief_agent
import pit_agent
import pytest
import yaml
from cart_hub.config import CartConfig
from debrief_agent.config import DebriefConfig
from frc_match_core import MatchManifest, decide_file_bundle, parse_wpilog_filename
from frc_match_core.config import Team118Defaults
from pit_agent.config import PitConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_package_and_script_versions_are_aligned() -> None:
    expected = tomllib.loads((REPO_ROOT / "shared/pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["version"]
    assert expected != "0.1.0"
    for rel in (
        "cart-hub/backend/pyproject.toml",
        "pit-agent/pyproject.toml",
        "debrief-agent/pyproject.toml",
    ):
        data = tomllib.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert data["project"]["version"] == expected, rel

    for rel in (
        "cart-hub/frontend/package.json",
        "pit-agent/dashboard/package.json",
        "debrief-agent/player/package.json",
        "field-recorder/package.json",
        "web-portal/package.json",
    ):
        data = json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert data["version"] == expected, rel

    assert cart_hub.__version__ == expected
    assert pit_agent.__version__ == expected
    assert debrief_agent.__version__ == expected

    build_ps1 = (REPO_ROOT / "deploy/build-release.ps1").read_text(encoding="utf-8")
    assert f'[string]$Version = "{expected}"' in build_ps1


def test_shared_defaults_and_example_configs_validate() -> None:
    defaults = Team118Defaults()
    assert defaults.cart_robot_ip == "10.1.18.250"
    assert defaults.pit_pc_ip == "10.1.18.240"

    cart_raw = yaml.safe_load((REPO_ROOT / "cart-hub/backend/config.example.yaml").read_text(encoding="utf-8"))
    cart_cfg = CartConfig.model_validate(cart_raw)
    assert cart_cfg.cart_robot_ip == "10.1.18.250"
    assert cart_cfg.auto_pull_non_fms_logs is True
    assert cart_cfg.auto_pull_hoot_logs is True
    assert cart_cfg.ffmpeg_enabled is True
    assert "/U/ctre-logs" in cart_cfg.roborio_log_paths
    assert "/media/sda1/ctre-logs" in cart_cfg.roborio_log_paths
    assert "/home/lvuser/ctre-logs" in cart_cfg.roborio_log_paths
    assert cart_cfg.allowed_hosts == []
    assert cart_cfg.control_allowed_ips == []
    assert cart_cfg.pairing_token == ""

    pit_raw = yaml.safe_load((REPO_ROOT / "pit-agent/config.example.yaml").read_text(encoding="utf-8"))
    pit_cfg = PitConfig.model_validate(pit_raw)
    assert pit_cfg.tba_enabled is False
    assert pit_cfg.ffmpeg_enabled is False
    assert pit_cfg.scan_system_drives is True
    assert pit_cfg.allowed_hosts == []
    assert pit_cfg.allowed_cart_hosts == []
    assert pit_cfg.pairing_token == ""

    debrief_raw = yaml.safe_load((REPO_ROOT / "debrief-agent/config.example.yaml").read_text(encoding="utf-8"))
    debrief_cfg = DebriefConfig.model_validate(debrief_raw)
    assert debrief_cfg.include_test_runs is False
    assert debrief_cfg.auto_open_on_disconnect is True
    assert debrief_cfg.player_host == "127.0.0.1"
    assert debrief_cfg.player_port == 8095
    assert debrief_cfg.debrief_ip == "10.1.18.245"


def test_ubuntu_provisioning_units_and_environment_yml() -> None:
    install_sh = (REPO_ROOT / "cart-hub/system/install-ubuntu.sh").read_text(encoding="utf-8")
    assert "ffmpeg" in install_sh
    assert "/opt/mars/.venv" in install_sh
    assert "CARTHUB_UID" in install_sh
    assert "su - carthub" not in install_sh

    if sys.platform != "win32" and shutil.which("bash"):
        res = subprocess.run(
            ["bash", "-n", str(REPO_ROOT / "cart-hub/system/install-ubuntu.sh")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr

    backend_unit = (REPO_ROOT / "cart-hub/system/systemd/carthub-backend.service").read_text(encoding="utf-8")
    assert "miniconda3" not in backend_unit
    assert "ExecStart=/opt/mars/.venv/bin/python -m cart_hub.app --config /etc/carthub/config.yaml" in backend_unit

    kiosk_unit = (REPO_ROOT / "cart-hub/system/systemd/carthub-kiosk.service").read_text(encoding="utf-8")
    assert "XDG_RUNTIME_DIR=/run/user/%U" in kiosk_unit
    assert "http://127.0.0.1:8080" in kiosk_unit

    netplan_text = (REPO_ROOT / "cart-hub/system/netplan/99-team118-carthub.yaml").read_text(encoding="utf-8")
    assert "en*" not in netplan_text
    netplan = yaml.safe_load(netplan_text)
    eths = netplan["network"]["ethernets"]
    assert list(eths.keys()) == ["eth-cart"]
    match_name = str(eths["eth-cart"]["match"]["name"])
    assert match_name and "*" not in match_name and "?" not in match_name
    assert "10.1.18.250/24" in eths["eth-cart"]["addresses"]

    env_yml = yaml.safe_load((REPO_ROOT / "environment.yml").read_text(encoding="utf-8"))
    pip_deps = next(item["pip"] for item in env_yml["dependencies"] if isinstance(item, dict) and "pip" in item)
    assert any(dep.startswith("cryptography") for dep in pip_deps)
    assert not any("pydantic-settings" in str(dep).lower() for dep in pip_deps)

    shared_toml = tomllib.loads((REPO_ROOT / "shared/pyproject.toml").read_text(encoding="utf-8"))
    shared_deps = shared_toml["project"]["dependencies"]
    assert any(dep.startswith("cryptography") for dep in shared_deps)
    assert not any("pydantic-settings" in dep.lower() for dep in shared_deps)


def test_no_stale_personal_paths_dead_upload_urls_or_wrong_cart_ip() -> None:
    targets: list[Path] = [
        REPO_ROOT / "README.md",
        *sorted((REPO_ROOT / "docs").glob("*.md")),
        *sorted((REPO_ROOT / "mock-test").rglob("*")),
        *sorted((REPO_ROOT / "tools").rglob("*.py")),
        *sorted((REPO_ROOT / "tools").rglob("*.ps1")),
        *sorted((REPO_ROOT / "cart-hub/system").rglob("*")),
        *sorted((REPO_ROOT / "pit-agent/windows").rglob("*")),
        *sorted((REPO_ROOT / "shared/frc_match_core").rglob("*.py")),
    ]
    for path in targets:
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        if rel != "tools/test-lan-policy.ps1":
            assert "10.1.18.50" not in text, f"Stale .50 Cart IP in {rel}"
        assert "lryam" not in text, f"Personal user path in {rel}"
        assert ":8080/upload" not in text, f"Nonexistent :8080/upload route in {rel}"


def test_legacy_pit_installer_preserves_install_hint_and_loopback() -> None:
    ps1 = (REPO_ROOT / "pit-agent/windows/install-pit-agent.ps1").read_text(encoding="utf-8")
    assert "install.ps1" in ps1
    assert "http://127.0.0.1:8090" in ps1
    assert "http://localhost:8090" not in ps1
    assert "--no-deps" not in ps1
    assert ".Trim()" in ps1
    assert not re.search(r'TargetPath\s*=\s*["\']?https?://', ps1, re.IGNORECASE)
    assert "TargetPath = $DashboardUrl" not in ps1
    assert "--app=$DashboardUrl" in ps1 or "--app=http://127.0.0.1:8090" in ps1
    assert "[InternetShortcut]" in ps1
    assert "URL=$DashboardUrl" in ps1 or "URL=http://127.0.0.1:8090" in ps1
    assert "Gyan.FFmpeg" not in ps1
    assert not re.search(r'Write-Warning\s+["\'][^"\']*ffmpeg', ps1, re.IGNORECASE)
    if shutil.which("pwsh"):
        proc = subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-Command",
                (
                    "$e=$null;$t=$null;"
                    f"[System.Management.Automation.Language.Parser]::ParseFile('{(REPO_ROOT / 'pit-agent/windows/install-pit-agent.ps1').as_posix()}',[ref]$t,[ref]$e)|Out-Null;"
                    "if($e.Count){throw $e[0].Message}"
                ),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh not installed")
def test_all_repo_ps1_pass_pwsh_ast_parse() -> None:
    proc = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-Command",
            (
                "$e=$null;$t=$null;"
                "Get-ChildItem -Recurse -Filter *.ps1 | "
                "? { $_.FullName -notmatch 'node_modules|\\.venv|\\.build-cache' } | "
                "% { [System.Management.Automation.Language.Parser]::ParseFile($_.FullName,[ref]$t,[ref]$e)|Out-Null; "
                "if($e.Count){ throw \"$($_.FullName): $($e[0].Message)\" } }"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_matcher_no_duplicate_non_fms_branch_and_routing() -> None:
    src = inspect.getsource(decide_file_bundle)
    assert src.count("not parsed_wpilog.is_fms") == 1
    assert src.count('reason="Non-FMS robot log"') == 1
    assert src.index("not parsed_wpilog.is_fms") < src.index("is_plausible_capture_time")
    assert "not parsed_wpilog.is_fms" not in src.split("_match_against_anchors", 1)[1]

    parsed = parse_wpilog_filename("FRC_20260320_140215.wpilog")
    assert parsed is not None and not parsed.is_fms
    dec_new = decide_file_bundle(
        category="robot_log",
        filename="FRC_20260320_140215.wpilog",
        captured_at=datetime(1970, 1, 1, tzinfo=timezone.utc),
        capture_source="wpilog_filename",
        manifests=[],
        active_event_code="TXMAN",
        season_year=2026,
        parsed_wpilog=parsed,
        now=parsed.started_at_utc,
    )
    assert dec_new.target_kind == "test"
    assert dec_new.event_code == "UNMATCHED"
    assert dec_new.reason == "Non-FMS robot log"

    existing_test = MatchManifest(
        bundle_id="2026_TXMAN_Test_20260320_140100",
        event_code="TXMAN",
        season_year=2026,
        display_name="Test 03-20 14:01",
        event_dir="2026_TXMAN",
        match_dir="Test_20260320_140100",
        bundle_kind="test",
        drive_approval="local_only",
        created_at=datetime(2026, 3, 20, 14, 1, 0, tzinfo=timezone.utc),
        updated_at=datetime(2026, 3, 20, 14, 1, 0, tzinfo=timezone.utc),
    )
    dec_grouped = decide_file_bundle(
        category="robot_log",
        filename="FRC_20260320_140215.wpilog",
        captured_at=datetime(1970, 1, 1, tzinfo=timezone.utc),
        capture_source="wpilog_filename",
        manifests=[existing_test],
        active_event_code="TXMAN",
        season_year=2026,
        parsed_wpilog=parsed,
        now=parsed.started_at_utc,
    )
    assert dec_grouped.target_kind == "test"
    assert dec_grouped.bundle_id == existing_test.bundle_id
    assert dec_grouped.reason == "Grouped with test run"


def test_docs_and_readme_item20_accuracy() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "The interactive wizard verifies the SHA-256 checksum and Ed25519 signature," not in readme
    assert "64-byte" in readme and ".sha256" in readme
    assert "--no-deps" not in readme
    assert (REPO_ROOT / "LICENSE").read_text(encoding="utf-8").startswith("BSD 3-Clause License")
    assert "[BSD 3-Clause](LICENSE)" in readme

    doc01 = (REPO_ROOT / "docs/01-workflow-overview.md").read_text(encoding="utf-8")
    assert "Cloudflare Pages + Workers" not in doc01
    assert "Cloudflare Pages + Functions" in doc01

    doc02 = (REPO_ROOT / "docs/02-architecture-and-networking.md").read_text(encoding="utf-8")
    assert "No Router/DHCP" not in doc02
    assert "(state.db)" not in doc02 and "`state.db`" not in doc02
    assert "cart_state.db" in doc02 and "pit_state.db" in doc02

    doc03 = (REPO_ROOT / "docs/03-tech-stack.md").read_text(encoding="utf-8")
    assert "Cloudflare Pages + Workers" not in doc03
    assert "Cloudflare Pages + Functions" in doc03

    doc06 = (REPO_ROOT / "docs/06-testing-and-deployment.md").read_text(encoding="utf-8")
    one_liner_lines = [line for line in doc06.splitlines() if "team118-install.ps1" in line]
    assert len(one_liner_lines) == 1
    assert "Remove-Item $p -ErrorAction SilentlyContinue" in one_liner_lines[0]
    assert "if (Test-Path $p)" in one_liner_lines[0]
    assert "64-byte" in doc06 and "Ed25519" in doc06

    doc07 = (REPO_ROOT / "docs/07-cart-hardware-and-bom.md").read_text(encoding="utf-8")
    assert "No Router/DHCP" not in doc07
    assert "(Local Only)" not in doc07
    assert 'PIT1 -.->|"Wi-Fi / Cellular (Auto-Sync)"|' not in doc07
    assert "Shared Wired Uplink" in doc07
    assert r"C:\Team118\current\bin" in doc07

    doc08 = (REPO_ROOT / "docs/08-operator-quick-reference.md").read_text(encoding="utf-8")
    assert "stays in the bundle for CTRE Tuner X" not in doc08
    assert "CTRE `.hoot` logs open directly in Desktop AdvantageScope" in doc08
    assert "**Set Match**" not in doc08 and "**Save match**" in doc08


def test_dynamic_fastapi_versions_and_dead_state_helper_removed(tmp_path: Path) -> None:
    from cart_hub.app import create_app as create_cart_app
    from cart_hub.state import CartRuntimeState
    from pit_agent.app import create_app as create_pit_app

    assert not hasattr(CartRuntimeState, "resolve_bundle_for_fms_log")

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        limelights=[],
        shuttle_mount_paths=[],
    )
    cart_app = create_cart_app(cart_cfg, start_workers=False)
    assert cart_app.version == cart_app.state.controller.state.app_version
    assert cart_app.version != "0.1.0"

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        scan_system_drives=False,
    )
    pit_app = create_pit_app(pit_cfg, start_workers=False)
    assert pit_app.version == pit_app.state.controller.updater.pit_version
    assert pit_app.version != "0.1.0"
