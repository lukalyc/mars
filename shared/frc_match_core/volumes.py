"""Cross-platform volume discovery and safe-eject helpers for Windows 11 & Linux."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import string
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

logger = logging.getLogger(__name__)


def _windows_eject_volume(drive_letter: str) -> tuple[bool, str]:
    """Lock, dismount, and eject a Windows drive letter via native Win32 DeviceIoControl."""
    volume_path = f"\\\\.\\{drive_letter}"
    windll_fn = getattr(ctypes, "WinDLL", None)
    if windll_fn is None:
        return False, "WinDLL unavailable"

    kernel32 = windll_fn("kernel32", use_last_error=True)

    generic_read = 0x80000000
    generic_write = 0x40000000
    file_share_read = 0x00000001
    file_share_write = 0x00000002
    open_existing = 3
    invalid_handle_value = ctypes.c_void_p(-1).value

    fsctl_lock_volume = 0x00090018
    fsctl_dismount_volume = 0x00090020
    ioctl_storage_media_removal = 0x002D4804
    ioctl_storage_eject_media = 0x002D4808

    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    kernel32.DeviceIoControl.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateFileW(
        volume_path,
        generic_read | generic_write,
        file_share_read | file_share_write,
        None,
        open_existing,
        0,
        None,
    )
    if not handle or handle == invalid_handle_value:
        err = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
        return False, f"open {drive_letter} failed (winerror {err})"

    bytes_returned = wintypes.DWORD(0)
    try:
        locked = False
        lock_err = 0
        for attempt in range(4):
            if kernel32.DeviceIoControl(
                handle,
                fsctl_lock_volume,
                None,
                0,
                None,
                0,
                ctypes.byref(bytes_returned),
                None,
            ):
                locked = True
                break
            lock_err = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
            if attempt < 3:
                time.sleep(0.1)
        if not locked:
            return False, f"volume {drive_letter} in use (winerror {lock_err})"

        if not kernel32.DeviceIoControl(
            handle,
            fsctl_dismount_volume,
            None,
            0,
            None,
            0,
            ctypes.byref(bytes_returned),
            None,
        ):
            err = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
            return False, f"dismount {drive_letter} failed (winerror {err})"

        prevent = ctypes.c_byte(0)
        kernel32.DeviceIoControl(
            handle,
            ioctl_storage_media_removal,
            ctypes.byref(prevent),
            ctypes.sizeof(prevent),
            None,
            0,
            ctypes.byref(bytes_returned),
            None,
        )
        if kernel32.DeviceIoControl(
            handle,
            ioctl_storage_eject_media,
            None,
            0,
            None,
            0,
            ctypes.byref(bytes_returned),
            None,
        ):
            return True, f"ejected {drive_letter}"
        return True, f"dismounted {drive_letter}"
    finally:
        kernel32.CloseHandle(handle)


def list_candidate_volume_roots(
    extra_dirs: list[str] | None = None,
    *,
    scan_system_drives: bool = True,
) -> list[Path]:
    """Enumerate mounted drive roots (Windows D:..Z: or Linux/macOS media) plus extra directories."""
    roots: list[Path] = []
    seen: set[str] = set()

    def _add(candidate: Path) -> None:
        try:
            key = str(candidate.resolve()).lower() if platform.system() == "Windows" else str(candidate.resolve())
        except OSError:
            key = str(candidate)
        if key not in seen:
            seen.add(key)
            roots.append(candidate)

    if scan_system_drives:
        sys_name = platform.system()
        if sys_name == "Windows":
            try:
                bitmask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
                for idx, letter in enumerate(string.ascii_uppercase):
                    if idx < 3:
                        # Skip A:, B:, C: system OS volume
                        continue
                    if bitmask & (1 << idx):
                        drive_path = Path(f"{letter}:\\")
                        try:
                            if drive_path.exists():
                                _add(drive_path)
                        except OSError:
                            continue
            except Exception as exc:
                logger.debug("Windows GetLogicalDrives failed: %s", exc)
        else:
            base_dirs = (
                (Path("/Volumes"),)
                if sys_name == "Darwin"
                else (Path("/mnt"), Path("/media"), Path("/run/media"))
            )
            for base in base_dirs:
                try:
                    if not base.is_dir():
                        continue
                    for child in sorted(base.iterdir()):
                        if not child.is_dir():
                            continue
                        _add(child)
                        if sys_name != "Darwin":
                            try:
                                for grandchild in sorted(child.iterdir()):
                                    if grandchild.is_dir():
                                        _add(grandchild)
                            except OSError:
                                continue
                except OSError:
                    continue

    for extra in extra_dirs or []:
        if not extra:
            continue
        p = Path(extra)
        try:
            if p.exists():
                _add(p)
        except OSError:
            continue

    return roots


def eject_volume(mount_path: Path) -> tuple[bool, str]:
    """Flush and safely eject a mounted Shuttle SSD on Linux or Windows 11."""
    sys_name = platform.system()
    if sys_name == "Linux":
        try:
            os.sync()
            if not os.path.ismount(str(mount_path)):
                return True, "local-directory"
            res = subprocess.run(
                ["umount", str(mount_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if res.returncode == 0:
                return True, "unmounted"
            return False, (res.stderr or res.stdout or f"umount exit {res.returncode}").strip()
        except Exception as exc:
            return False, str(exc)

    if sys_name == "Windows":
        # Only invoke native volume eject on actual drive roots (D:\ .. Z:\); local dirs return immediately.
        parts = mount_path.parts
        is_drive_root = (
            len(parts) == 1
            and len(parts[0]) >= 2
            and parts[0][1] == ":"
            and parts[0][0].upper() in string.ascii_uppercase[3:]
        )
        if not is_drive_root:
            return True, "local-directory"

        drive_letter = f"{parts[0][0].upper()}:"
        try:
            return _windows_eject_volume(drive_letter)
        except Exception as exc:
            return False, str(exc)

    if sys_name == "Darwin":
        try:
            res = subprocess.run(
                ["diskutil", "eject", str(mount_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            return res.returncode == 0, (res.stderr or res.stdout or "eject").strip()
        except Exception as exc:
            return False, str(exc)

    return True, "noop"
