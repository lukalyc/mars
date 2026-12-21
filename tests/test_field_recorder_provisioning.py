"""Tests for FieldRecorder provisioning, centralized installer wiring, and OTA smoke harness."""

from __future__ import annotations

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_field_recorder_winsw_xml() -> None:
    xml_path = REPO_ROOT / "deploy" / "winsw" / "Team118-FieldRecorder.xml"
    assert xml_path.is_file()
    root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
    assert root.findtext("id") == "Team118-FieldRecorder"
    assert root.findtext("executable") == r"C:\Team118\current\bin\node.exe"
    assert root.findtext("arguments") == r"C:\Team118\current\field-recorder\recorder.mjs"
    assert root.findtext("workingdirectory") == r"C:\Team118\current\field-recorder"
    env_map = {el.attrib["name"]: el.attrib["value"] for el in root.findall("env")}
    assert env_map["RECORDER_CONFIG"] == r"C:\ProgramData\Team118\field-recorder-config.json"
    assert env_map["RECORDER_DATA"] == r"C:\FRC_FieldFootage"
    assert env_map["RECORDER_PORT"] == "1185"


def test_field_recorder_wired_into_installer_and_lifecycle_scripts() -> None:
    for rel in (
        "install.ps1",
        "deploy/deploy.ps1",
        "deploy/update.ps1",
        "deploy/verify-node.ps1",
        "deploy/uninstall.ps1",
        "deploy/provision-field-recorder-win11.ps1",
    ):
        path = REPO_ROOT / rel
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM in {rel}"
        assert all(b <= 127 for b in raw), f"Non-ASCII byte in {rel}"
        text = raw.decode("ascii")
        assert "FieldRecorder" in text, f"Missing FieldRecorder in {rel}"
        if rel != "deploy/update.ps1":
            assert "Team118-FieldRecorder" in text, f"Missing Team118-FieldRecorder in {rel}"

    deploy_text = (REPO_ROOT / "deploy" / "deploy.ps1").read_text(encoding="ascii")
    assert 'if ($Role -ne "FieldRecorder")' in deploy_text

    prov_text = (REPO_ROOT / "deploy" / "provision-field-recorder-win11.ps1").read_text(encoding="ascii")
    assert r"C:\FRC_FieldFootage" in prov_text
    assert "48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0" in prov_text  # USB selective suspend disabled
    assert "5ca83367-6e45-459f-a27b-476b1d01c936 0" in prov_text  # Lid Do Nothing
    assert "UTF8Encoding($false)" in prov_text


def test_start_recorder_cmd_prefers_bundled_node() -> None:
    cmd_text = (REPO_ROOT / "field-recorder" / "Start-Recorder.cmd").read_text(encoding="utf-8")
    assert r"%~dp0..\bin\node.exe" in cmd_text


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh not installed")
def test_installer_ota_smoke_harness_passes() -> None:
    smoke = REPO_ROOT / "tools" / "test-installer-ota-smoke.ps1"
    proc = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(smoke)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"OTA smoke harness failed:\n{proc.stdout}\n{proc.stderr}"
    assert "All non-destructive installer & OTA smoke checks passed!" in proc.stdout
