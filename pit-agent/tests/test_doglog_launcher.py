"""Tests for optional DogLog Studio Desktop discovery, allowlist validation, and launch endpoints."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from frc_match_core import BundleFileEntry
from pit_agent.app import create_app
from pit_agent.config import PitConfig
from pit_agent.launcher import find_doglog_studio_executable


def test_find_doglog_studio_executable_dir_and_file(tmp_path: Path) -> None:
    dl_dir = tmp_path / "DogLog Studio"
    dl_dir.mkdir()
    dl_exe = dl_dir / "DogLog Studio.exe"
    dl_exe.write_bytes(b"MZ")

    assert find_doglog_studio_executable(str(dl_dir)) == dl_exe
    assert find_doglog_studio_executable(str(dl_exe)) == dl_exe
    assert find_doglog_studio_executable(str(tmp_path / "missing")) is None


@pytest.mark.asyncio
async def test_doglog_studio_config_allowlist_symlink_and_open_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dl_dir = tmp_path / "DogLog Studio"
    dl_dir.mkdir()
    dl_exe = dl_dir / "doglog-studio"
    dl_exe.write_bytes(b"#!/bin/sh\n")

    evil_exe = tmp_path / "evil.sh"
    evil_exe.write_bytes(b"#!/bin/sh\n")
    symlink_exe = tmp_path / "doglog-studio"
    symlink_exe.symlink_to(evil_exe)

    app = create_app(
        PitConfig(
            archive_root=str(tmp_path / "archive"),
            data_dir=str(tmp_path / "data"),
            enable_mdns=False,
            rclone_enabled=False,
            ffmpeg_enabled=False,
            scan_system_drives=False,
        ),
        start_workers=False,
    )
    ctrl = app.state.controller
    await ctrl.initialize()

    # Seed a bundle with .wpilog, .wpilogxz, .hoot, and .mp4
    bdir, manifest = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2027,
        match_type="E",
        match_number=14,
        display_name="E14",
    )
    for rel, cat, data in (
        ("robot/run1.wpilog", "robot_log", b"WPILOG\x00\x01\x00\x00\x00\x00"),
        ("robot/run2.wpilogxz", "robot_log", b"\xfd7zXZ\x00abc"),
        ("robot/can.hoot", "hoot_log", b"HOOTDATA"),
        ("video/field.mp4", "field_video", b"MP4DATA"),
    ):
        dest = bdir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=rel,
                category=cat,  # type: ignore[arg-type]
                source_device="test",
                original_filename=dest.name,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            ),
        )

    launched_args: list[tuple[Path, str | None]] = []

    def _fake_open(log_path: Path, configured_exe: str | None = None) -> bool:
        launched_args.append((log_path, configured_exe))
        return True

    monkeypatch.setattr("pit_agent.app.open_wpilog_in_doglog_studio", _fake_open)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:8090",
    ) as api:
        # Reject wrong binary name and symlink resolving to disallowed target
        assert (
            await api.put("/api/config", json={"doglog_studio_exe": str(evil_exe)})
        ).status_code == 400
        assert (
            await api.put("/api/config", json={"doglog_studio_exe": str(symlink_exe)})
        ).status_code == 400

        # Accept directory containing valid doglog-studio executable
        put_ok = await api.put("/api/config", json={"doglog_studio_exe": str(dl_dir)})
        assert put_ok.status_code == 200
        assert put_ok.json()["doglog_studio_exe"] == str(dl_exe)
        assert put_ok.json()["resolved_doglog_studio_exe"] == str(dl_exe)

        # Diagnostics & diagnostics bundle expose doglog_studio_exe
        diag = (await api.get("/api/diagnostics")).json()
        assert diag["doglog_studio_exe"] == str(dl_exe)
        bundle = (await api.get("/api/diagnostics/bundle")).json()
        assert bundle["diagnostics"]["doglog_studio_exe"] == str(dl_exe)
        assert bundle["live_status"]["doglog_studio_available"] is True

        # open-doglog accepts .wpilog and .wpilogxz
        r_w = await api.post(
            f"/api/matches/{manifest.bundle_id}/open-doglog",
            json={"relative_path": "robot/run1.wpilog"},
        )
        assert r_w.status_code == 200
        assert r_w.json()["filename"] == "run1.wpilog"

        r_xz = await api.post(
            f"/api/matches/{manifest.bundle_id}/open-doglog",
            json={"relative_path": "robot/run2.wpilogxz"},
        )
        assert r_xz.status_code == 200
        assert r_xz.json()["filename"] == "run2.wpilogxz"

        # Default (no relative_path) launches largest robot_log (.wpilog/.wpilogxz)
        r_def = await api.post(f"/api/matches/{manifest.bundle_id}/open-doglog")
        assert r_def.status_code == 200
        assert r_def.json()["filename"] == "run1.wpilog"

        # Rejects .hoot and .mp4
        assert (
            await api.post(
                f"/api/matches/{manifest.bundle_id}/open-doglog",
                json={"relative_path": "robot/can.hoot"},
            )
        ).status_code == 400
        assert (
            await api.post(
                f"/api/matches/{manifest.bundle_id}/open-doglog",
                json={"relative_path": "video/field.mp4"},
            )
        ).status_code == 400

    assert len(launched_args) == 3

    # Non-loopback client must be blocked from open-doglog
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("10.1.18.200", 50000)),
        base_url="http://10.1.18.240:8090",
    ) as remote:
        assert (await remote.post(f"/api/matches/{manifest.bundle_id}/open-doglog")).status_code == 403
