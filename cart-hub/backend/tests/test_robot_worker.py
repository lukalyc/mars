"""Unit tests for 2027 SystemCore SFTP fallback, symlink dedup, FRC_TBD skipping, and .wpilogxz."""

from __future__ import annotations

import types
from pathlib import Path

import asyncssh
import pytest
from cart_hub.config import CartConfig
from cart_hub.workers.robot_worker import RoboRioSftpAdapter


class _FakeEntry:
    def __init__(self, name: str, size: int, mtime: float = 1_770_000_000.0, perms: int = 0o100644) -> None:
        self.filename = name
        self.attrs = types.SimpleNamespace(size=size, mtime=mtime, permissions=perms)


class _FakeSftp:
    def __init__(self, realpaths: dict[str, str], entries: dict[str, list[_FakeEntry]]) -> None:
        self._realpaths = realpaths
        self._entries = entries
        self.readdir_calls: list[str] = []

    async def realpath(self, path: str) -> str:
        if path not in self._realpaths:
            raise asyncssh.SFTPNoSuchFile(path)
        return self._realpaths[path]

    async def readdir(self, path: str) -> list[_FakeEntry]:
        self.readdir_calls.append(path)
        if path not in self._entries:
            raise asyncssh.SFTPNoSuchFile(path)
        return self._entries[path]

    def exit(self) -> None:
        pass


class _FakeConn:
    def __init__(self, sftp: _FakeSftp) -> None:
        self._sftp = sftp

    async def start_sftp_client(self) -> _FakeSftp:
        return self._sftp

    def close(self) -> None:
        pass


@pytest.mark.asyncio
async def test_sftp_connect_falls_back_to_systemcore_on_permission_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[tuple[str, str]] = []
    fake_conn = _FakeConn(_FakeSftp({}, {}))

    async def _fake_asyncssh_connect(*_args, **kwargs):
        user = kwargs["username"]
        pw = kwargs["password"]
        attempts.append((user, pw))
        if user == "lvuser":
            raise asyncssh.PermissionDenied("denied")
        return fake_conn

    monkeypatch.setattr("cart_hub.workers.robot_worker.asyncssh.connect", _fake_asyncssh_connect)

    cfg = CartConfig(roborio_host="10.1.18.2", roborio_username="lvuser", roborio_password="")
    assert "roborio_fallback_password" not in cfg.to_public_dict()
    assert "/u/logs" in cfg.roborio_log_paths
    assert "/home/systemcore/logs" in cfg.roborio_log_paths

    adapter = RoboRioSftpAdapter()
    conn = await adapter._connect(cfg)
    assert conn is fake_conn
    assert attempts == [("lvuser", ""), ("systemcore", "systemcore")]


@pytest.mark.asyncio
async def test_sftp_list_logs_dedups_symlinks_skips_tbd_and_discovers_wpilogxz(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    realpaths = {
        "/U/logs": "/media/sda1/logs",
        "/u/logs": "/media/sda1/logs",
        "/media/sda1/logs": "/media/sda1/logs",
        "/home/systemcore/logs": "/home/systemcore/logs",
    }
    entries = {
        "/U/logs": [
            _FakeEntry("FRC_TBD_0001.wpilog", 100_000),
            _FakeEntry("FRC_TBD_0002.wpilogxz", 100_000),
            _FakeEntry("FRC_20270314_143001_TXHOU_Q12.wpilogxz", 250_000, mtime=1_770_000_100.0),
        ],
        "/home/systemcore/logs": [
            _FakeEntry("FRC_20270314_143501_TXHOU_E14.wpilogxz", 300_000, mtime=1_770_000_200.0),
            _FakeEntry("FRC_20270314_143001_TXHOU_Q12.wpilogxz", 250_000, mtime=1_770_000_100.0),
            _FakeEntry("rio_2027-03-14.hoot", 90_000, mtime=1_770_000_050.0),
        ],
    }
    fake_sftp = _FakeSftp(realpaths, entries)

    async def _fake_connect(*_args, **_kwargs):
        return _FakeConn(fake_sftp)

    monkeypatch.setattr("cart_hub.workers.robot_worker.asyncssh.connect", _fake_connect)

    cfg = CartConfig(
        data_dir=str(tmp_path),
        roborio_log_paths=["/U/logs", "/u/logs", "/media/sda1/logs", "/home/systemcore/logs"],
    )
    adapter = RoboRioSftpAdapter()
    found = await adapter.list_logs(cfg)

    # /U/logs, /u/logs, and /media/sda1/logs all resolve to /media/sda1/logs so readdir runs only once.
    assert fake_sftp.readdir_calls == ["/U/logs", "/home/systemcore/logs"]
    names = [item.filename for item in found]
    assert names == [
        "FRC_20270314_143501_TXHOU_E14.wpilogxz",
        "FRC_20270314_143001_TXHOU_Q12.wpilogxz",
        "rio_2027-03-14.hoot",
    ]
    assert found[0].is_fms is True
    assert found[0].match_id == "E14"
    assert found[0].log_kind == "wpilog"
