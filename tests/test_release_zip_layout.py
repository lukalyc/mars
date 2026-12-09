"""Regression tests for release-archive entry separators.

A release zip may store entry names with ``\\`` separators when it is produced by .NET
Framework's ``ZipFile::CreateFromDirectory`` — this is exactly how the published v1.1.0
asset was built, and that asset stays published forever. ``/`` is the only conformant
separator, so every consumer must tolerate both. These tests pin that behaviour for the
OTA updater and for the zip-slip guard on extraction.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pytest
from frc_match_core import updater as updater_mod

STUB_DEPLOY = "Write-Host 'stub deploy'\n"


def _force_backslash_entry_names(path: Path, names: list[str]) -> None:
    """Rewrite entry-name bytes in place so the archive really stores ``\\`` separators.

    ``zipfile`` normalizes separators on write *and* read (CPython 3.12+), so an archive
    built through the API can never represent the v1.1.0 layout. Patching the raw bytes of
    the local header and central directory does; both forms have the same length, so no
    offsets need fixing up.
    """
    raw = path.read_bytes()
    for name in names:
        if "/" not in name:
            continue
        raw = raw.replace(name.encode("utf-8"), name.replace("/", "\\").encode("utf-8"))
    path.write_bytes(raw)


def _write_zip(path: Path, members: dict[str, str], *, windows_separators: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    if windows_separators:
        _force_backslash_entry_names(path, list(members))
    return path


@pytest.mark.parametrize("windows_separators", [False, True])
def test_ota_deploy_extracts_deploy_scripts_from_either_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_separators: bool
) -> None:
    """v1.1.0 ships ``deploy\\deploy.ps1``; conformant archives ship ``deploy/deploy.ps1``."""
    pkg = _write_zip(
        tmp_path / "pkg" / "team118-mars-1.1.0.zip",
        {
            "deploy/deploy.ps1": STUB_DEPLOY,
            "deploy/provision-pit-win11.ps1": "# stub provision\n",
            "release-manifest.json": '{"version": "1.1.0"}',
        },
        windows_separators=windows_separators,
    )

    launched: list[Any] = []
    monkeypatch.setattr(updater_mod.platform, "system", lambda: "Windows")
    monkeypatch.setattr(updater_mod.subprocess, "Popen", lambda *a, **k: launched.append(a))

    updater_mod.launch_detached_deploy(
        role="Pit",
        package_path=pkg,
        expected_sha256=None,
        install_root=tmp_path / "inst",
        data_root=tmp_path / "data",
    )

    staging = tmp_path / "data" / "updates" / "staging"
    assert (staging / "deploy" / "deploy.ps1").read_text(encoding="utf-8") == STUB_DEPLOY
    assert (staging / "deploy" / "provision-pit-win11.ps1").is_file()
    # Only deploy/* is staged; the manifest stays in the archive.
    assert not (staging / "release-manifest.json").exists()
    assert len(launched) == 1


def test_ota_deploy_rejects_archive_without_deploy_script(tmp_path: Path) -> None:
    pkg = _write_zip(
        tmp_path / "pkg" / "team118-mars-1.1.0.zip",
        {"deploy/provision-pit-win11.ps1": "# stub provision\n"},
    )
    with pytest.raises(ValueError, match="missing deploy/deploy.ps1"):
        updater_mod.launch_detached_deploy(
            role="Pit",
            package_path=pkg,
            expected_sha256=None,
            install_root=tmp_path / "inst",
            data_root=tmp_path / "data",
        )


@pytest.mark.parametrize("escape", ["deploy/../evil.ps1", "deploy/../../evil.ps1", "deploy/sub/../../evil.ps1"])
def test_ota_deploy_skips_zip_slip_members(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, escape: str) -> None:
    """A traversal member must be dropped, never written inside or outside the staging dir."""
    pkg = _write_zip(
        tmp_path / "pkg" / "team118-mars-1.1.0.zip",
        {
            "deploy/deploy.ps1": STUB_DEPLOY,
            escape: "Write-Host 'pwned'\n",
        },
        windows_separators=True,
    )

    monkeypatch.setattr(updater_mod.platform, "system", lambda: "Windows")
    monkeypatch.setattr(updater_mod.subprocess, "Popen", lambda *a, **k: None)

    updater_mod.launch_detached_deploy(
        role="Pit",
        package_path=pkg,
        expected_sha256=None,
        install_root=tmp_path / "inst",
        data_root=tmp_path / "data",
    )

    staging = tmp_path / "data" / "updates" / "staging"
    assert (staging / "deploy" / "deploy.ps1").is_file()
    assert not (staging / "evil.ps1").exists()
    assert not (staging / "sub" / "evil.ps1").exists()
    assert not (tmp_path / "data" / "updates" / "evil.ps1").exists()
    assert not (tmp_path / "data" / "evil.ps1").exists()
