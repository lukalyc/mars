"""Regression tests for roboRIO SFTP stall safety and Limelight re-download prevention."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import asyncssh
import httpx
import pytest
from cart_hub.config import CartConfig
from cart_hub.state import CartRuntimeState
from cart_hub.workers.limelight_worker import LimelightWorker
from cart_hub.workers.robot_worker import RemoteLogFile, RoboRioSftpAdapter, RobotLogWorker
from frc_match_core import BundleStore, TransferLedger
from frc_match_core.config import LimelightConfig


class _FakeEntry:
    def __init__(self, name: str, size: int = 50_000, mtime: float = 1_750_000_000.0) -> None:
        self.filename = name
        self.attrs = type("Attrs", (), {"size": size, "mtime": mtime, "permissions": 0o100644})()


class _FakeSftp:
    def __init__(self, behavior: dict[str, Any]) -> None:
        self._behavior = behavior

    async def realpath(self, directory: str) -> str:
        val = self._behavior.get(f"realpath:{directory}", directory)
        if isinstance(val, BaseException):
            raise val
        return str(val)

    async def readdir(self, directory: str) -> list[_FakeEntry]:
        val = self._behavior.get(directory, [])
        if isinstance(val, BaseException):
            raise val
        return list(val)

    def exit(self) -> None:
        pass


class _FakeConn:
    def __init__(self, sftp: _FakeSftp) -> None:
        self._sftp = sftp

    async def start_sftp_client(self) -> _FakeSftp:
        return self._sftp

    def close(self) -> None:
        pass


def _make_cart_state(tmp_path: Path, **cfg_overrides: Any) -> CartRuntimeState:
    cfg = CartConfig(
        data_dir=str(tmp_path / "data"),
        log_dir=str(tmp_path / "logs"),
        enable_mdns=False,
        limelight_flush_max_wait=0.0,
        **cfg_overrides,
    )
    store = BundleStore(tmp_path / "data" / "archive")
    ledger = TransferLedger(tmp_path / "data" / "ledger.sqlite3")
    return CartRuntimeState(cfg, store, ledger)


@pytest.mark.asyncio
async def test_roborio_list_logs_skips_missing_dirs_but_propagates_timeout_and_oserror(
    tmp_path: Path,
) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "data"),
        roborio_log_paths=["/U/logs", "/home/lvuser/logs", "/U/ctre-logs"],
    )
    adapter = RoboRioSftpAdapter()

    # Missing optional dirs are skipped while valid dirs are still read
    ok_sftp = _FakeSftp(
        {
            "realpath:/U/logs": asyncssh.SFTPNoSuchFile("missing"),
            "realpath:/U/ctre-logs": asyncssh.SFTPPermissionDenied("denied"),
            "realpath:/home/lvuser/logs": "/home/lvuser/logs",
            "/home/lvuser/logs": [_FakeEntry("FRC_20260401_120000_TXHOU_Q1.wpilog", size=120_000)],
        }
    )

    async def _get_ok(_cfg: CartConfig):
        return _FakeConn(ok_sftp), ok_sftp, True

    adapter._get_sftp = _get_ok  # type: ignore[method-assign]
    found = await adapter.list_logs(cfg)
    assert [f.filename for f in found] == ["FRC_20260401_120000_TXHOU_Q1.wpilog"]

    # SFTPOpUnsupported on realpath falls back to raw directory path
    unsup_sftp = _FakeSftp(
        {
            "realpath:/U/logs": asyncssh.SFTPOpUnsupported("no realpath"),
            "/U/logs": [_FakeEntry("FRC_20260401_120000_TXHOU_Q2.wpilog", size=120_000)],
            "realpath:/home/lvuser/logs": asyncssh.SFTPNoSuchFile("missing"),
            "realpath:/U/ctre-logs": asyncssh.SFTPNoSuchFile("missing"),
        }
    )

    async def _get_unsup(_cfg: CartConfig):
        return _FakeConn(unsup_sftp), unsup_sftp, True

    adapter._get_sftp = _get_unsup  # type: ignore[method-assign]
    found_unsup = await adapter.list_logs(cfg)
    assert [f.filename for f in found_unsup] == ["FRC_20260401_120000_TXHOU_Q2.wpilog"]

    # Timeouts and OSErrors must propagate so Cart never falsely marks robot safe to power off
    for err in (asyncio.TimeoutError("stalled"), OSError("link dropped")):
        bad_sftp = _FakeSftp(
            {
                "realpath:/U/logs": "/U/logs",
                "/U/logs": err,
            }
        )

        async def _get_bad(_cfg: CartConfig, _sftp: _FakeSftp = bad_sftp):
            return _FakeConn(_sftp), _sftp, True

        adapter._get_sftp = _get_bad  # type: ignore[method-assign]
        with pytest.raises(type(err)):
            await adapter.list_logs(cfg)


@pytest.mark.asyncio
async def test_robot_worker_keeps_safe_to_power_off_false_on_sftp_list_timeout(
    tmp_path: Path,
) -> None:
    state = _make_cart_state(tmp_path)
    await state.ledger.init()
    try:

        class _TimeoutAdapter:
            async def is_reachable(self, _cfg: CartConfig) -> bool:
                return True

            def open_session(self, _cfg: CartConfig):
                class _Ctx:
                    async def __aenter__(self_inner):
                        return None

                    async def __aexit__(self_inner, *_args):
                        return False

                return _Ctx()

            async def list_logs(self, _cfg: CartConfig) -> list[RemoteLogFile]:
                raise asyncio.TimeoutError("SFTP readdir timed out")

        worker = RobotLogWorker(state, adapter=_TimeoutAdapter())  # type: ignore[arg-type]
        pulled = await worker.sync_once()
        assert pulled == 0
        assert state.roborio_state.status == "error"
        assert "timed out" in (state.roborio_state.error or "")
        snapshot = await state.build_live_status()
        assert snapshot.robot_safe_to_power_off is False
    finally:
        await state.ledger.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reported_size_mode", ["zero", "mismatched"])
async def test_limelight_downloads_clip_once_when_size_is_zero_or_mismatched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reported_size_mode: str,
) -> None:
    ll_cfg = LimelightConfig(name="limelight-front", host="10.1.18.11", port=5801)
    state = _make_cart_state(tmp_path, limelights=[ll_cfg])
    await state.ledger.init()
    try:
        await state.set_active_event("TXHOU", season_year=2026, source="cart")
        await state.set_manual_match(event_code=None, match_type="Q", match_number=7, season_year=2026)

        clip_name = "ll_20260401_120000.avi"
        clip_bytes = b"RIFF_MOCK_AVI_PAYLOAD" * 64
        reported_size = 0 if reported_size_mode == "zero" else len(clip_bytes) + 512
        download_count = 0

        def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal download_count
            if request.url.path == "/recording-list":
                item: dict[str, Any] = {"video": clip_name, "manifest": None, "bootlog": None}
                if reported_size_mode != "zero":
                    item["size"] = reported_size
                return httpx.Response(200, json=[item])
            if request.url.path == f"/recording/{clip_name}":
                download_count += 1
                return httpx.Response(
                    200,
                    content=clip_bytes,
                    headers={"content-length": str(len(clip_bytes))},
                )
            return httpx.Response(404)

        orig_async_client = httpx.AsyncClient

        def _patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
            kwargs["transport"] = httpx.MockTransport(_handler)
            return orig_async_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", _patched_client)

        worker = LimelightWorker(state)
        assert await worker.sync_limelight(ll_cfg) == 1
        assert await worker.sync_limelight(ll_cfg) == 0
        assert await worker.sync_limelight(ll_cfg) == 0
        assert download_count == 1
    finally:
        await state.ledger.close()


@pytest.mark.asyncio
async def test_limelight_aborts_part_file_on_stream_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ll_cfg = LimelightConfig(name="limelight-back", host="10.1.18.12", port=5801)
    state = _make_cart_state(tmp_path, limelights=[ll_cfg])
    await state.ledger.init()
    try:
        await state.set_active_event("TXHOU", season_year=2026, source="cart")
        await state.set_manual_match(event_code=None, match_type="Q", match_number=8, season_year=2026)

        class _BrokenStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"partial-bytes"
                raise httpx.ReadError("cable pulled")

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/recording-list":
                return httpx.Response(
                    200,
                    json=[{"video": "ll_broken.avi", "size": 1000, "manifest": None, "bootlog": None}],
                )
            if request.url.path == "/recording/ll_broken.avi":
                return httpx.Response(
                    200,
                    stream=_BrokenStream(),
                    headers={"content-length": "1000"},
                )
            return httpx.Response(404)

        orig_async_client = httpx.AsyncClient

        def _patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
            kwargs["transport"] = httpx.MockTransport(_handler)
            return orig_async_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", _patched_client)

        worker = LimelightWorker(state)
        pulled = await worker.sync_limelight(ll_cfg)
        assert pulled == 0
        part_files = list(state.store.root.rglob("*.part"))
        assert part_files == []
    finally:
        await state.ledger.close()
