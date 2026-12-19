"""Regression tests for Item 13: LocalSystem rclone.conf, BOM-safe shuttle reads, and UTF-8 no-BOM PS1 scripts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from frc_match_core import BundleStore, TransferLedger
from pit_agent import cloud_uploader as cloud_uploader_mod
from pit_agent.cloud_uploader import CloudUploadWorker
from pit_agent.config import PitConfig
from pit_agent.sync_engine import PitLiveStatus, PitSyncEngine

REPO_ROOT = Path(__file__).resolve().parents[1]
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".pytest_cache"}


def _iter_repo_ps1() -> list[Path]:
    result: list[Path] = []
    for p in REPO_ROOT.rglob("*.ps1"):
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        result.append(p)
    return sorted(result)


def test_pit_shuttle_reads_utf8_bom_files(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    shuttle = tmp_path / "shuttle"
    shuttle.mkdir()

    marker_payload = {
        "schema_version": 1,
        "label": "FRC_SHUTTLE",
        "team_number": 118,
        "shuttle_id": "shuttle-test-1",
    }
    marker_bytes = b"\xef\xbb\xbf" + json.dumps(marker_payload).encode("utf-8")
    (shuttle / ".frc-shuttle.json").write_bytes(marker_bytes)

    cfg = PitConfig(archive_root=str(archive), data_dir=str(tmp_path / "data"), rclone_enabled=False)
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "pit.db")
    engine = PitSyncEngine(config=cfg, store=store, ledger=ledger, status=PitLiveStatus())

    marker = engine.validate_shuttle_marker(shuttle)
    assert marker is not None
    assert marker.label == "FRC_SHUTTLE"
    assert marker.team_number == 118

    event_path = shuttle / ".frc-event.json"
    event_payload = {"event_code": "2026txhou", "year": 2026}
    event_path.write_bytes(b"\xef\xbb\xbf" + json.dumps(event_payload).encode("utf-8"))
    assert engine._write_json_if_changed(event_path, event_payload) is False


@pytest.mark.asyncio
async def test_rclone_config_resolution_and_subproc_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    local_file = tmp_path / "sample.wpilog"
    local_file.write_bytes(b"wpilog-data")

    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "pit.db")
    await ledger.init()
    try:
        explicit_cfg = str(tmp_path / "explicit-rclone.conf")
        env_cfg = str(tmp_path / "env-rclone.conf")
        monkeypatch.setenv("RCLONE_CONFIG", env_cfg)

        uploader_explicit = CloudUploadWorker(
            config=PitConfig(
                archive_root=str(archive),
                data_dir=str(tmp_path / "data"),
                rclone_config_file=explicit_cfg,
            ),
            store=store,
            ledger=ledger,
            status=PitLiveStatus(),
        )
        assert uploader_explicit._resolve_rclone_config_args() == ["--config", explicit_cfg]

        uploader_env = CloudUploadWorker(
            config=PitConfig(
                archive_root=str(archive),
                data_dir=str(tmp_path / "data"),
            ),
            store=store,
            ledger=ledger,
            status=PitLiveStatus(),
        )
        assert uploader_env._resolve_rclone_config_args() == ["--config", env_cfg]

        # When neither explicit nor RCLONE_CONFIG env is set, Windows falls back to ProgramData\Team118\rclone.conf
        monkeypatch.delenv("RCLONE_CONFIG", raising=False)
        progdata = tmp_path / "ProgramData"
        default_win_cfg = progdata / "Team118" / "rclone.conf"
        default_win_cfg.parent.mkdir(parents=True)
        default_win_cfg.write_text("[team118-gdrive]\ntype = drive\n", encoding="utf-8")
        monkeypatch.setenv("ProgramData", str(progdata))
        monkeypatch.setattr(cloud_uploader_mod.os, "name", "nt")
        assert uploader_env._resolve_rclone_config_args() == ["--config", str(default_win_cfg)]
        assert uploader_env.resolved_rclone_config_path() == str(default_win_cfg)

        # Verify subprocess invocations for both copyto and delete pass --config before "--"
        recorded_cmds: list[tuple[str, ...]] = []

        class FakeProc:
            returncode = 0
            stderr = None

            async def wait(self) -> int:
                return 0

            async def communicate(self) -> tuple[bytes, bytes]:
                return (b"", b"")

        async def fake_create_subprocess_exec(*args: object, **kwargs: object) -> FakeProc:
            recorded_cmds.append(tuple(str(a) for a in args))
            return FakeProc()

        monkeypatch.setattr(cloud_uploader_mod.shutil, "which", lambda _exe: "/usr/bin/rclone")
        monkeypatch.setattr(
            cloud_uploader_mod.asyncio, "create_subprocess_exec", fake_create_subprocess_exec
        )

        await uploader_explicit._run_rclone_copyto(local_file, "team118-gdrive:FRC_MatchData/test.wpilog")
        await uploader_explicit._run_rclone_delete("team118-gdrive:FRC_MatchData/test.wpilog", is_dir=False)

        assert len(recorded_cmds) == 2
        for cmd in recorded_cmds:
            assert "--config" in cmd
            cfg_idx = cmd.index("--config")
            sep_idx = cmd.index("--")
            assert cmd[cfg_idx + 1] == explicit_cfg
            assert cfg_idx < sep_idx
    finally:
        await ledger.close()


def test_all_ps1_scripts_no_bom_no_emdash_no_ps51_utf8_bom_writes() -> None:
    ps1_files = _iter_repo_ps1()
    assert ps1_files, "Expected PowerShell scripts in repository"
    for ps1 in ps1_files:
        raw = ps1.read_bytes()
        rel = ps1.relative_to(REPO_ROOT)
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{rel} has a UTF-8 BOM"
        text = raw.decode("utf-8")
        non_ascii = [(i + 1, ch) for i, line in enumerate(text.splitlines()) for ch in line if ord(ch) > 127]
        assert not non_ascii, f"{rel} contains non-ASCII characters (breaks PS 5.1): {non_ascii[:5]}"
        bad_enc = [
            i + 1
            for i, line in enumerate(text.splitlines())
            if re.search(r"-Encoding\s+[\"']?UTF8\b", line, re.IGNORECASE)
        ]
        assert not bad_enc, f"{rel} uses PS 5.1 BOM-writing '-Encoding UTF8' at lines {bad_enc}"


def test_winsw_xml_and_rclone_docs_pin_programdata_rclone_conf() -> None:
    xml = (REPO_ROOT / "deploy/winsw/Team118-PitAgent.xml").read_text(encoding="utf-8")
    assert '<env name="RCLONE_CONFIG" value="C:\\ProgramData\\Team118\\rclone.conf" />' in xml

    prov = (REPO_ROOT / "deploy/provision-pit-win11.ps1").read_text(encoding="utf-8")
    assert 'RCLONE_CONFIG = "$DataRoot\\rclone.conf"' in prov

    doc = (REPO_ROOT / "pit-agent/windows/rclone-shared-drive-setup.md").read_text(encoding="utf-8")
    assert "pit-agent.yaml" not in doc
    assert "pit-config.yaml" in doc
    assert '--config "C:\\ProgramData\\Team118\\rclone.conf"' in doc

    verify = (REPO_ROOT / "deploy/verify-node.ps1").read_text(encoding="utf-8")
    assert '"--config"' in verify
    assert "rclone_config_file" in verify


def test_pit_provisioner_migrates_legacy_rclone_conf_and_installer_prompts() -> None:
    prov = (REPO_ROOT / "deploy/provision-pit-win11.ps1").read_text(encoding="utf-8")
    assert "function Test-RcloneConfigHasSection" in prov
    assert "function Find-LegacyRcloneConfig" in prov
    assert r"C:\Windows\System32\config\systemprofile\AppData\Roaming\rclone\rclone.conf" in prov
    assert r"C:\Windows\System32\config\systemprofile\.config\rclone\rclone.conf" in prov
    assert 'if (-not (Test-RcloneConfigHasSection -Path $rcloneCfgDst -Section ""))' in prov
    assert "Copy-Item -Path $legacyRcloneCfg -Destination $rcloneCfgDst -Force" in prov
    assert "rclone_config_file" in prov
    assert "local:" in prov
    assert "ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8)" in prov

    inst = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "will migrate to $machineRcloneCfg during setup" in inst
    assert "Run 'rclone config' now?" in inst
    assert "& $resolvedRclone config --config $machineRcloneCfg" in inst
    assert r"C:\Windows\System32\config\systemprofile\AppData\Roaming\rclone\rclone.conf" in inst
    assert r"C:\Windows\System32\config\systemprofile\.config\rclone\rclone.conf" in inst
