"""Cross-platform unit tests for Windows Session 0 launcher hardening (Item 12)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from pathlib import Path
from typing import Any

import pytest
from pit_agent import launcher


class _FakeFn:
    def __init__(self, impl: Any) -> None:
        self._impl = impl
        self.argtypes: Any = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> Any:
        return self._impl(*args)


class _FakeDll:
    def __init__(self, name: str, **funcs: Any) -> None:
        self._name = name
        for k, fn in funcs.items():
            setattr(self, k, _FakeFn(fn))


def _install_fake_windlls(
    monkeypatch: pytest.MonkeyPatch,
    *,
    console_sid: int = 2,
    enumerated_sessions: list[tuple[int, int]] | None = None,
    active_profile_dir: Path | None = None,
    create_process_ok: bool = True,
    last_error_value: int = 0,
) -> dict[str, Any]:
    calls: dict[str, Any] = {
        "windll_args": [],
        "closed_handles": [],
        "create_process_args": [],
        "dlls": {},
    }

    sessions = enumerated_sessions if enumerated_sessions is not None else []
    sess_array = (launcher._WTS_SESSION_INFOW * max(1, len(sessions)))()
    for idx, (sid, state) in enumerate(sessions):
        sess_array[idx].SessionId = sid
        sess_array[idx].pWinStationName = f"Sess{sid}"
        sess_array[idx].State = state

    def _get_current_process_id() -> int:
        return 4242

    def _process_id_to_session_id(_pid: Any, p_sid: Any) -> int:
        ctypes.cast(p_sid, ctypes.POINTER(wintypes.DWORD))[0] = 0
        return 1

    def _wts_get_active_console() -> int:
        return console_sid

    def _close_handle(h: Any) -> int:
        calls["closed_handles"].append(h)
        return 1

    def _wts_enumerate(_h: Any, _r: Any, _v: Any, pp_info: Any, p_count: Any) -> int:
        ctypes.cast(pp_info, ctypes.POINTER(ctypes.POINTER(launcher._WTS_SESSION_INFOW)))[0] = ctypes.cast(
            sess_array, ctypes.POINTER(launcher._WTS_SESSION_INFOW)
        )
        ctypes.cast(p_count, ctypes.POINTER(wintypes.DWORD))[0] = len(sessions)
        return 1 if sessions else 0

    def _wts_free(_ptr: Any) -> None:
        return None

    def _wts_query_user_token(_sid: Any, p_tok: Any) -> int:
        ctypes.cast(p_tok, ctypes.POINTER(wintypes.HANDLE))[0] = wintypes.HANDLE(101)
        return 1

    def _dup_token(
        _tok: Any, _acc: Any, _sec: Any, _imp: Any, _ttype: Any, p_prim: Any
    ) -> int:
        ctypes.cast(p_prim, ctypes.POINTER(wintypes.HANDLE))[0] = wintypes.HANDLE(202)
        return 1

    def _create_env(p_env: Any, _tok: Any, _inherit: Any) -> int:
        ctypes.cast(p_env, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.c_void_p(303)
        return 1

    def _destroy_env(_env: Any) -> int:
        return 1

    def _get_user_profile(_tok: Any, buf: Any, p_size: Any) -> int:
        if active_profile_dir is None:
            return 0
        val = str(active_profile_dir)
        buf.value = val
        ctypes.cast(p_size, ctypes.POINTER(wintypes.DWORD))[0] = len(val) + 1
        return 1

    def _create_process_as_user(*args: Any) -> int:
        calls["create_process_args"].append(args)
        if not create_process_ok:
            return 0
        pi = ctypes.cast(args[-1], ctypes.POINTER(launcher._PROCESS_INFORMATION))[0]
        pi.hProcess = wintypes.HANDLE(404)
        pi.hThread = wintypes.HANDLE(505)
        return 1

    kernel32 = _FakeDll(
        "kernel32",
        GetCurrentProcessId=_get_current_process_id,
        ProcessIdToSessionId=_process_id_to_session_id,
        WTSGetActiveConsoleSessionId=_wts_get_active_console,
        CloseHandle=_close_handle,
    )
    wtsapi32 = _FakeDll(
        "wtsapi32",
        WTSEnumerateSessionsW=_wts_enumerate,
        WTSFreeMemory=_wts_free,
        WTSQueryUserToken=_wts_query_user_token,
    )
    advapi32 = _FakeDll(
        "advapi32",
        DuplicateTokenEx=_dup_token,
        CreateProcessAsUserW=_create_process_as_user,
    )
    userenv = _FakeDll(
        "userenv",
        CreateEnvironmentBlock=_create_env,
        DestroyEnvironmentBlock=_destroy_env,
        GetUserProfileDirectoryW=_get_user_profile,
    )
    mapping = {
        "kernel32": kernel32,
        "wtsapi32": wtsapi32,
        "advapi32": advapi32,
        "userenv": userenv,
    }
    calls["dlls"] = mapping

    def fake_windll(name: str, *, use_last_error: bool = False) -> _FakeDll:
        calls["windll_args"].append((name, use_last_error))
        return mapping[name]

    monkeypatch.setattr(launcher.ctypes, "WinDLL", fake_windll, raising=False)
    monkeypatch.setattr(launcher.ctypes, "get_last_error", lambda: last_error_value, raising=False)
    return calls


def test_session0_uses_windll_use_last_error_argtypes_and_dword_console_sid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    # WTSGetActiveConsoleSessionId returning 0xFFFFFFFF must NOT return -1; it must enumerate sessions
    calls = _install_fake_windlls(
        monkeypatch,
        console_sid=0xFFFFFFFF,
        enumerated_sessions=[(0, 4), (3, 0)],
        last_error_value=1234,
    )
    assert launcher._active_interactive_session_id() == 3
    assert all(ule is True for _name, ule in calls["windll_args"])
    assert calls["dlls"]["kernel32"].WTSGetActiveConsoleSessionId.restype is wintypes.DWORD
    assert calls["dlls"]["advapi32"].CreateProcessAsUserW.argtypes is not None

    exe = tmp_path / "AdvantageScope.exe"
    exe.write_bytes(b"MZ")
    log = tmp_path / "match.wpilog"
    log.write_bytes(b"WPILOG")
    assert launcher.open_wpilog_in_advantagescope(log, str(exe)) is True

    cp_args = calls["create_process_args"][0]
    # lpApplicationName (index 1) must be explicit exe path, creation_flags (index 6) == CREATE_UNICODE_ENVIRONMENT only
    assert cp_args[1] == str(exe)
    assert cp_args[6] == 0x00000400  # no CREATE_NEW_CONSOLE (0x10)

    # Failure path reads ctypes.get_last_error(), never kernel32.GetLastError()
    fail_calls = _install_fake_windlls(
        monkeypatch, console_sid=2, create_process_ok=False, last_error_value=5
    )
    assert not hasattr(fail_calls["dlls"]["kernel32"], "GetLastError")
    assert launcher._launch_in_active_user_session(exe, [str(log)], cwd=tmp_path) is False


def test_session0_prioritizes_active_user_profile_before_c_users_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "none_pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "none_pfx86"))
    monkeypatch.setattr(launcher, "WPILIB_PUBLIC_ROOT", tmp_path / "no_wpilib")
    monkeypatch.setattr(launcher.shutil, "which", lambda _name: None)

    c_users = tmp_path / "Users"
    alpha_exe = c_users / "alice" / "AppData" / "Local" / "Programs" / "AdvantageScope" / "AdvantageScope.exe"
    active_user_dir = c_users / "zack"
    zack_exe = active_user_dir / "AppData" / "Local" / "Programs" / "AdvantageScope" / "AdvantageScope.exe"
    alpha_exe.parent.mkdir(parents=True)
    zack_exe.parent.mkdir(parents=True)
    alpha_exe.write_bytes(b"MZ")
    zack_exe.write_bytes(b"MZ")

    _install_fake_windlls(monkeypatch, console_sid=2, active_profile_dir=active_user_dir)
    # _active_session_user_profile_dir must find zack BEFORE alphabetical C:\Users scan would pick alice
    assert launcher._active_session_user_profile_dir() == active_user_dir

    # Exercise find_advantagescope_executable checking _active_session_user_profile_dir before C:\Users
    real_path_cls = Path
    monkeypatch.setattr(
        launcher,
        "Path",
        lambda p: c_users if str(p) == r"C:\Users" else real_path_cls(p),
    )
    found = launcher.find_advantagescope_executable(None)
    assert found == zack_exe


def test_open_folder_in_explorer_never_falls_back_to_os_startfile_in_session0(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    monkeypatch.setenv("SystemRoot", r"C:\WinCustom")
    startfile_calls: list[str] = []
    monkeypatch.setattr(launcher.os, "startfile", lambda p: startfile_calls.append(p), raising=False)

    # First: failure to launch in active session in Session 0 MUST NOT fall back to os.startfile
    _install_fake_windlls(monkeypatch, console_sid=0xFFFFFFFF, enumerated_sessions=[])
    launcher.open_folder_in_explorer(tmp_path)
    assert startfile_calls == []

    # Second: success uses explicit %SystemRoot%\explorer.exe as lpApplicationName
    calls = _install_fake_windlls(monkeypatch, console_sid=1, create_process_ok=True)
    launcher.open_folder_in_explorer(tmp_path)
    assert startfile_calls == []
    assert calls["create_process_args"][0][1] == str(Path(r"C:\WinCustom") / "explorer.exe")
