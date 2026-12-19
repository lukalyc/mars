"""Regression tests for tools/run_hw_tests.py safety defaults and v1.3.1 coverage."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from tools import run_hw_tests

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_run_hw_tests_avoids_destructive_mp4_glob_and_defaults_usb_empty() -> None:
    text = (REPO_ROOT / "tools" / "run_hw_tests.py").read_text(encoding="utf-8")
    assert 'glob("*.mp4")' not in text
    assert 'glob("VID_HWTEST_*.mp4")' in text
    assert 'parser.add_argument("--usb-drive", default="")' in text
    assert 'parser.add_argument("--shuttle-drive", default="")' in text
    assert 'parser.add_argument("--skip-transcode", action="store_true")' in text
    assert "Debrief Agent Sync, ACK, 206 Streaming" in text
    assert "Driver Station .dslog HTTP Upload" in text
    assert "CTRE .hoot Log Pull" in text
    assert "Cart FFmpeg .avi -> .mp4 Transcode" in text


def test_run_hw_tests_cli_defaults_parse_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def _fake_run_suite(
        roborio_host: str,
        usb_drive: str | None,
        sample_wpilog: Path | None = None,
        *,
        skip_transcode: bool = False,
        shuttle_drive: str | None = None,
    ) -> int:
        captured.update(
            roborio_host=roborio_host,
            usb_drive=usb_drive,
            sample_wpilog=sample_wpilog,
            skip_transcode=skip_transcode,
            shuttle_drive=shuttle_drive,
        )
        return 0

    monkeypatch.setattr(run_hw_tests, "run_suite", _fake_run_suite)
    monkeypatch.setattr(
        argparse.ArgumentParser,
        "parse_args",
        lambda self: argparse.Namespace(
            roborio="10.1.18.2",
            usb_drive="",
            shuttle_drive="",
            sample_wpilog=None,
            skip_transcode=False,
        ),
    )
    with pytest.raises(SystemExit) as exc:
        run_hw_tests.main()
    assert exc.value.code == 0
    assert captured["usb_drive"] is None
    assert captured["shuttle_drive"] is None
    assert captured["sample_wpilog"] is None
    assert captured["skip_transcode"] is False


def test_run_hw_tests_synthesizes_valid_2mb_wpilog_fallback(tmp_path: Path) -> None:
    data = run_hw_tests._build_valid_wpilog_bytes(
        tmp_path,
        "fallback.wpilog",
        size_bytes=2 * 1024 * 1024,
        fms_attached=True,
    )
    assert data.startswith(b"WPILOG")
    assert len(data) >= 2 * 1024 * 1024


def test_run_hw_tests_review_safety_checks() -> None:
    text = (REPO_ROOT / "tools" / "run_hw_tests.py").read_text(encoding="utf-8")
    assert 'debrief_dev.status == "ready" and debrief_dev.ready_to_unplug' in text
    assert 'range_status = "skipped"' in text
    assert 'range_status = "no_playable_video"' in text
    assert "asyncio.wait_for(proc_gen.wait(), timeout=60.0)" in text
    assert "proc_gen.returncode == 0" in text
    assert text.index("planted_rio_paths.append(remote_q48)") < text.index(
        "await _upload_file(conn, real_log, remote_q48)"
    )
    assert text.index("planted_rio_paths.append(hoot_remote)") < text.index(
        "await _upload_bytes(conn, hoot_remote, hoot_payload)"
    )
