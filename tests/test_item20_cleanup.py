"""Regression tests for Item 20: version alignment, example configs, Linux provisioning, and doc/script cleanup."""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import cart_hub
import pit_agent
import pytest
import yaml
from cart_hub.config import CartConfig
from frc_match_core.config import Team118Defaults
from pit_agent.config import PitConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_package_and_script_versions_are_aligned_to_120() -> None:
    expected = "1.2.0"
    for rel in (
        "shared/pyproject.toml",
        "cart-hub/backend/pyproject.toml",
        "pit-agent/pyproject.toml",
    ):
        data = tomllib.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert data["project"]["version"] == expected, rel

    for rel in (
        "cart-hub/frontend/package.json",
        "pit-agent/dashboard/package.json",
    ):
        data = json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert data["version"] == expected, rel

    assert cart_hub.__version__ == expected
    assert pit_agent.__version__ == expected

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

    pit_raw = yaml.safe_load((REPO_ROOT / "pit-agent/config.example.yaml").read_text(encoding="utf-8"))
    pit_cfg = PitConfig.model_validate(pit_raw)
    assert pit_cfg.tba_enabled is False
    assert pit_cfg.ffmpeg_enabled is False
    assert pit_cfg.scan_system_drives is True


def test_ubuntu_provisioning_units_and_environment_yml() -> None:
    install_sh = (REPO_ROOT / "cart-hub/system/install-ubuntu.sh").read_text(encoding="utf-8")
    assert "ffmpeg" in install_sh
    assert "/opt/mars/.venv" in install_sh
    assert "CARTHUB_UID" in install_sh
    assert "su - carthub" not in install_sh

    if shutil.which("bash"):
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

    netplan = yaml.safe_load(
        (REPO_ROOT / "cart-hub/system/netplan/99-team118-carthub.yaml").read_text(encoding="utf-8")
    )
    eths = netplan["network"]["ethernets"]
    assert list(eths.keys()) == ["eth-cart"]
    assert "10.1.18.250/24" in eths["eth-cart"]["addresses"]

    env_yml = yaml.safe_load((REPO_ROOT / "environment.yml").read_text(encoding="utf-8"))
    pip_deps = next(item["pip"] for item in env_yml["dependencies"] if isinstance(item, dict) and "pip" in item)
    assert any(dep.startswith("cryptography") for dep in pip_deps)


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
