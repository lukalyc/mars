"""Tests for Competition-in-a-Box Simulator, Fake TBA v3, and local mock Drive."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shlex
from datetime import datetime, timezone
from pathlib import Path

import asyncssh
import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from cart_hub.workers.robot_worker import RoboRioSftpAdapter
from debrief_agent.app import DebriefAgentController
from debrief_agent.app import create_app as create_debrief_app
from debrief_agent.config import DebriefConfig
from fastapi import FastAPI, HTTPException
from frc_match_core import BundleFileEntry, compute_file_sha256, inspect_wpilog
from frc_match_core.models import utc_now
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig
from pit_agent.tba_client import TbaScheduleWorker

from tools import run_hw_tests
from tools.competition_sim import DRILL_CATALOG, CompetitionSimulator, create_sim_app
from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_roborio_sftp import MockRoboRioServer


@pytest.mark.asyncio
async def test_local_mock_drive_upload_and_delete(tmp_path: Path) -> None:
    mock_drive = tmp_path / "mock_drive"
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        rclone_enabled=True,
        rclone_remote=f"local:{mock_drive}",
        rclone_root_folder="FRC_MatchData_TEST",
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    try:
        assert pit_ctrl.cloud_uploader.is_rclone_available() is True

        # 1) Normal FMS match -> auto-uploads to local mock Drive
        bdir, manifest = pit_ctrl.store.ensure_bundle(
            event_code="TXSIM",
            season_year=2026,
            match_type="Q",
            match_number=42,
            display_name="Q42",
        )
        log_path = bdir / "robot" / "FRC_20260329_143001_TXSIM_Q42.wpilog"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(b"WPILOG_DATA" + os.urandom(64))
        manifest = pit_ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path="robot/FRC_20260329_143001_TXSIM_Q42.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename=log_path.name,
                size_bytes=log_path.stat().st_size,
                sha256=compute_file_sha256(log_path),
            ),
        )

        # 2) Test Run -> local_only, must NOT upload to local mock Drive
        tdir, tmanifest = pit_ctrl.store.ensure_bundle(
            event_code="TXSIM",
            season_year=2026,
            match_type=None,
            match_number=None,
            display_name="Test 03-29 14:00",
            event_dir="2026_TXSIM",
            match_dir="Test_20260329_140000",
            bundle_kind="test",
        )
        t_path = tdir / "robot" / "FRC_20260329_140000.wpilog"
        t_path.parent.mkdir(parents=True, exist_ok=True)
        t_path.write_bytes(b"WPILOG_TEST" + os.urandom(64))
        tmanifest = pit_ctrl.store.record_file(
            tdir,
            BundleFileEntry(
                relative_path="robot/FRC_20260329_140000.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename=t_path.name,
                size_bytes=t_path.stat().st_size,
                sha256=compute_file_sha256(t_path),
            ),
        )

        await pit_ctrl.cloud_uploader.enqueue_bundle(bdir, manifest)
        await pit_ctrl.cloud_uploader.enqueue_bundle(tdir, tmanifest)
        await pit_ctrl.cloud_uploader.drain_queue()

        uploaded_log = (
            mock_drive
            / "FRC_MatchData_TEST"
            / "2026_TXSIM"
            / "Q42"
            / "robot"
            / "FRC_20260329_143001_TXSIM_Q42.wpilog"
        )
        assert uploaded_log.is_file()
        assert not (mock_drive / "FRC_MatchData_TEST" / "2026_TXSIM" / "Test_20260329_140000").exists()

        # Delete Q42 via Pit API -> local mock Drive copy must be purged!
        pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pit_app), base_url="http://127.0.0.1:8090"
        ) as pit_api:
            del_res = await pit_api.delete("/api/matches/2026_TXSIM_Q42")
            assert del_res.status_code == 200

        assert not uploaded_log.exists()
    finally:
        await pit_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_pit_tba_worker_against_competition_sim_fake_tba(tmp_path: Path) -> None:
    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
    )
    sim_app = create_sim_app(sim)

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        tba_api_key="sim-drill-key",
        tba_base_url="http://sim/api/v3",
        tba_enabled=True,
        active_event_year=datetime.now(timezone.utc).year,
        enable_mdns=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=sim_app), base_url="http://sim"
        ) as sim_client:
            worker = TbaScheduleWorker(pit_ctrl.config, pit_ctrl.store, pit_ctrl.status, http_client=sim_client)
            snap = await worker.refresh_once()
            assert snap.active_event_code == "TXSIM"
            assert len(snap.matches) == 10

            # Publish playoffs -> 2 new elimination matches appear
            sim.playoffs_published = True
            snap2 = await worker.refresh_once()
            assert len(snap2.matches) == 12

            # Take fake TBA offline (503) -> keeps cached schedule + records error cleanly
            sim.tba_online = False
            snap3 = await worker.refresh_once()
            assert snap3.active_event_code == "TXSIM"
            assert len(snap3.matches) == 12
            assert snap3.last_error is not None
    finally:
        await pit_ctrl.ledger.close()


@pytest.mark.asyncio
async def test_competition_sim_drills_end_to_end_with_cart_and_pit(tmp_path: Path) -> None:
    mock_drive = tmp_path / "mock_drive"
    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
        rio_host="127.0.0.1",
        rio_port=0,
        ll_front_port=0,
        ll_back_port=0,
        mock_drive_dir=mock_drive,
    )

    # Start simulator sub-servers on ephemeral ports
    await sim.set_robot_connected(True)
    assert sim._rio_server is not None
    assert sim._ll_front_server is not None

    cart_ctrl: CartHubController | None = None
    pit_ctrl: PitAgentController | None = None
    try:
        cart_cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host="127.0.0.1",
            roborio_port=sim._rio_server.port,
            limelights=[],
            media_watch_dirs=[str(sim.media_staging_dir)],
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            auto_pull_non_fms_logs=True,
        )
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()

        pit_cfg = PitConfig(
            archive_root=str(tmp_path / "pit_archive"),
            data_dir=str(tmp_path / "pit_data"),
            enable_mdns=False,
            rclone_enabled=True,
            rclone_remote=f"local:{mock_drive}",
            rclone_root_folder="FRC_MatchData_TEST",
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()

        year = datetime.now(timezone.utc).year
        # Drill 3a + 3b: Video before robot -> staged -> robot lands -> assign to Q14
        await cart_ctrl.state.set_active_event("TXSIM", season_year=year, source="pit")
        await cart_ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=14)
        await sim.run_drill("video_before_robot", camera_target="staging")
        assert await cart_ctrl.media_worker.sync_once() == 1

        await sim.run_drill("video_before_robot_land_rio", camera_target="staging")
        assert await cart_ctrl.robot_worker.sync_once() >= 1
        q14 = cart_ctrl.store.get_bundle(f"{year}_TXSIM_Q14") or next(
            (
                (cart_ctrl.store.bundle_path(m.event_dir, m.match_dir), m)
                for m in cart_ctrl.store.list_bundles()
                if m.display_name == "Q14"
            ),
            None,
        )
        assert q14 is not None
        assert {f.category for f in q14[1].files} >= {"robot_log", "field_video"}

        # Drill 4: Broken camera clock -> staged/unsorted (not uploaded to Drive)
        await sim.run_drill("bogus_clock", camera_target="staging")
        clips = await cart_ctrl.media_worker.list_all_clips()
        bogus_clip = next(c for c in clips if "20200101" in c.filename)
        assert await cart_ctrl.media_worker.sync_once(force_clip_ids=[bogus_clip.clip_id]) == 1

        # Drill 7: Non-FMS Test Run -> local_only under 2026_TXSIM/Test_* (not uploaded to Drive)
        await sim.run_drill("non_fms_test_run", camera_target="staging")
        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        assert await cart_ctrl.robot_worker.sync_once() >= 1

        # Sync Cart -> Pit and drain local mock Drive
        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app), base_url="http://cart-hub"
        ) as cart_api:
            await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)

        assert any(
            m.bundle_kind == "test" and m.event_dir == f"{year}_TXSIM" and m.match_dir.startswith("Test_")
            for m in pit_ctrl.store.list_bundles()
        )
        await pit_ctrl.cloud_uploader.drain_queue()
        drive_root = mock_drive / "FRC_MatchData_TEST"
        assert (drive_root / f"{year}_TXSIM" / "Q14").is_dir()
        assert not (drive_root / "_UNSORTED").exists()
        assert not (drive_root / "_STAGING").exists()
        assert not (drive_root / "UNMATCHED").exists()
    finally:
        if pit_ctrl is not None:
            await pit_ctrl.ledger.close()
        if cart_ctrl is not None:
            await cart_ctrl.ledger.close()
        await sim.set_robot_connected(False)


@pytest.mark.asyncio
async def test_create_sim_app_auto_connect_robot_runs_in_lifespan(tmp_path: Path) -> None:
    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
        rio_host="127.0.0.1",
        rio_port=0,
        ll_front_port=0,
        ll_back_port=0,
    )
    sim_app = create_sim_app(sim, auto_connect_robot=True)
    assert sim.robot_connected is False
    async with sim_app.router.lifespan_context(sim_app):
        assert sim.robot_connected is True
        assert sim._rio_server is not None and sim._rio_server.port > 0
        assert sim._ll_front_server is not None and sim._ll_front_server.port > 0
        assert sim._ll_back_server is not None and sim._ll_back_server.port > 0
    assert sim.robot_connected is False
    assert sim._rio_server is None


@pytest.mark.asyncio
async def test_deliver_field_video_raises_on_cart_http_error(tmp_path: Path) -> None:
    fail_app = FastAPI()

    @fail_app.post("/api/media/upload")
    @fail_app.post("/api/media/push")
    async def reject_upload() -> dict[str, str]:
        raise HTTPException(status_code=403, detail="Forbidden")

    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
        cart_url="http://cart.fail",
    )

    real_async_client = httpx.AsyncClient

    class _MockHttpClient(real_async_client):
        def __init__(self, *args: object, **kwargs: object) -> None:
            kwargs.pop("transport", None)
            super().__init__(transport=httpx.ASGITransport(app=fail_app), *args, **kwargs)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("tools.competition_sim.httpx.AsyncClient", _MockHttpClient)
        with pytest.raises(httpx.HTTPStatusError):
            await sim._deliver_field_video("cart_http", "Q1", datetime.now(timezone.utc))


def test_competition_sim_generate_wpilog_produces_valid_wpilog(tmp_path: Path) -> None:
    sim = CompetitionSimulator(work_dir=tmp_path / "sim", real_logs_dir=None)
    now = datetime.now(timezone.utc)

    fms_log = sim.generate_wpilog("Q1", now)
    assert fms_log.stat().st_size >= 50_000
    fms_info = inspect_wpilog(fms_log)
    assert fms_info.valid_wpilog is True
    assert fms_info.was_enabled is True
    assert fms_info.fms_attached is True

    test_log = sim.generate_wpilog(None, now)
    assert test_log.stat().st_size >= 50_000
    test_info = inspect_wpilog(test_log)
    assert test_info.valid_wpilog is True
    assert test_info.was_enabled is True
    assert test_info.fms_attached is False

    disabled_log = sim.generate_wpilog(None, now, enabled=False)
    assert disabled_log.stat().st_size >= 50_000
    disabled_info = inspect_wpilog(disabled_log)
    assert disabled_info.valid_wpilog is True
    assert disabled_info.was_enabled is False
    assert disabled_info.fms_attached is False


@pytest.mark.asyncio
async def test_competition_sim_verify_live_stack_v12_without_tba(tmp_path: Path) -> None:
    cart_app = FastAPI()
    pit_app = FastAPI()
    leaked_mode = {"leaked": False}

    @cart_app.get("/api/health")
    async def cart_health() -> dict[str, object]:
        return {"status": "ok", "media_push_supported": True}

    @cart_app.get("/api/event")
    async def cart_event() -> dict[str, object]:
        return {"event_code": "TXSIM"}

    @cart_app.get("/api/status")
    async def cart_status() -> dict[str, object]:
        return {
            "event_code": "TXSIM",
            "schedule_status": "missing",
            "staged_file_count": 0,
            "unsorted_file_count": 1,
            "session": {"display_name": "UNSET"},
        }

    @cart_app.get("/api/bundles")
    async def cart_bundles() -> list[dict[str, object]]:
        return [{"bundle_id": "2026_TXSIM_Q1", "display_name": "Q1", "files": [{"relative_path": "robot/a.wpilog"}], "bundle_kind": "match"}]

    @pit_app.get("/api/status")
    async def pit_status() -> dict[str, object]:
        return {
            "active_event_code": "TXSIM",
            "tba_configured": False,
            "needs_review_count": 0,
            "local_only_count": 1,
            "unsorted_file_count": 1,
        }

    @pit_app.get("/api/matches")
    async def pit_matches(include_unsorted: bool = False) -> list[dict[str, object]]:
        assert include_unsorted is True
        return [
            {
                "bundle_id": "_UNSORTED_Run_1",
                "display_name": "Unsorted 1",
                "bundle_kind": "unsorted",
                "drive_approval": "local_only",
                "files": [{"relative_path": "robot/bench.wpilog"}],
                "sync_state": {"google_drive": "complete" if leaked_mode["leaked"] else "pending"},
            }
        ]

    mock_drive = tmp_path / "mock_drive"
    (mock_drive / "FRC_MatchData_TEST" / "2026_TXSIM" / "Q1" / "robot").mkdir(parents=True)
    (mock_drive / "FRC_MatchData_TEST" / "2026_TXSIM" / "Q1" / "robot" / "a.wpilog").write_bytes(b"ok")

    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
        cart_url="http://cart.sim",
        pit_url="http://pit.sim",
        mock_drive_dir=mock_drive,
    )

    real_async_client = httpx.AsyncClient

    class _RoutedClient(real_async_client):
        def __init__(self, *args: object, **kwargs: object) -> None:
            async def _dispatch(request: httpx.Request) -> httpx.Response:
                target = cart_app if request.url.host == "cart.sim" else pit_app
                async with real_async_client(transport=httpx.ASGITransport(app=target), base_url=f"http://{request.url.host}") as c:
                    return await c.request(request.method, str(request.url), headers=request.headers, content=request.content)

            kwargs["transport"] = httpx.MockTransport(_dispatch)
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("tools.competition_sim.httpx.AsyncClient", _RoutedClient)
        res_clean = await sim.verify_live_stack()
        assert all(c["ok"] for c in res_clean["checks"]), res_clean["checks"]

        leaked_mode["leaked"] = True
        (mock_drive / "FRC_MatchData_TEST" / "_UNSORTED").mkdir(parents=True)
        (mock_drive / "FRC_MatchData_TEST" / "_UNSORTED" / "leak.wpilog").write_bytes(b"bad")
        res_dirty = await sim.verify_live_stack()
        drive_gate = next(c for c in res_dirty["checks"] if c["name"].startswith("Drive Gate"))
        mock_gate = next(c for c in res_dirty["checks"] if c["name"].startswith("Local Mock Drive"))
        assert drive_gate["ok"] is False
        assert mock_gate["ok"] is False


@pytest.mark.asyncio
async def test_mock_limelight_per_filename_flush_timer(tmp_path: Path) -> None:
    rec_dir = tmp_path / "ll"
    seed_sample_recordings(rec_dir, clip_name="clip_1")
    full_1 = (rec_dir / "clip_1.avi").stat().st_size

    async with MockLimelightServer(recordings_dir=rec_dir, simulate_flush_seconds=0.35) as srv:
        base_url = f"http://{srv.host}:{srv.port}"
        async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
            r1 = await client.get("/recording-list")
            assert r1.status_code == 200
            assert r1.json()[0]["size"] < full_1

            await asyncio.sleep(0.45)
            r2 = await client.get("/recording-list")
            assert r2.json()[0]["size"] == full_1

            # Dropping clip_2 AFTER clip_1 finished must start clip_2 at partial size
            seed_sample_recordings(rec_dir, clip_name="clip_2")
            full_2 = (rec_dir / "clip_2.avi").stat().st_size
            r3 = await client.get("/recording-list")
            by_name = {item["video"]: item["size"] for item in r3.json()}
            assert by_name["clip_1.avi"] == full_1
            assert by_name["clip_2.avi"] < full_2

            assert "clip_1.avi" in srv.helper._first_seen
            # Removing clip_1 prunes its cached timer if re-created later
            (rec_dir / "clip_1.avi").unlink()
            await client.get("/recording-list")
            assert "clip_1.avi" not in srv.helper._first_seen
            assert "clip_1.avi" not in srv.helper._file_signatures


@pytest.mark.asyncio
async def test_mock_roborio_sftp_ctre_dirs_and_no_triple_listing(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    ctre_logs = tmp_path / "ctre_logs"
    rio_logs.mkdir()
    ctre_logs.mkdir()
    (rio_logs / "FRC_20260329_143001_TXMAN_Q42.wpilog").write_bytes(b"WPILOG\x00\x01\x00\x00\x00\x00" + b"\x00" * 60_000)
    (ctre_logs / "rio_2026-03-29_14-30-01.hoot").write_bytes(b"HOOT\x00\x01\x00\x00" + b"\x00" * 60_000)

    async with MockRoboRioServer(logs_dir=rio_logs, ctre_logs_dir=ctre_logs) as srv:
        async with asyncssh.connect(
            srv.host, port=srv.port, username="lvuser", password="", known_hosts=None
        ) as conn:
            async with conn.start_sftp_client() as sftp:
                assert await sftp.realpath("/U/logs") == "/U/logs"
                assert await sftp.realpath("/U/ctre-logs") == "/U/ctre-logs"
                assert "FRC_20260329_143001_TXMAN_Q42.wpilog" in await sftp.listdir("/U/logs")
                assert "rio_2026-03-29_14-30-01.hoot" in await sftp.listdir("/U/ctre-logs")
                assert {n for n in await sftp.listdir("/home/lvuser/logs") if n not in (".", "..")} == set()
                assert {n for n in await sftp.listdir("/media/sda1/logs") if n not in (".", "..")} == set()
                assert {n for n in await sftp.listdir("/home/lvuser/ctre-logs") if n not in (".", "..")} == set()
                assert {n for n in await sftp.listdir("/media/sda1/ctre-logs") if n not in (".", "..")} == set()
                with pytest.raises(asyncssh.SFTPNoSuchFile):
                    await sftp.open("/U/logs/../../etc/passwd", "rb")

        adapter = RoboRioSftpAdapter()
        cfg = CartConfig(roborio_host=srv.host, roborio_port=srv.port, roborio_username="lvuser")
        listed = await adapter.list_logs(cfg)
        assert sorted(f.filename for f in listed) == [
            "FRC_20260329_143001_TXMAN_Q42.wpilog",
            "rio_2026-03-29_14-30-01.hoot",
        ]


@pytest.mark.asyncio
async def test_run_hw_tests_closes_conn_and_quotes_remote_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = {"close": False, "wait_closed": False}

    class FakeConn:
        def close(self) -> None:
            closed["close"] = True

        async def wait_closed(self) -> None:
            closed["wait_closed"] = True

    async def fake_connect(*_args: object, **_kwargs: object) -> FakeConn:
        return FakeConn()

    async def boom_detect(_conn: object) -> str:
        raise RuntimeError("simulated probe failure")

    with monkeypatch.context() as mp:
        mp.setattr(run_hw_tests, "_ssh_connect", fake_connect)
        mp.setattr(run_hw_tests, "_detect_rio_log_dir", boom_detect)

        with pytest.raises(RuntimeError, match="simulated probe failure"):
            await run_hw_tests.run_suite("127.0.0.1", None)

    assert closed["close"] is True
    assert closed["wait_closed"] is True

    # Also verify _detect_rio_log_dir uses shlex.quote on target directory
    ran_cmds: list[str] = []

    class FakeRunRes:
        stdout = "/tmp/my dir;id\n"

    class QuoteCheckConn:
        async def run(self, cmd: str) -> FakeRunRes:
            ran_cmds.append(cmd)
            return FakeRunRes()

    target = await run_hw_tests._detect_rio_log_dir(QuoteCheckConn())  # type: ignore[arg-type]
    assert target == "/tmp/my dir;id"
    assert ran_cmds[-1] == f"mkdir -p {shlex.quote('/tmp/my dir;id')}"


@pytest.mark.asyncio
async def test_mock_limelight_unpolled_delete_recreate_resets_flush_timer(tmp_path: Path) -> None:
    rec_dir = tmp_path / "ll_recreate"
    seed_sample_recordings(rec_dir, clip_name="clip_1")
    avi_path = rec_dir / "clip_1.avi"
    manifest_size = (rec_dir / "clip_1_manifest.jsonl").stat().st_size
    full_1 = avi_path.stat().st_size
    assert full_1 == 64_012

    async with MockLimelightServer(recordings_dir=rec_dir, simulate_flush_seconds=0.35) as srv:
        base_url = f"http://{srv.host}:{srv.port}"
        async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
            r1 = await client.get("/recording-list")
            assert r1.status_code == 200
            size_t0 = r1.json()[0]["size"]
            assert size_t0 < full_1

            await asyncio.sleep(0.15)
            r_mid = await client.get("/recording-list")
            size_mid = r_mid.json()[0]["size"]
            assert size_t0 <= size_mid < full_1

            await asyncio.sleep(0.30)
            r_done = await client.get("/recording-list")
            assert r_done.json()[0]["size"] == full_1

            # Delete and immediately recreate with LARGER size without any intervening poll
            avi_path.unlink()
            avi_path.write_bytes(b"RIFF\x24\x00\x00\x00AVI " + b"\xcd" * 80_000)
            full_2 = avi_path.stat().st_size
            assert full_2 == 80_012
            old_mtime = avi_path.stat().st_mtime

            r_recreated = await client.get("/recording-list")
            assert r_recreated.json()[0]["size"] < full_2
            r_vlist = await client.get("/videolist")
            assert r_vlist.json()[0]["size"] < full_2 + manifest_size

            await asyncio.sleep(0.45)
            r_recreated_done = await client.get("/recording-list")
            assert r_recreated_done.json()[0]["size"] == full_2

            # Delete and recreate with IDENTICAL size and backdated mtime without intervening poll
            avi_path.unlink()
            avi_path.write_bytes(b"RIFF\x24\x00\x00\x00AVI " + b"\xef" * 80_000)
            os.utime(avi_path, (old_mtime, old_mtime))

            r_same_size = await client.get("/recording-list")
            assert r_same_size.json()[0]["size"] < full_2

            await asyncio.sleep(0.45)
            r_same_done = await client.get("/recording-list")
            assert r_same_done.json()[0]["size"] == full_2


@pytest.mark.asyncio
async def test_mock_roborio_sftp_blocks_cross_mount_traversal_and_maps_nested_ctre(tmp_path: Path) -> None:
    # Part A: Separate logs_dir & ctre_logs_dir + subdirs + symlink escape
    rio_logs = tmp_path / "rio_logs"
    ctre_logs = tmp_path / "ctre_logs"
    (rio_logs / "sub").mkdir(parents=True)
    (ctre_logs / "2026-03-29").mkdir(parents=True)

    (rio_logs / "foo.wpilog").write_bytes(b"WPILOG_FOO")
    (rio_logs / "sub" / "nested.hoot").write_bytes(b"HOOT_RIO_SUB")
    (ctre_logs / "foo.hoot").write_bytes(b"HOOT_FOO")
    (ctre_logs / "2026-03-29" / "sub.hoot").write_bytes(b"HOOT_CTRE_SUB")

    symlink_created = False
    try:
        (ctre_logs / "sym_escape.wpilog").symlink_to(rio_logs / "foo.wpilog")
        symlink_created = True
    except OSError:
        pass

    async with MockRoboRioServer(logs_dir=rio_logs, ctre_logs_dir=ctre_logs) as srv:
        async with asyncssh.connect(
            srv.host, port=srv.port, username="lvuser", password="", known_hosts=None
        ) as conn:
            async with conn.start_sftp_client() as sftp:
                async with await sftp.open("/U/logs/foo.wpilog", "rb") as f:
                    assert await f.read() == b"WPILOG_FOO"
                async with await sftp.open("/U/ctre-logs/foo.hoot", "rb") as f:
                    assert await f.read() == b"HOOT_FOO"
                assert "sub.hoot" in await sftp.listdir("/U/ctre-logs/2026-03-29")
                assert await sftp.realpath("/U/logs/sub/..") == "/U/logs"
                assert await sftp.realpath(".") == "/"

                with pytest.raises(asyncssh.SFTPNoSuchFile):
                    await sftp.open("/U/ctre-logs/../logs/foo.wpilog", "rb")
                with pytest.raises(asyncssh.SFTPNoSuchFile):
                    await sftp.stat("/U/ctre-logs/../logs/foo.wpilog")
                with pytest.raises(asyncssh.SFTPNoSuchFile):
                    await sftp.realpath("/U/ctre-logs/../logs/foo.wpilog")
                with pytest.raises(asyncssh.SFTPNoSuchFile):
                    await sftp.listdir("/U/ctre-logs/../logs")

                for blocked in (
                    "/U/logs/../ctre-logs/foo.hoot",
                    "/U/logs/sub/../../ctre-logs/foo.hoot",
                    "/U/logs/../logs/foo.wpilog",
                    "/U/logs/../../etc/passwd",
                    "/U/../U/logs/foo.wpilog",
                    "\\U\\ctre-logs\\..\\logs\\foo.wpilog",
                ):
                    with pytest.raises(asyncssh.SFTPNoSuchFile):
                        await sftp.open(blocked, "rb")

                if symlink_created:
                    with pytest.raises(asyncssh.SFTPNoSuchFile):
                        await sftp.open("/U/ctre-logs/sym_escape.wpilog", "rb")
                    with pytest.raises(asyncssh.SFTPNoSuchFile):
                        await sftp.stat("/U/ctre-logs/sym_escape.wpilog")
                    with pytest.raises(asyncssh.SFTPNoSuchFile):
                        await sftp.lstat("/U/ctre-logs/sym_escape.wpilog")
                    assert "sym_escape.wpilog" not in await sftp.listdir("/U/ctre-logs")

        adapter = RoboRioSftpAdapter()
        cfg = CartConfig(roborio_host=srv.host, roborio_port=srv.port, roborio_username="lvuser")
        listed = await adapter.list_logs(cfg)
        assert sorted(f.filename for f in listed) == [
            "foo.hoot",
            "foo.wpilog",
            "nested.hoot",
            "sub.hoot",
        ]

    # Part B: reverse_map_path when ctre_logs_dir=None and logs_dir/ctre-logs exists as subdir
    nested_rio = tmp_path / "nested_rio"
    nested_ctre = nested_rio / "ctre-logs"
    nested_ctre.mkdir(parents=True)
    wpilog_bytes = b"WPILOG\x00\x01\x00\x00\x00\x00" + b"\x00" * 60_000
    hoot_bytes = b"HOOT\x00\x01\x00\x00" + b"\x00" * 60_000
    (nested_rio / "FRC_20260329_143001_TXMAN_Q42.wpilog").write_bytes(wpilog_bytes)
    (nested_ctre / "rio_2026-03-29_14-30-01.hoot").write_bytes(hoot_bytes)

    async with MockRoboRioServer(logs_dir=nested_rio) as srv:
        async with asyncssh.connect(
            srv.host, port=srv.port, username="lvuser", password="", known_hosts=None
        ) as conn:
            async with conn.start_sftp_client() as sftp:
                assert await sftp.realpath("/U/logs") == "/U/logs"
                assert await sftp.realpath("/U/ctre-logs") == "/U/ctre-logs"
                assert (
                    await sftp.realpath("/U/ctre-logs/rio_2026-03-29_14-30-01.hoot")
                    == "/U/ctre-logs/rio_2026-03-29_14-30-01.hoot"
                )
                assert (
                    await sftp.realpath("/U/logs/FRC_20260329_143001_TXMAN_Q42.wpilog")
                    == "/U/logs/FRC_20260329_143001_TXMAN_Q42.wpilog"
                )
                with pytest.raises(asyncssh.SFTPNoSuchFile):
                    await sftp.open("/U/ctre-logs/../FRC_20260329_143001_TXMAN_Q42.wpilog", "rb")
                with pytest.raises(asyncssh.SFTPNoSuchFile):
                    await sftp.open("/U/ctre-logs/../logs/FRC_20260329_143001_TXMAN_Q42.wpilog", "rb")

        adapter = RoboRioSftpAdapter()
        cfg = CartConfig(roborio_host=srv.host, roborio_port=srv.port, roborio_username="lvuser")
        listed = await adapter.list_logs(cfg)
        assert sorted(f.filename for f in listed) == [
            "FRC_20260329_143001_TXMAN_Q42.wpilog",
            "rio_2026-03-29_14-30-01.hoot",
        ]


def _make_apps(tmp_path: Path):
    cart_app = create_cart_app(
        CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            default_event_code="TXSIM",
            limelights=[],
            enable_mdns=False,
            scan_system_drives=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        ),
        start_workers=False,
    )
    pit_app = create_pit_app(
        PitConfig(
            archive_root=str(tmp_path / "pit_archive"),
            data_dir=str(tmp_path / "pit_data"),
            enable_mdns=False,
            ffmpeg_enabled=False,
            rclone_enabled=False,
            scan_system_drives=False,
        ),
        start_workers=False,
    )
    debrief_ctrl = DebriefAgentController(
        DebriefConfig(
            archive_root=str(tmp_path / "debrief_archive"),
            data_dir=str(tmp_path / "debrief_data"),
            auto_open_on_disconnect=False,
            auto_configure_usb_nic=False,
        )
    )
    debrief_app = create_debrief_app(
        debrief_ctrl.config,
        start_workers=False,
        controller=debrief_ctrl,
    )
    return cart_app, pit_app, debrief_app, debrief_ctrl


@pytest.mark.asyncio
async def test_competition_sim_lan_media_push_event_and_verify(tmp_path: Path) -> None:
    cart_app, pit_app, debrief_app, debrief_ctrl = _make_apps(tmp_path)
    await cart_app.state.controller.initialize()
    await pit_app.state.controller.initialize()

    # Seed a clean match on debrief_ctrl
    bdir, _ = debrief_ctrl.store.ensure_bundle(
        event_code="TXSIM",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXSIM",
        match_dir="Q1",
        bundle_kind="match",
    )
    vid_dir = bdir / "video"
    vid_dir.mkdir(parents=True, exist_ok=True)
    vid_bytes = b"fake-mp4"
    (vid_dir / "q1.mp4").write_bytes(vid_bytes)
    debrief_ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="video/q1.mp4",
            category="field_video",
            source_device="cart",
            original_filename="q1.mp4",
            size_bytes=len(vid_bytes),
            sha256=hashlib.sha256(vid_bytes).hexdigest(),
            ingested_at=utc_now(),
        ),
    )

    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim",
        real_logs_dir=None,
        event_code="TXSIM",
        cart_url="http://10.1.18.250:8080",
        pit_url="http://127.0.0.1:8090",
        debrief_url="http://127.0.0.1:8095",
        mock_drive_dir=tmp_path / "mock_drive",
    )
    (tmp_path / "mock_drive").mkdir(parents=True)

    # Catalog includes the new operator-routing, LAN push, and mismatch rescue drills
    ids = {d["id"] for d in DRILL_CATALOG}
    assert {"pit_event_push", "field_recorder_lan_push", "mismatch_rescue"} <= ids

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app, client=("10.1.18.200", 50123)),
            base_url="http://10.1.18.250:8080",
        ) as remote_cart_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pit_app, client=("127.0.0.1", 50124)),
            base_url="http://127.0.0.1:8090",
        ) as local_pit_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=debrief_app, client=("127.0.0.1", 50125)),
            base_url="http://127.0.0.1:8095",
        ) as local_debrief_client,
    ):
        # Drill 10: Pit active event push
        ev_res = await sim.run_drill(
            "pit_event_push", cart_client=remote_cart_client, pit_client=local_pit_client
        )
        assert ev_res["drill_id"] == "pit_event_push"
        assert (await local_pit_client.get("/api/event")).json()["event_code"] == "TXSIM"

        # Drill 11: Field Recorder dual-angle LAN push works from a remote IP (10.1.18.200)
        # using POST /api/media/push (NOT kiosk-only /api/media/upload) with SHA-256 ACK.
        push_res = await sim.run_drill(
            "field_recorder_lan_push", cart_client=remote_cart_client, pit_client=local_pit_client
        )
        assert push_res["drill_id"] == "field_recorder_lan_push"
        assert any("Field-side" in item for item in push_res["created"])
        assert any("Full field" in item for item in push_res["created"])

        # Confirm both pushed clips landed in Cart (either Q42 or _STAGING_INBOX) with title_card_seconds=1.0
        cart_bundles = cart_app.state.controller.store.list_bundles()
        pushed_files = [
            f for b in cart_bundles for f in b.files if f.category == "field_video"
        ]
        assert len(pushed_files) == 2
        views = {f.camera_view for f in pushed_files}
        assert views == {"Field-side", "Full field"}
        assert all(f.title_card_seconds == 1.0 for f in pushed_files)

        # Drill 12: Active-match mismatch rescue creates Q11 wpilog + stale clip
        mismatch_res = await sim.run_drill("mismatch_rescue", camera_target="staging")
        assert mismatch_res["drill_id"] == "mismatch_rescue"
        assert list(sim.rio_dir.glob("*_Q11.wpilog"))

        # Verify live stack works even from a non-kiosk remote Cart client
        verify = await sim.verify_live_stack(
            cart_client=remote_cart_client,
            pit_client=local_pit_client,
            debrief_client=local_debrief_client,
        )
        assert verify["cart_online"] is True
        assert verify["pit_online"] is True
        assert verify["debrief_online"] is True
        by_name = {c["name"]: c for c in verify["checks"]}
        assert by_name["Cart Hub Online & Active Event"]["ok"] is True
        assert by_name["Field Recorder LAN Push Ready (Cart)"]["ok"] is True
        assert by_name["Pit Agent Online & Active Event"]["ok"] is True
        assert by_name["Drive Gate (No Unapproved Uploads)"]["ok"] is True
        assert by_name["Debrief Laptop Online (Match-Only Filter)"]["ok"] is True

    # Ensure SHA-256 mismatch from server raises RuntimeError instead of falsely succeeding
    bad_vid = tmp_path / "bad.mp4"
    bad_vid.write_bytes(b"fake-video-bytes")

    def _bad_ack(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ingested", "sha256": hashlib.sha256(b"other").hexdigest()})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_bad_ack)) as bad_cli:
        with pytest.raises(RuntimeError, match="SHA-256 ACK mismatch"):
            await sim.push_media_clip_to_cart(bad_vid, match_label="Q42", http_client=bad_cli)


@pytest.mark.asyncio
async def test_competition_sim_verify_flags_debrief_non_match_leak(tmp_path: Path) -> None:
    sim = CompetitionSimulator(
        work_dir=tmp_path / "sim2",
        real_logs_dir=None,
        debrief_url="http://127.0.0.1:8095",
    )

    def _mock_debrief(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/health":
            return httpx.Response(200, json={"version": "1.3.2"})
        if req.url.path == "/api/events":
            return httpx.Response(200, json={"events": [{"event_dir": "2026_TXSIM"}]})
        if req.url.path == "/api/events/2026_TXSIM/matches":
            return httpx.Response(200, json={"matches": [{"bundle_id": "2026_TXSIM_Test_20260404_120000"}]})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_debrief)) as d_cli:
        res = await sim.verify_live_stack(debrief_client=d_cli)
    by_name = {c["name"]: c for c in res["checks"]}
    assert by_name["Debrief Laptop Online (Match-Only Filter)"]["ok"] is False
