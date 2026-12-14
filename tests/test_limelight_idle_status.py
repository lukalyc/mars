"""Tests for LimelightWorker idle/disconnect state and robot_card_status."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.config import CartConfig
from cart_hub.state import CartRuntimeState
from cart_hub.workers.limelight_worker import LimelightWorker
from frc_match_core import BundleStore, TransferLedger
from frc_match_core.config import LimelightConfig


async def _make_state(tmp_path: Path) -> tuple[CartRuntimeState, LimelightConfig]:
    ll_cfg = LimelightConfig(name="limelight-front", host="10.1.18.11", port=5807)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    cfg = CartConfig(
        archive_dir=archive_dir,
        data_dir=str(tmp_path / "data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        limelights=[ll_cfg],
    )
    store = BundleStore(cfg.archive_dir)
    ledger = TransferLedger(tmp_path / "cart.db")
    state = CartRuntimeState(cfg, store, ledger)
    return state, ll_cfg


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda req: httpx.ConnectError("connection refused", request=req),
        lambda req: httpx.ReadTimeout("timed out", request=req),
    ],
)
async def test_limelight_unreachable_stays_idle_with_tether_detail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
) -> None:
    state, ll_cfg = await _make_state(tmp_path)
    worker = LimelightWorker(state)

    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        raise exc_factory(request)

    transport = httpx.MockTransport(handler)
    orig_async_client = httpx.AsyncClient

    def patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr("cart_hub.workers.limelight_worker.httpx.AsyncClient", patched_client)

    pulled = await worker.sync_limelight(ll_cfg)
    assert pulled == 0
    # ConnectError/TimeoutException from /recording-list must not fall through to /videolist
    assert requested_urls == [f"http://{ll_cfg.host}:{ll_cfg.port}/recording-list"]

    ll_state = state.limelight_states[ll_cfg.name]
    assert ll_state.status == "idle"
    assert ll_state.connected is False
    assert ll_state.detail == "Waiting for robot tether"

    live = await state.build_live_status()
    assert live.robot_card_status == "idle"


@pytest.mark.asyncio
async def test_limelight_disconnect_resets_cleanly_to_idle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, ll_cfg = await _make_state(tmp_path)
    worker = LimelightWorker(state)

    reachable = True

    def handler(request: httpx.Request) -> httpx.Response:
        if not reachable:
            raise httpx.ConnectError("robot powered off", request=request)
        if request.url.path == "/recording-list":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_async_client = httpx.AsyncClient

    def patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr("cart_hub.workers.limelight_worker.httpx.AsyncClient", patched_client)

    # First poll: Limelight responds with empty recording list
    await worker.sync_limelight(ll_cfg)
    ll_state = state.limelight_states[ll_cfg.name]
    assert ll_state.connected is True
    assert ll_state.status == "complete"
    assert ll_state.detail == "Connected · No recordings"

    # Second poll: robot disconnects / powers off
    reachable = False
    await worker.sync_limelight(ll_cfg)
    assert ll_state.connected is False
    assert ll_state.status == "idle"
    assert ll_state.detail == "Waiting for robot tether"
    assert ll_state.progress_pct == 0.0
    assert ll_state.current_file is None

    live = await state.build_live_status()
    assert live.robot_card_status == "idle"


@pytest.mark.asyncio
async def test_fetch_recordings_falls_back_to_videolist_on_non_200(tmp_path: Path) -> None:
    state, ll_cfg = await _make_state(tmp_path)
    worker = LimelightWorker(state)

    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/recording-list":
            return httpx.Response(404)
        if request.url.path == "/videolist":
            return httpx.Response(200, json=[{"name": "clip1.avi", "size": 1234}])
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        recs = await worker._fetch_recordings(client, f"http://{ll_cfg.host}:{ll_cfg.port}")

    assert requested_paths == ["/recording-list", "/videolist"]
    assert recs == [
        {"video": "clip1.avi", "manifest": None, "bootlog": None, "size": 1234}
    ]
