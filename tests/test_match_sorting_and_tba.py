"""Comprehensive tests for timeline-based sorting, TBA schedule sync, Drive gate, and edit convergence."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import (
    BundleFileEntry,
    EventScheduleSnapshot,
    ShuttleMarker,
    compute_file_sha256,
    decide_file_bundle,
    estimate_schedule_offset_seconds,
    extract_capture_timestamp,
    select_active_event_from_tba,
    tba_event_to_summary,
    tba_match_to_scheduled,
)
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig
from pit_agent.tba_client import TbaScheduleWorker


def _init_shuttle(shuttle_dir: Path) -> None:
    shuttle_dir.mkdir(parents=True, exist_ok=True)
    marker = ShuttleMarker(team_number=118, shuttle_id="test-shuttle")
    (shuttle_dir / ".frc-shuttle.json").write_text(marker.model_dump_json(), encoding="utf-8")


def _make_wpilog_name(dt: datetime, event: str | None = None, match_label: str | None = None) -> str:
    stamp = dt.astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")
    if event and match_label:
        return f"FRC_{stamp}_{event}_{match_label}.wpilog"
    return f"FRC_{stamp}.wpilog"


def test_tba_event_and_match_parsing_and_offset() -> None:
    raw_events = [
        {
            "key": "2026txman",
            "event_code": "txman",
            "name": "FIRST In Texas District Manor Event",
            "short_name": "Manor",
            "year": 2026,
            "start_date": "2026-03-27",
            "end_date": "2026-03-29",
        },
        {
            "key": "2026txhou",
            "event_code": "txhou",
            "name": "Houston Event",
            "year": 2026,
            "start_date": "2026-04-02",
            "end_date": "2026-04-04",
        },
    ]
    events = [e for r in raw_events if (e := tba_event_to_summary(r)) is not None]
    assert len(events) == 2

    # Load-in day (1 day before start) picks Manor
    assert select_active_event_from_tba(events, date(2026, 3, 26)).event_code == "TXMAN"
    # Outside any event -> None (falls back to TEST)
    assert select_active_event_from_tba(events, date(2026, 5, 1)) is None

    qm = tba_match_to_scheduled(
        {
            "key": "2026txman_qm42",
            "comp_level": "qm",
            "match_number": 42,
            "set_number": 1,
            "time": 1_774_790_000,
            "alliances": {"red": {"team_keys": ["frc118", "frc148"]}, "blue": {"team_keys": ["frc254"]}},
        },
        118,
    )
    assert qm is not None
    assert qm.match_label == "Q42"
    assert qm.alliance == "red"

    sf = tba_match_to_scheduled(
        {
            "key": "2026txman_sf3m1",
            "comp_level": "sf",
            "match_number": 1,
            "set_number": 3,
            "alliances": {"blue": {"team_keys": ["frc118"]}},
        },
        118,
    )
    assert sf is not None
    assert sf.match_label == "E3"
    assert sf.display_label == "E3 (SF 3)"

    fin = tba_match_to_scheduled(
        {
            "key": "2026txman_f1m2",
            "comp_level": "f",
            "match_number": 2,
            "set_number": 1,
        },
        118,
    )
    assert fin is not None
    assert fin.match_label == "E15"

    # Event running 45 min behind schedule
    sched_ref = qm.scheduled_time
    assert sched_ref is not None
    offset = estimate_schedule_offset_seconds([qm], {"Q42": sched_ref + timedelta(minutes=45)})
    assert offset == pytest.approx(2700.0)


@pytest.mark.asyncio
async def test_tba_worker_fetches_and_selects_active_event(tmp_path: Path) -> None:
    today = datetime.now().date()
    ev_start = (today - timedelta(days=1)).isoformat()
    ev_end = (today + timedelta(days=1)).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events/2026/simple"):
            return httpx.Response(
                200,
                json=[
                    {
                        "key": "2026txman",
                        "event_code": "txman",
                        "name": "Manor District",
                        "year": 2026,
                        "start_date": ev_start,
                        "end_date": ev_end,
                    }
                ],
            )
        if request.url.path.endswith("/event/2026txman/matches/simple"):
            return httpx.Response(
                200,
                json=[
                    {
                        "key": "2026txman_qm12",
                        "comp_level": "qm",
                        "match_number": 12,
                        "set_number": 1,
                        "time": int(datetime.now(timezone.utc).timestamp()),
                        "alliances": {"red": {"team_keys": ["frc118"]}, "blue": {"team_keys": []}},
                    }
                ],
            )
        return httpx.Response(404)

    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        tba_api_key="secret-tba-key",
        tba_enabled=True,
        active_event_year=2026,
    )
    # Ensure to_public_dict never leaks tba_api_key
    pub = cfg.to_public_dict()
    assert "tba_api_key" not in pub
    assert pub["tba_configured"] is True

    pit = PitAgentController(cfg)
    await pit.initialize()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        worker = TbaScheduleWorker(cfg, pit.store, pit.status, http_client=client)
        snap = await worker.refresh_once(today=today)

    assert snap.active_event_code == "TXMAN"
    assert snap.active_event_source == "tba_auto"
    assert len(snap.matches) == 1
    assert snap.matches[0].match_label == "Q12"


@pytest.mark.asyncio
async def test_timeline_sorting_late_video_back_to_back_bogus_clock_and_replays(
    tmp_path: Path,
) -> None:
    now = datetime.now(timezone.utc)
    t_q38 = now - timedelta(minutes=60)
    t_q42 = now - timedelta(minutes=25)
    t_q42_replay = now - timedelta(minutes=5)

    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        shuttle_mount_paths=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    # Seed Q38, Q42, and Q42 replay FMS logs
    for label, dt in [("Q38", t_q38), ("Q42", t_q42), ("Q42", t_q42_replay)]:
        fname = _make_wpilog_name(dt, "TXMAN", label)
        bdir, manifest, dec = await ctrl.state.resolve_bundle_for_file(
            category="robot_log",
            filename=fname,
            captured_at=dt,
            capture_source="wpilog_filename",
            parsed_wpilog=None,
        )
        from frc_match_core import parse_wpilog_filename

        parsed = parse_wpilog_filename(fname)
        bdir, manifest, dec = await ctrl.state.resolve_bundle_for_file(
            category="robot_log",
            filename=fname,
            captured_at=dt,
            capture_source="wpilog_filename",
            parsed_wpilog=parsed,
        )
        p = bdir / "robot" / fname
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"WPILOG" + os.urandom(128))
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=f"robot/{fname}",
                category="robot_log",
                source_device="roborio",
                original_filename=fname,
                size_bytes=p.stat().st_size,
                sha256=compute_file_sha256(p),
                captured_at=dt,
                sort_confidence=dec.confidence,
                sort_reason=dec.reason,
            ),
        )

    # 1) Late field video filmed during Q38 (60 min ago) arrives now while Q42 is active -> lands in Q38!
    _, m_late, d_late = await ctrl.state.resolve_bundle_for_file(
        category="field_video",
        filename="VID_late.mp4",
        captured_at=t_q38 + timedelta(seconds=90),
        capture_source="mtime",
    )
    assert m_late.bundle_id == "2026_TXMAN_Q38"
    assert d_late.confidence == "auto"

    # 2) Limelight rewind clip filmed during Q42 replay -> lands in Q42!
    ll_name = f"rewind_{(t_q42_replay + timedelta(seconds=60)).strftime('%Y%m%d_%H%M%S')}.avi"
    ll_ts, ll_src = extract_capture_timestamp(ll_name)
    assert ll_src == "limelight_filename"
    _, m_ll, d_ll = await ctrl.state.resolve_bundle_for_file(
        category="limelight_video",
        filename=ll_name,
        captured_at=ll_ts,
        capture_source=ll_src,
    )
    assert m_ll.bundle_id == "2026_TXMAN_Q42"
    assert d_ll.confidence == "auto"

    # 3) Bogus camera clock (year 2020) -> refuses to guess blindly, marks needs_review
    bogus_ts = datetime(2020, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    _, m_bogus, d_bogus = await ctrl.state.resolve_bundle_for_file(
        category="field_video",
        filename="broken_clock.mp4",
        captured_at=bogus_ts,
        capture_source="mtime",
    )
    assert m_bogus.event_code == "UNMATCHED"
    assert d_bogus.confidence == "needs_review"
    assert d_bogus.suggested_match_label == "Q42"

    # 4) Manual match override on Cart does NOT create empty ghost folders on disk
    await ctrl.state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=99)
    assert ctrl.store.get_bundle("2026_TXMAN_Q99") is None
    assert ctrl.state.session.manual_override is True

    # With manual override active, incoming video routes to Q99 as verified
    _, m_ov, d_ov = await ctrl.state.resolve_bundle_for_file(
        category="field_video",
        filename="override_clip.mp4",
        captured_at=now,
        capture_source="mtime",
    )
    assert m_ov.bundle_id == "2026_TXMAN_Q99"
    assert d_ov.confidence == "verified"
    assert d_ov.reason == "Manual match override"


def test_tba_suggestion_when_robot_died_no_fms_log() -> None:
    now = datetime.now(timezone.utc)
    t_video = now - timedelta(minutes=30)
    sched = EventScheduleSnapshot(
        team_number=118,
        season_year=2026,
        active_event_code="TXMAN",
        matches=[
            tba_match_to_scheduled(
                {
                    "key": "2026txman_qm42",
                    "comp_level": "qm",
                    "match_number": 42,
                    "set_number": 1,
                    "time": int(t_video.timestamp()),
                },
                118,
            )  # type: ignore[misc]
        ],
    )
    dec = decide_file_bundle(
        category="field_video",
        filename="dead_robot.mp4",
        captured_at=t_video,
        capture_source="mtime",
        manifests=[],
        active_event_code="TXMAN",
        season_year=2026,
        schedule=sched,
        now=now,
    )
    assert dec.target_kind == "pending"
    assert dec.confidence == "needs_review"
    assert dec.suggested_match_label == "Q42"


@pytest.mark.asyncio
async def test_non_fms_test_run_grouping_drive_gate_and_bidirectional_convergence(
    tmp_path: Path,
) -> None:
    now = datetime.now(timezone.utc)
    t_test = now - timedelta(minutes=2)

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        shuttle_mount_paths=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()

    # Non-FMS .wpilog + .hoot from same test window group into one `test` bundle
    from frc_match_core import parse_wpilog_filename

    test_log_name = _make_wpilog_name(t_test)
    parsed_test = parse_wpilog_filename(test_log_name)
    bdir_test, m_test, _ = await cart_ctrl.state.resolve_bundle_for_file(
        category="robot_log",
        filename=test_log_name,
        captured_at=t_test,
        capture_source="wpilog_filename",
        parsed_wpilog=parsed_test,
    )
    assert m_test.bundle_kind == "test"
    p_log = bdir_test / "robot" / test_log_name
    p_log.parent.mkdir(parents=True, exist_ok=True)
    p_log.write_bytes(b"WPILOG_TEST" + os.urandom(64))
    cart_ctrl.store.record_file(
        bdir_test,
        BundleFileEntry(
            relative_path=f"robot/{test_log_name}",
            category="robot_log",
            source_device="roborio",
            original_filename=test_log_name,
            size_bytes=p_log.stat().st_size,
            sha256=compute_file_sha256(p_log),
            captured_at=t_test,
        ),
    )

    _, m_hoot, _ = await cart_ctrl.state.resolve_bundle_for_file(
        category="hoot_log",
        filename="drive_test.hoot",
        captured_at=t_test + timedelta(seconds=20),
        capture_source="mtime",
    )
    assert m_hoot.bundle_id == m_test.bundle_id
    p_hoot = bdir_test / "robot" / "drive_test.hoot"
    p_hoot.write_bytes(b"HOOT" + os.urandom(64))
    cart_ctrl.store.record_file(
        bdir_test,
        BundleFileEntry(
            relative_path="robot/drive_test.hoot",
            category="hoot_log",
            source_device="roborio",
            original_filename="drive_test.hoot",
            size_bytes=p_hoot.stat().st_size,
            sha256=compute_file_sha256(p_hoot),
            captured_at=t_test + timedelta(seconds=20),
        ),
    )

    # Also create a normal FMS match Q42 with a misplaced video
    q42_dir, q42_m = cart_ctrl.store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=42,
        display_name="Q42",
    )
    v_path = q42_dir / "video" / "field_TXMAN_Q42_clip.mp4"
    v_path.parent.mkdir(parents=True, exist_ok=True)
    v_path.write_bytes(b"MP4DATA" + os.urandom(128))
    cart_ctrl.store.record_file(
        q42_dir,
        BundleFileEntry(
            relative_path="video/field_TXMAN_Q42_clip.mp4",
            category="field_video",
            source_device="tablet",
            original_filename="clip.mp4",
            size_bytes=v_path.stat().st_size,
            sha256=compute_file_sha256(v_path),
            captured_at=now,
            sort_confidence="auto",
        ),
    )

    # Mirror onto Shuttle SSD before moving anything
    shuttle_dir = tmp_path / "shuttle_ssd"
    _init_shuttle(shuttle_dir)
    cart_ctrl.config.shuttle_mount_paths = [str(shuttle_dir)]
    await cart_ctrl.shuttle_worker.mirror_once()

    # Pit syncs from Cart
    uploaded: list[str] = []
    deleted: list[tuple[str, bool]] = []

    async def fake_upload(_local: Path, dest: str) -> None:
        uploaded.append(dest)

    async def fake_delete(dest: str, is_dir: bool) -> None:
        deleted.append((dest, is_dir))

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        rclone_enabled=True,
        scan_system_drives=False,
        extra_shuttle_watch_dirs=[str(shuttle_dir)],
    )
    pit_ctrl = PitAgentController(
        pit_cfg, upload_executor=fake_upload, delete_executor=fake_delete
    )
    await pit_ctrl.initialize()

    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app), base_url="http://cart-hub"
    ) as cart_api:
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)

    # Drain Drive queue: Q42 uploads automatically (Option A), Test Run stays local_only!
    await pit_ctrl.cloud_uploader.drain_queue()
    assert any("2026_TXMAN/Q42/video/field_TXMAN_Q42_clip.mp4" in d for d in uploaded)
    assert not any(m_test.match_dir in d for d in uploaded)

    # Move the misplaced video from Q42 -> Q38 on Pit PC
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pit_app), base_url="http://127.0.0.1:8090"
    ) as pit_api:
        move_res = await pit_api.post(
            "/api/matches/2026_TXMAN_Q42/move-file",
            json={
                "relative_path": "video/field_TXMAN_Q42_clip.mp4",
                "match_label": "Q38",
                "event_code": "TXMAN",
            },
        )
        assert move_res.status_code == 200

        # Reassign Test Run to P3 and approve -> releases to Google Drive!
        re_res = await pit_api.post(
            f"/api/matches/{m_test.bundle_id}/reassign",
            json={"match_label": "P3", "event_code": "TXMAN"},
        )
        assert re_res.status_code == 200

    # Verify Pit triggered remote Drive delete on old Q42 path and queued Q38 + P3!
    assert any("2026_TXMAN/Q42" in d for d, _ in deleted)
    await pit_ctrl.cloud_uploader.drain_queue()
    assert any("2026_TXMAN/Q38/video/field_TXMAN_Q42_clip.mp4" in d for d in uploaded)
    assert any("2026_TXMAN/P3/robot/drive_test.hoot" in d for d in uploaded)

    # Next Cart sync pushes Pit's edits to Cart -> Cart converges to Q38 + P3!
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app), base_url="http://cart-hub"
    ) as cart_api:
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)

    assert cart_ctrl.store.get_bundle("2026_TXMAN_Q42") is None
    assert cart_ctrl.store.get_bundle("2026_TXMAN_Q38") is not None
    assert cart_ctrl.store.get_bundle("2026_TXMAN_P3") is not None

    # Re-scanning old Shuttle SSD must NOT resurrect Q42 on Pit!
    await pit_ctrl.shuttle_watcher.scan_once()
    assert pit_ctrl.store.get_bundle("2026_TXMAN_Q42") is None
    assert pit_ctrl.store.get_bundle(m_test.bundle_id) is None


@pytest.mark.asyncio
async def test_new_endpoints_security_and_tba_key_redaction(tmp_path: Path) -> None:
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        pairing_token="pair-secret",
        limelights=[],
        shuttle_mount_paths=[],
        scan_system_drives=False,
        enable_mdns=False,
    )
    cart_ctrl = CartHubController(cart_cfg)
    await cart_ctrl.initialize()
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)

    # Non-loopback client cannot hit new kiosk_only endpoints
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("10.1.18.50", 51234)),
        base_url="http://10.1.18.250",
    ) as remote_api:
        assert (
            await remote_api.post("/api/session/event", json={"event_code": "TXMAN"})
        ).status_code == 403
        assert (await remote_api.post("/api/session/override/clear")).status_code == 403
        assert (await remote_api.post("/api/schedule", json={})).status_code == 403
        assert (await remote_api.get("/api/edits?role=pit")).status_code == 403

    # Pit config & diagnostics never leak tba_api_key
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        tba_api_key="super-secret-tba-token",
        enable_mdns=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pit_app), base_url="http://127.0.0.1:8090"
    ) as pit_api:
        cfg_res = await pit_api.get("/api/config")
        assert cfg_res.status_code == 200
        assert "super-secret-tba-token" not in cfg_res.text
        assert cfg_res.json()["tba_configured"] is True

        diag_res = await pit_api.get("/api/diagnostics/bundle")
        assert diag_res.status_code == 200
        assert "super-secret-tba-token" not in diag_res.text
