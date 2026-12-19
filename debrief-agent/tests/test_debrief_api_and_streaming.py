"""Tests for Debrief Agent loopback Video Browser API, sorting, SSE updates, and Byte-Range streaming."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from debrief_agent.app import DebriefAgentController, create_app
from debrief_agent.config import DebriefConfig
from frc_match_core import BundleFileEntry, compute_file_sha256

LOOPBACK = ("127.0.0.1", 52222)
REMOTE = ("10.1.18.99", 52222)


def _seed_file(
    ctrl: DebriefAgentController,
    *,
    event_code: str,
    match_type: str | None,
    match_number: int | None,
    display_name: str,
    rel_path: str,
    category: str,
    content: bytes,
    created_at: datetime,
    bundle_kind: str = "match",
    match_dir: str | None = None,
    bundle_id: str | None = None,
) -> Path:
    bdir, _ = ctrl.store.ensure_bundle(
        event_code=event_code,
        season_year=2026,
        match_type=match_type,
        match_number=match_number,
        display_name=display_name,
        match_dir=match_dir,
        bundle_id=bundle_id,
        bundle_kind=bundle_kind,  # type: ignore[arg-type]
        drive_approval="local_only" if bundle_kind != "match" else "auto",
    )
    dest = bdir / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    manifest = ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path=rel_path,
            category=category,  # type: ignore[arg-type]
            source_device="test",
            original_filename=Path(rel_path).name,
            size_bytes=len(content),
            sha256=compute_file_sha256(dest),
            captured_at=created_at,
            ingested_at=created_at,
        ),
        reset_downstream_sync=False,
    )
    manifest.created_at = created_at
    ctrl.store.save_manifest(bdir, manifest)
    return dest


@pytest.mark.asyncio
async def test_loopback_only_guard_blocks_remote_peers(tmp_path: Path) -> None:
    cfg = DebriefConfig(
        archive_root=str(tmp_path / "archive"),
        data_dir=str(tmp_path / "state"),
    )
    app = create_app(cfg, start_workers=False)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=REMOTE), base_url="http://127.0.0.1:8095"
    ) as remote_api:
        assert (await remote_api.get("/api/health")).status_code == 403
        assert (await remote_api.get("/api/events")).status_code == 403

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=LOOPBACK), base_url="http://127.0.0.1:8095"
    ) as local_api:
        r = await local_api.get("/api/health")
        assert r.status_code == 200
        assert r.json()["service"] == "debrief-agent"


@pytest.mark.asyncio
async def test_events_matches_sorting_source_classification_and_video_range_streaming(
    tmp_path: Path,
) -> None:
    cfg = DebriefConfig(
        archive_root=str(tmp_path / "archive"),
        data_dir=str(tmp_path / "state"),
    )
    ctrl = DebriefAgentController(cfg)
    app = create_app(cfg, start_workers=False, controller=ctrl)

    t0 = datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc)
    field_bytes = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    _seed_file(
        ctrl,
        event_code="Manor",
        match_type="Q",
        match_number=42,
        display_name="Q42",
        rel_path="video/field_q42.mp4",
        category="field_video",
        content=field_bytes,
        created_at=t0,
    )
    _seed_file(
        ctrl,
        event_code="Manor",
        match_type="Q",
        match_number=42,
        display_name="Q42",
        rel_path="limelight/limelight-front/clip.mp4",
        category="limelight_video",
        content=b"LL_FRONT_MP4",
        created_at=t0,
    )
    _seed_file(
        ctrl,
        event_code="Manor",
        match_type="Q",
        match_number=42,
        display_name="Q42",
        rel_path="limelight/limelight-front/clip.avi",
        category="limelight_video",
        content=b"LL_FRONT_AVI_RAW",
        created_at=t0,
    )
    _seed_file(
        ctrl,
        event_code="Manor",
        match_type="Q",
        match_number=42,
        display_name="Q42",
        rel_path="limelight/limelight-back/clip.avi",
        category="limelight_video",
        content=b"LL_BACK_AVI_ONLY",
        created_at=t0,
    )
    _seed_file(
        ctrl,
        event_code="Manor",
        match_type="Q",
        match_number=42,
        display_name="Q42",
        rel_path="robot/FRC_20260401_140000_TXMAN_Q42.wpilog",
        category="robot_log",
        content=b"WPILOG_BYTES",
        created_at=t0,
    )
    _seed_file(
        ctrl,
        event_code="Manor",
        match_type="E",
        match_number=1,
        display_name="E1",
        rel_path="video/field_e1.mp4",
        category="field_video",
        content=b"E1_BYTES",
        created_at=t0 + timedelta(hours=2),
    )
    # Seed a Test_* run and prior event -> Test_* must NEVER appear in API
    _seed_file(
        ctrl,
        event_code="Manor",
        match_type=None,
        match_number=None,
        display_name="Test_20260401_150000",
        rel_path="video/test_clip.mp4",
        category="field_video",
        content=b"TEST_VIDEO",
        created_at=t0 + timedelta(hours=1),
        bundle_kind="test",
        match_dir="Test_20260401_150000",
        bundle_id="2026_Manor_Test_20260401_150000",
    )
    _seed_file(
        ctrl,
        event_code="TXHOU",
        match_type="Q",
        match_number=5,
        display_name="Q5",
        rel_path="video/houston_q5.mp4",
        category="field_video",
        content=b"HOUSTON_VIDEO",
        created_at=t0 - timedelta(days=7),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=LOOPBACK), base_url="http://127.0.0.1:8095"
    ) as api:
        ev_res = await api.get("/api/events")
        assert ev_res.status_code == 200
        events = ev_res.json()["events"]
        assert [e["event_dir"] for e in events] == ["2026_Manor", "2026_TXHOU"]
        # Manor should count E1 + Q42 = 2 matches (Test_* excluded)
        assert events[0]["match_count"] == 2

        newest_res = await api.get("/api/events/2026_Manor/matches", params={"sort": "newest"})
        assert [m["display_name"] for m in newest_res.json()["matches"]] == ["E1", "Q42"]

        match_order_res = await api.get("/api/events/2026_Manor/matches", params={"sort": "match"})
        assert [m["display_name"] for m in match_order_res.json()["matches"]] == ["Q42", "E1"]

        q42 = match_order_res.json()["matches"][0]
        assert q42["has_robot_logs"] is True
        # Should include Field Video, Limelight Front (.mp4 only, .avi hidden!), and Limelight Back (.avi fallback)
        labels = [v["source_label"] for v in q42["videos"]]
        assert labels == ["Field Video", "Limelight Back", "Limelight Front"]
        assert q42["videos"][0]["playable"] is True
        assert q42["videos"][1]["is_avi_only"] is True
        assert q42["videos"][2]["filename"] == "clip.mp4"

        # Full GET + 206 Range + Suffix Range + HEAD + 416 + security 404 checks
        video_url = q42["videos"][0]["url"]
        full_r = await api.get(video_url)
        assert full_r.status_code == 200
        assert full_r.headers["accept-ranges"] == "bytes"
        assert full_r.content == field_bytes

        range_r = await api.get(video_url, headers={"Range": "bytes=2-11"})
        assert range_r.status_code == 206
        assert range_r.headers["content-range"] == f"bytes 2-11/{len(field_bytes)}"
        assert range_r.content == field_bytes[2:12]

        suffix_r = await api.get(video_url, headers={"Range": "bytes=-5"})
        assert suffix_r.status_code == 206
        assert suffix_r.content == field_bytes[-5:]

        head_r = await api.head(video_url, headers={"Range": "bytes=0-3"})
        assert head_r.status_code == 206
        assert head_r.headers["content-length"] == "4"
        assert head_r.content == b""

        bad_range = await api.get(video_url, headers={"Range": "bytes=999-1000"})
        assert bad_range.status_code == 416

        # Non-video .wpilog and manifest.json and traversal MUST return 404
        assert (
            await api.get("/api/video/2026_Manor_Q42/robot/FRC_20260401_140000_TXMAN_Q42.wpilog")
        ).status_code == 404
        assert (await api.get("/api/video/2026_Manor_Q42/manifest.json")).status_code == 404
        assert (await api.get("/api/video/2026_Manor_Q42/../../etc/passwd")).status_code == 404
        assert (
            await api.get("/api/video/2026_Manor_Test_20260401_150000/video/test_clip.mp4")
        ).status_code == 404


@pytest.mark.asyncio
async def test_sse_stream_emits_ready_and_catalog_updated_events(tmp_path: Path) -> None:
    import asyncio
    import contextlib
    import socket

    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    cfg = DebriefConfig(
        archive_root=str(tmp_path / "archive"),
        data_dir=str(tmp_path / "state"),
        player_host="127.0.0.1",
        player_port=port,
    )
    ctrl = DebriefAgentController(cfg)
    app = create_app(cfg, start_workers=False, controller=ctrl)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    srv.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
    srv_task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.05)

    received: list[str] = []
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as api:
            async with api.stream("GET", "/api/stream") as stream:
                lines_iter = stream.aiter_lines()
                first = await asyncio.wait_for(anext(lines_iter), timeout=2.0)
                second = await asyncio.wait_for(anext(lines_iter), timeout=2.0)
                await asyncio.wait_for(anext(lines_iter), timeout=2.0)  # blank separator
                received.extend([first, second])

                ctrl.notify_catalog_changed()
                ev_line = await asyncio.wait_for(anext(lines_iter), timeout=2.0)
                data_line = await asyncio.wait_for(anext(lines_iter), timeout=2.0)
                await asyncio.wait_for(anext(lines_iter), timeout=2.0)  # blank separator
                received.extend([ev_line, data_line])

                ctrl.notify_status_changed()
                st_ev_line = await asyncio.wait_for(anext(lines_iter), timeout=2.0)
                st_data_line = await asyncio.wait_for(anext(lines_iter), timeout=2.0)
                received.extend([st_ev_line, st_data_line])
    finally:
        ctrl.close_sse_subscribers()
        srv.should_exit = True
        await asyncio.wait_for(srv_task, timeout=5.0)

    assert "event: ready" in received[0]
    assert "event: catalog_updated" in received[2]
    assert "event: status_updated" in received[4]


@pytest.mark.asyncio
async def test_diagnostics_bundle_video_cache_headers_and_missing_file_filtering(tmp_path: Path) -> None:
    import hashlib

    from frc_match_core import BundleFileEntry

    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "debrief-agent.log").write_text("line1\nline2\n", encoding="utf-8")

    cfg = DebriefConfig(
        archive_root=str(tmp_path / "archive"),
        data_dir=str(tmp_path / "state"),
        log_dir=str(log_dir),
        player_host="127.0.0.1",
    )
    ctrl = DebriefAgentController(cfg)
    bdir, _m = ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=12,
        display_name="Q12",
        event_dir="2026_Manor",
        match_dir="Q12",
        bundle_id="2026_Manor_Q12",
        bundle_kind="match",
    )
    vid_bytes = b"0123456789ABCDEF" * 64
    vid_path = bdir / "video" / "field.mp4"
    vid_path.parent.mkdir(parents=True, exist_ok=True)
    vid_path.write_bytes(vid_bytes)
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="video/field.mp4",
            category="field_video",
            source_device="camera",
            original_filename="field.mp4",
            size_bytes=len(vid_bytes),
            sha256=hashlib.sha256(vid_bytes).hexdigest(),
        ),
    )
    # Record a ghost entry that does not exist on disk
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="video/missing.mp4",
            category="field_video",
            source_device="camera",
            original_filename="missing.mp4",
            size_bytes=123,
            sha256=hashlib.sha256(b"missing").hexdigest(),
        ),
    )

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51234))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        diag = await api.get("/api/diagnostics/bundle")
        assert diag.status_code == 200
        djson = diag.json()
        assert djson["service"] == "debrief-agent"
        assert "line1" in djson["log_tail"]
        assert "line2" in djson["log_tail"]

        events_resp = await api.get("/api/events")
        assert events_resp.status_code == 200
        assert events_resp.json()["events"][0]["video_count"] == 1

        matches = await api.get("/api/events/2026_Manor/matches")
        assert matches.status_code == 200
        videos = matches.json()["matches"][0]["videos"]
        assert [v["filename"] for v in videos] == ["field.mp4"]

        vresp = await api.get("/api/video/2026_Manor_Q12/video/field.mp4", headers={"Range": "bytes=0-15"})
        assert vresp.status_code == 206
        assert "etag" in vresp.headers
        assert "last-modified" in vresp.headers
        assert vresp.headers["cache-control"] == "private, no-cache"

        full_resp = await api.get("/api/video/2026_Manor_Q12/video/field.mp4")
        assert full_resp.status_code == 200
        etag = full_resp.headers["etag"]
        last_mod = full_resp.headers["last-modified"]
        assert (
            await api.get(
                "/api/video/2026_Manor_Q12/video/field.mp4", headers={"If-None-Match": etag}
            )
        ).status_code == 304
        assert (
            await api.get(
                "/api/video/2026_Manor_Q12/video/field.mp4",
                headers={"If-Modified-Since": last_mod},
            )
        ).status_code == 304
