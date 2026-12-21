"""Tests for backfill behavior: keep the newest match's Cart status and yield to newly arrived matches."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from debrief_agent.config import DebriefConfig
from debrief_agent.sync import DebriefSyncEngine
from fastapi import FastAPI, Request, Response
from frc_match_core import BundleFileEntry, MatchManifest

GIB = 1024**3
T0 = datetime(2026, 4, 2, 16, 0, tzinfo=timezone.utc)


def _payload(rel_path: str) -> bytes:
    return rel_path.encode() * 64


def _match(number: int, *names: str) -> MatchManifest:
    rels = [f"video/{name}.mp4" for name in (names or (f"q{number}",))]
    stamp = T0 + timedelta(minutes=number)
    return MatchManifest(
        bundle_id=f"2026_Manor_Q{number}",
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=number,
        display_name=f"Q{number}",
        event_dir="2026_Manor",
        match_dir=f"Q{number}",
        created_at=stamp,
        updated_at=stamp,
        files=[
            BundleFileEntry(
                relative_path=rel,
                category="field_video",
                source_device="camera",
                original_filename=Path(rel).name,
                size_bytes=len(_payload(rel)),
                sha256=hashlib.sha256(_payload(rel)).hexdigest(),
            )
            for rel in rels
        ],
    )


class FakeCart:
    """In-memory Cart Hub whose file downloads each advance a fake clock by 10 seconds."""

    def __init__(self, *manifests: MatchManifest) -> None:
        self.manifests = list(manifests)
        self.pending_transcode = ""
        self.bundles_status = 200
        self.clock = 1000.0
        self.log: list[tuple[str, Any]] = []
        self.on_download: Callable[[str], None] = lambda _rel: None
        self.app = FastAPI()

        @self.app.get("/api/bundles")
        def _bundles() -> Response:
            if self.bundles_status != 200:
                return Response(status_code=self.bundles_status)
            return Response(
                content=json.dumps([m.model_dump(mode="json") for m in self.manifests]),
                media_type="application/json",
                headers={
                    "X-Cart-Active-Event": "2026_Manor",
                    "X-Cart-Transcode-Pending-Bundles": self.pending_transcode,
                },
            )

        @self.app.get("/api/bundles/{bundle_id}/files/{rel_path:path}")
        def _file(bundle_id: str, rel_path: str) -> Response:
            self.log.append(("get", Path(rel_path).stem))
            self.clock += 10.0
            self.on_download(rel_path)
            return Response(content=_payload(rel_path), media_type="video/mp4")

        @self.app.post("/api/debrief/heartbeat")
        async def _heartbeat(req: Request) -> dict[str, str]:
            self.log.append(("heartbeat", await req.json()))
            return {"status": "ok"}

        @self.app.post("/api/debrief/ack")
        async def _ack(req: Request) -> dict[str, str]:
            self.log.append(("ack", (await req.json())["bundle_id"]))
            return {"status": "ok"}

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://cart")

    def downloads(self) -> list[str]:
        return [value for kind, value in self.log if kind == "get"]

    def heartbeats_after_download_of(self, name: str) -> list[dict[str, Any]]:
        start = self.log.index(("get", name)) + 1
        return [value for kind, value in self.log[start:] if kind == "heartbeat"]


def _engine(tmp_path: Path, cart: FakeCart) -> DebriefSyncEngine:
    return DebriefSyncEngine(
        DebriefConfig(
            archive_root=str(tmp_path / "archive"),
            data_dir=str(tmp_path / "state"),
            cart_url="http://cart",
            auto_configure_usb_nic=False,
        ),
        disk_usage_fn=lambda _path: (500 * GIB, 100 * GIB, 400 * GIB),
        monotonic_fn=lambda: cart.clock,
    )


@pytest.mark.asyncio
async def test_backfill_keeps_reporting_newest_match_ready(tmp_path: Path) -> None:
    cart = FakeCart(_match(10), _match(42))
    async with cart.client() as api:
        await _engine(tmp_path, cart).sync_once(http_client=api)

    assert cart.downloads() == ["q42", "q10"]
    # Heartbeats must continue during backfill, or Cart marks the laptop unplugged after 12s.
    after_ack = cart.log[cart.log.index(("ack", "2026_Manor_Q42")) + 1 :]
    backfill_heartbeats = [value for kind, value in after_ack if kind == "heartbeat"]
    assert backfill_heartbeats
    assert {(h["status"], h["synced_bundle_id"]) for h in backfill_heartbeats} == {
        ("ready", "2026_Manor_Q42")
    }


@pytest.mark.asyncio
async def test_backfill_does_not_report_ready_while_newest_is_transcoding(tmp_path: Path) -> None:
    cart = FakeCart(_match(10), _match(42))
    cart.pending_transcode = "2026_Manor_Q42"
    async with cart.client() as api:
        await _engine(tmp_path, cart).sync_once(http_client=api)

    assert cart.downloads() == ["q42", "q10"]
    assert {
        (h["status"], h["synced_bundle_id"]) for h in cart.heartbeats_after_download_of("q42")
    } == {("syncing", "2026_Manor_Q42")}


@pytest.mark.asyncio
async def test_backfill_yields_to_match_that_arrives_mid_backfill(tmp_path: Path) -> None:
    cart = FakeCart(_match(8), _match(9), _match(10), _match(42))

    def _q43_arrives(rel_path: str) -> None:
        if rel_path == "video/q10.mp4":
            cart.manifests.append(_match(43))

    cart.on_download = _q43_arrives
    engine = _engine(tmp_path, cart)
    async with cart.client() as api:
        await engine.sync_once(http_client=api)
        await engine.sync_once(http_client=api)

    assert cart.downloads() == ["q42", "q10", "q43", "q9", "q8"]


@pytest.mark.asyncio
async def test_backfill_yields_between_files_of_one_older_match(tmp_path: Path) -> None:
    cart = FakeCart(_match(10, "q10a", "q10b"), _match(42))

    def _q43_arrives(rel_path: str) -> None:
        if rel_path == "video/q10a.mp4":
            cart.manifests.append(_match(43))

    cart.on_download = _q43_arrives
    engine = _engine(tmp_path, cart)
    async with cart.client() as api:
        await engine.sync_once(http_client=api)
        await engine.sync_once(http_client=api)

    assert cart.downloads() == ["q42", "q10a", "q43", "q10b"]


@pytest.mark.asyncio
async def test_backfill_yields_when_newest_match_gains_a_file(tmp_path: Path) -> None:
    cart = FakeCart(_match(9), _match(10), _match(42))

    def _late_video_arrives(rel_path: str) -> None:
        if rel_path == "video/q10.mp4":
            cart.manifests[-1] = _match(42, "q42", "q42late")

    cart.on_download = _late_video_arrives
    engine = _engine(tmp_path, cart)
    async with cart.client() as api:
        await engine.sync_once(http_client=api)
        await engine.sync_once(http_client=api)

    assert cart.downloads() == ["q42", "q10", "q42late", "q9"]


@pytest.mark.asyncio
async def test_backfill_finishes_in_one_pass_when_cart_is_unchanged(tmp_path: Path) -> None:
    cart = FakeCart(_match(8), _match(9), _match(10), _match(42))
    async with cart.client() as api:
        assert await _engine(tmp_path, cart).sync_once(http_client=api) == 4
    assert cart.downloads() == ["q42", "q10", "q9", "q8"]


@pytest.mark.asyncio
async def test_cart_error_during_backfill_recheck_keeps_laptop_ready(tmp_path: Path) -> None:
    cart = FakeCart(_match(9), _match(10), _match(42))

    def _cart_list_breaks(rel_path: str) -> None:
        if rel_path == "video/q10.mp4":
            cart.bundles_status = 500

    cart.on_download = _cart_list_breaks
    engine = _engine(tmp_path, cart)
    async with cart.client() as api:
        await engine.sync_once(http_client=api)

    assert engine.link_state == "docked_ready"
    assert cart.downloads() == ["q42", "q10", "q9"]


@pytest.mark.asyncio
async def test_newest_match_ignores_bookkeeping_updates_to_older_matches(tmp_path: Path) -> None:
    # Cart rewrites updated_at whenever Pit or the shuttle SSD finishes copying a match.
    old = _match(10)
    old.updated_at = T0 + timedelta(hours=5)
    cart = FakeCart(old, _match(42))
    async with cart.client() as api:
        await _engine(tmp_path, cart).sync_once(http_client=api)

    assert cart.downloads() == ["q42", "q10"]
    assert [value for kind, value in cart.log if kind == "ack"] == ["2026_Manor_Q42"]
