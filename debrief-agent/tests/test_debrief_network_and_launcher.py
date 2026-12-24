"""Unit tests for ThinkPad X12 USB NIC auto-config, Session 0 detection, and Edge launcher."""

from __future__ import annotations

import ctypes.wintypes as wintypes
import logging
import subprocess
from pathlib import Path
from typing import Any

import pytest
from debrief_agent import launcher, network
from frc_match_core import win_session


def test_network_auto_config_caches_ip_snapshot_uses_activestore_and_logs_stderr(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    network._reset_nic_cache()
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    monkeypatch.setattr(network, "_current_ipv4_snapshot", lambda: frozenset({"169.254.10.2"}))

    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="NOCHANGE\n", stderr="")

    monkeypatch.setattr(network.subprocess, "run", _fake_run)

    # First check spawns powershell.exe once
    assert network.ensure_usb_ethernet_static_ip("10.1.18.245") is False
    assert len(calls) == 1
    ps_script = calls[0][-1]
    assert "-PolicyStore ActiveStore" in ps_script
    assert "if ($hasGateway)" in ps_script
    assert "if ($usable.Count -gt 0)" in ps_script
    assert "ALIASED:" not in ps_script
    assert "Set-NetIPInterface -InterfaceAlias $alias -AddressFamily IPv4 -Dhcp Disabled -PolicyStore ActiveStore -ErrorAction Stop" in ps_script

    # Second check with identical IPv4 snapshot MUST skip spawning powershell.exe
    assert network.ensure_usb_ethernet_static_ip("10.1.18.245") is False
    assert len(calls) == 1

    # When target IP is already present, zero subprocesses run
    monkeypatch.setattr(network, "_current_ipv4_snapshot", lambda: frozenset({"10.1.18.245"}))
    assert network.ensure_usb_ethernet_static_ip("10.1.18.245") is False
    assert len(calls) == 1

    # When IP changes and PowerShell fails, stderr is logged at WARNING
    monkeypatch.setattr(network, "_current_ipv4_snapshot", lambda: frozenset({"192.168.1.50"}))

    def _fail_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ObjectExistsException")

    monkeypatch.setattr(network.subprocess, "run", _fail_run)
    with caplog.at_level(logging.WARNING):
        assert network.ensure_usb_ethernet_static_ip("10.1.18.245") is False
    assert len(calls) == 2
    assert "ObjectExistsException" in caplog.text


def test_active_interactive_session_id_prefers_active_rdp_over_disconnected_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(win_session.platform, "system", lambda: "Windows")

    class _FakeKernel32:
        def WTSGetActiveConsoleSessionId(self) -> int:
            return 1  # Console session disconnected

    import ctypes

    class _FakeWtsApi:
        def __init__(self) -> None:
            self._keep = (win_session._WTS_SESSION_INFOW * 3)(
                win_session._WTS_SESSION_INFOW(SessionId=0, pWinStationName="Services", State=4),
                win_session._WTS_SESSION_INFOW(SessionId=1, pWinStationName="Console", State=4),
                win_session._WTS_SESSION_INFOW(SessionId=2, pWinStationName="RDP-Tcp#0", State=0),
            )

        def WTSEnumerateSessionsW(self, _srv, _res, _ver, pp_info, p_count) -> int:
            ptr_addr = ctypes.addressof(self._keep)
            ctypes.memmove(ctypes.byref(pp_info._obj), ctypes.byref(ctypes.c_void_p(ptr_addr)), ctypes.sizeof(ctypes.c_void_p))
            ctypes.cast(p_count, ctypes.POINTER(wintypes.DWORD))[0] = 3
            return 1

        def WTSFreeMemory(self, _ptr) -> None:
            pass

    monkeypatch.setattr(
        win_session,
        "load_win32_libs",
        lambda: (_FakeKernel32(), _FakeWtsApi(), None, None),
    )
    assert win_session.active_interactive_session_id() == 2

    # When enumeration returns no WTSActive sessions, falls back to valid console_sid
    class _EmptyWts:
        def WTSEnumerateSessionsW(self, _srv, _res, _ver, _pp_info, p_count) -> int:
            ctypes.cast(p_count, ctypes.POINTER(wintypes.DWORD))[0] = 0
            return 0

    monkeypatch.setattr(
        win_session,
        "load_win32_libs",
        lambda: (_FakeKernel32(), _EmptyWts(), None, None),
    )
    assert win_session.active_interactive_session_id() == 1


def test_open_video_browser_skips_session0_mkdir_maximizes_and_deduplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_exe = tmp_path / "msedge.exe"
    fake_exe.write_bytes(b"MZ")
    profile_dir = tmp_path / "DebriefBrowser"

    launched: list[list[str]] = []
    monkeypatch.setattr(launcher, "current_windows_session_id", lambda: 0)
    monkeypatch.setattr(launcher, "_is_profile_in_use", lambda _p: False)
    monkeypatch.setattr(
        launcher,
        "launch_detached_gui",
        lambda _exe, args, cwd=None: launched.append(args) or True,
    )

    assert (
        launcher.open_video_browser(
            "http://127.0.0.1:8095/match/Q1",
            configured_exe=str(fake_exe),
            user_data_dir=profile_dir,
        )
        is True
    )
    # Session 0 MUST NOT pre-create the user's profile dir as SYSTEM
    assert not profile_dir.exists()
    assert len(launched) == 1
    assert "--start-fullscreen" in launched[0]
    assert "--noerrdialogs" in launched[0]
    assert "--disable-session-crashed-bubble" in launched[0]
    assert "--app=http://127.0.0.1:8095/" in launched[0]

    # When profile lock is already held, skip duplicate browser window launch
    monkeypatch.setattr(launcher, "_is_profile_in_use", lambda _p: True)
    assert (
        launcher.open_video_browser(
            "http://127.0.0.1:8095/",
            configured_exe=str(fake_exe),
            user_data_dir=profile_dir,
        )
        is True
    )
    assert len(launched) == 1


def test_find_browser_executable_prefers_chrome_over_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pf = tmp_path / "ProgramFiles"
    pf_x86 = tmp_path / "ProgramFilesX86"
    local_app = tmp_path / "LocalApp"
    chrome = pf / "Google" / "Chrome" / "Application" / "chrome.exe"
    edge = pf_x86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    chrome.parent.mkdir(parents=True)
    edge.parent.mkdir(parents=True)
    chrome.write_bytes(b"MZ")
    edge.write_bytes(b"MZ")

    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    monkeypatch.setattr(launcher, "active_session_user_profile_dir", lambda: None)
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(pf_x86))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))

    # Prefers Chrome when both Chrome and Edge are installed
    assert launcher.find_browser_executable() == chrome

    # Falls back to Edge when Chrome is absent
    chrome.unlink()
    assert launcher.find_browser_executable() == edge
