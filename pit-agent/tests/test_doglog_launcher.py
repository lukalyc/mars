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


@pytest.mark.asyncio
async def test_ds_wpilog_launchers_reject_legacy_and_keep_autopick_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    def _seed_files(
        match_number: int,
        files: tuple[tuple[str, str, bytes], ...],
    ) -> str:
        bdir, manifest = ctrl.store.ensure_bundle(
            event_code="TXHOU",
            season_year=2027,
            match_type="Q",
            match_number=match_number,
            display_name=f"Q{match_number}",
        )
        for rel, cat, data in files:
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
        return manifest.bundle_id

    # Q1: robot_log (smaller) + hoot_log + larger ds_log .wpilog/.wpilogxz + legacy .dslog/.dsevents + invalid ds_log .hoot
    b_all = _seed_files(
        1,
        (
            ("robot/robot.wpilog", "robot_log", b"W" * 20),
            ("robot/can.hoot", "hoot_log", b"H" * 15),
            ("ds/driver.wpilog", "ds_log", b"D" * 120),
            ("ds/driver_comp.wpilogxz", "ds_log", b"X" * 80),
            ("ds/legacy.dslog", "ds_log", b"L" * 50),
            ("ds/legacy.dsevents", "ds_log", b"E" * 30),
            ("ds/bad.hoot", "ds_log", b"B" * 10),
            ("ds/.wpilog", "ds_log", b"F" * 150),
        ),
    )
    # Q2: hoot_log + ds_log .wpilog (no robot_log)
    b_hoot_ds = _seed_files(
        2,
        (
            ("robot/can.hoot", "hoot_log", b"H" * 10),
            ("ds/driver_q2.wpilog", "ds_log", b"D" * 40),
        ),
    )
    # Q3: ds_log .wpilog + .wpilogxz only (plus legacy .dslog/.dsevents)
    b_ds_only = _seed_files(
        3,
        (
            ("ds/small.wpilog", "ds_log", b"S" * 10),
            ("ds/large.wpilogxz", "ds_log", b"Z" * 90),
            ("ds/old.dslog", "ds_log", b"O" * 200),
            ("ds/old.dsevents", "ds_log", b"V" * 200),
        ),
    )
    # Q4: legacy .dslog/.dsevents only
    b_legacy_only = _seed_files(
        4,
        (
            ("ds/only.dslog", "ds_log", b"O" * 25),
            ("ds/only.dsevents", "ds_log", b"V" * 15),
        ),
    )
    # Q5: malformed robot_log + valid ds_log .wpilog (auto-pick falls back to ds_log)
    b_malformed_robot = _seed_files(
        5,
        (
            ("robot/corrupt.txt", "robot_log", b"X" * 300),
            ("ds/fallback.wpilog", "ds_log", b"D" * 45),
        ),
    )

    ascope_calls: list[Path] = []
    doglog_calls: list[Path] = []
    monkeypatch.setattr(
        "pit_agent.app.open_wpilog_in_advantagescope",
        lambda log_path, _exe=None: ascope_calls.append(log_path) or True,
    )
    monkeypatch.setattr(
        "pit_agent.app.open_wpilog_in_doglog_studio",
        lambda log_path, _exe=None: doglog_calls.append(log_path) or True,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:8090",
    ) as api:
        # Explicit DS .wpilog and .wpilogxz succeed in both AdvantageScope and DogLog
        for rel, expected_name in (
            ("ds/driver.wpilog", "driver.wpilog"),
            ("ds/driver_comp.wpilogxz", "driver_comp.wpilogxz"),
        ):
            r_as = await api.post(f"/api/matches/{b_all}/open-advantagescope", json={"relative_path": rel})
            assert r_as.status_code == 200
            assert r_as.json()["filename"] == expected_name

            r_dl = await api.post(f"/api/matches/{b_all}/open-doglog", json={"relative_path": rel})
            assert r_dl.status_code == 200
            assert r_dl.json()["filename"] == expected_name

        # Legacy .dslog/.dsevents and non-wpilog ds_log entries are rejected with HTTP 400
        for legacy_rel in ("ds/legacy.dslog", "ds/legacy.dsevents"):
            r_as_bad = await api.post(
                f"/api/matches/{b_all}/open-advantagescope", json={"relative_path": legacy_rel}
            )
            assert r_as_bad.status_code == 400
            assert ".dslog" in r_as_bad.json()["detail"]
            assert ".dsevents" in r_as_bad.json()["detail"]

            r_dl_bad = await api.post(
                f"/api/matches/{b_all}/open-doglog", json={"relative_path": legacy_rel}
            )
            assert r_dl_bad.status_code == 400
            assert ".dslog" in r_dl_bad.json()["detail"]
            assert ".dsevents" in r_dl_bad.json()["detail"]

        assert (
            await api.post(
                f"/api/matches/{b_all}/open-advantagescope", json={"relative_path": "ds/bad.hoot"}
            )
        ).status_code == 400
        assert (
            await api.post(
                f"/api/matches/{b_all}/open-doglog", json={"relative_path": "ds/bad.hoot"}
            )
        ).status_code == 400
        # Dotfile ds/.wpilog and traversal paths must be rejected
        assert (
            await api.post(
                f"/api/matches/{b_all}/open-advantagescope", json={"relative_path": "ds/.wpilog"}
            )
        ).status_code == 400
        assert (
            await api.post(
                f"/api/matches/{b_all}/open-doglog", json={"relative_path": "ds/.wpilog"}
            )
        ).status_code == 400
        assert (
            await api.post(
                f"/api/matches/{b_all}/open-advantagescope", json={"relative_path": "../ds/driver.wpilog"}
            )
        ).status_code in (400, 404)
        assert (
            await api.post(
                f"/api/matches/{b_all}/open-doglog", json={"relative_path": "ds/../driver.wpilog"}
            )
        ).status_code in (400, 404)

        # Auto-pick prefers robot_log over larger ds_log in both endpoints
        assert (await api.post(f"/api/matches/{b_all}/open-advantagescope")).json()["filename"] == "robot.wpilog"
        assert (await api.post(f"/api/matches/{b_all}/open-doglog")).json()["filename"] == "robot.wpilog"

        # Auto-pick prefers hoot_log over ds_log for AdvantageScope, falls back to ds_log for DogLog
        assert (await api.post(f"/api/matches/{b_hoot_ds}/open-advantagescope")).json()["filename"] == "can.hoot"
        assert (await api.post(f"/api/matches/{b_hoot_ds}/open-doglog")).json()["filename"] == "driver_q2.wpilog"

        # Auto-pick falls back to largest launchable ds_log (.wpilog/.wpilogxz), ignoring larger .dslog
        assert (await api.post(f"/api/matches/{b_ds_only}/open-advantagescope")).json()["filename"] == "large.wpilogxz"
        assert (await api.post(f"/api/matches/{b_ds_only}/open-doglog")).json()["filename"] == "large.wpilogxz"

        # Malformed robot_log does not block fallback to valid ds_log .wpilog
        assert (await api.post(f"/api/matches/{b_malformed_robot}/open-advantagescope")).json()["filename"] == "fallback.wpilog"
        assert (await api.post(f"/api/matches/{b_malformed_robot}/open-doglog")).json()["filename"] == "fallback.wpilog"

        # Legacy-only bundles return 404 on auto-pick
        assert (await api.post(f"/api/matches/{b_legacy_only}/open-advantagescope")).status_code == 404
        assert (await api.post(f"/api/matches/{b_legacy_only}/open-doglog")).status_code == 404

    assert [p.name for p in ascope_calls] == [
        "driver.wpilog",
        "driver_comp.wpilogxz",
        "robot.wpilog",
        "can.hoot",
        "large.wpilogxz",
        "fallback.wpilog",
    ]
    assert [p.name for p in doglog_calls] == [
        "driver.wpilog",
        "driver_comp.wpilogxz",
        "robot.wpilog",
        "driver_q2.wpilog",
        "large.wpilogxz",
        "fallback.wpilog",
    ]
