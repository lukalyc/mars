"""Regression tests for Item 14 Cart Hub: state, lifespan, and ingest/transcode/shuttle workers."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from cart_hub.state import CartRuntimeState
from cart_hub.workers.limelight_worker import LimelightWorker
from cart_hub.workers.media_worker import (
    AndroidAdbAdapter,
    MediaClip,
    MediaDevice,
    MediaIngestAdapter,
    MediaIngestWorker,
)
from cart_hub.workers.robot_worker import (
    RemoteLogFile,
    RoboRioSftpAdapter,
    RobotLogAdapter,
    RobotLogWorker,
)
from cart_hub.workers.transcode_worker import CartTranscodeWorker
from frc_match_core import (
    ActiveEventState,
    BundleFileEntry,
    BundleStore,
    LimelightConfig,
    TransferLedger,
    build_synthetic_wpilog,
    compute_file_sha256,
)
from frc_match_core.models import utc_now


async def _make_cart_state(tmp_path: Path, **cfg_overrides: Any) -> CartRuntimeState:
    defaults: dict[str, Any] = {
        "data_dir": str(tmp_path / "cart_data"),
        "limelights": [],
        "scan_system_drives": False,
        "enable_mdns": False,
        "enable_adb_adapter": False,
        "enable_ifuse_adapter": False,
        "enable_mass_storage_adapter": False,
        "shuttle_mount_paths": [],
        "ffmpeg_enabled": False,
    }
    defaults.update(cfg_overrides)
    cfg = CartConfig(**defaults)
    store = BundleStore(cfg.archive_dir)
    ledger = TransferLedger(cfg.ledger_db_path)
    await ledger.init()
    return CartRuntimeState(cfg, store, ledger, config_path=tmp_path / "cart-config.yaml")


@pytest.mark.asyncio
async def test_notify_coalesces_trailing_update_and_lifespan_closes_ledger(tmp_path: Path) -> None:
    state = await _make_cart_state(tmp_path)
    sent: list[str] = []

    async def capture(payload: dict[str, Any]) -> None:
        sent.append(payload["robot_devices"][0]["detail"])

    state.set_broadcast_callback(capture)
    state.roborio_state.detail = "Step 1"
    await state.notify(force=False)
    assert sent == ["Step 1"]

    # Updates inside the 120ms window must coalesce to the latest detail rather than being dropped.
    state.roborio_state.detail = "Step 2"
    await state.notify(force=False)
    state.roborio_state.detail = "Step 3 (final)"
    await state.notify(force=False)
    assert sent == ["Step 1"]
    await asyncio.sleep(0.18)
    assert sent == ["Step 1", "Step 3 (final)"]

    # apply_pit_active_event must not rewrite disk files when unchanged.
    ev = ActiveEventState(event_code="TXMAN", season_year=2026, updated_at=utc_now(), source="pit")
    assert await state.apply_pit_active_event(ev) is True
    assert state.config_path is not None
    assert state.config_path.is_file()
    with patch("cart_hub.state.save_yaml_dict") as save_spy:
        assert await state.apply_pit_active_event(ev) is False
        assert save_spy.call_count == 0

    await state.cancel_pending_notify()
    await state.ledger.close()

    # FastAPI lifespan exits must close ledger even when start_workers=False.
    cfg = state.config
    ctrl = CartHubController(cfg, config_path=state.config_path)
    app = create_app(cfg, config_path=state.config_path, start_workers=False, controller=ctrl)
    async with app.router.lifespan_context(app):
        assert ctrl.ledger._conn is not None
    assert ctrl.ledger._conn is None


@pytest.mark.asyncio
async def test_confirm_bundle_missing_returns_404_instead_of_assert(tmp_path: Path) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        ffmpeg_enabled=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    app = create_app(cfg, start_workers=False, controller=ctrl)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as api:
            resp = await api.post("/api/bundles/nonexistent_bundle/confirm")
            assert resp.status_code == 404
    finally:
        await ctrl.ledger.close()


class _FakePartialRobotAdapter(RobotLogAdapter):
    def __init__(self, logs: list[RemoteLogFile], payloads: dict[str, bytes | Exception]) -> None:
        self._logs = logs
        self._payloads = payloads

    async def is_reachable(self, config: CartConfig) -> bool:
        return True

    async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
        return list(self._logs)

    async def download_log(
        self, config: CartConfig, remote_file: RemoteLogFile, dest: Path, progress_cb=None
    ) -> tuple[int, str]:
        item = self._payloads[remote_file.filename]
        if isinstance(item, Exception):
            raise item
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(item)
        return len(item), compute_file_sha256(dest)


@pytest.mark.asyncio
async def test_robot_worker_isolates_errors_accepts_dead_rtc_and_routes_partial_batch(
    tmp_path: Path,
) -> None:
    state = await _make_cart_state(tmp_path, fms_log_max_age_days=3)
    assert "/media/sda1/ctre-logs" in state.config.roborio_log_paths
    await state.set_active_event("TXMAN", source="pit")
    await state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=12)

    good_name = "FRC_19700101_000100_TXMAN_Q12.wpilog"
    bad_name = "FRC_19700101_000200_TXMAN_Q12.wpilog"
    wpilog_bytes = build_synthetic_wpilog(
        tmp_path / "syn.wpilog",
        enabled_segments=[(0.0, 3.0, False)],
        fms_attached=True,
    ).read_bytes()
    dead_rtc_mtime = 120.0  # Jan 1 1970 (> 0, < _DEAD_RTC_EPOCH)

    logs = [
        RemoteLogFile(
            filename=bad_name,
            remote_path=f"/U/logs/{bad_name}",
            size_bytes=80_000,
            mtime_epoch=dead_rtc_mtime,
            is_fms=True,
            is_stub=False,
            event_code="TXMAN",
            match_id="Q12",
        ),
        RemoteLogFile(
            filename=good_name,
            remote_path=f"/U/logs/{good_name}",
            size_bytes=len(wpilog_bytes),
            mtime_epoch=dead_rtc_mtime,
            is_fms=True,
            is_stub=False,
            event_code="TXMAN",
            match_id="Q12",
        ),
    ]
    adapter = _FakePartialRobotAdapter(
        logs,
        {bad_name: ConnectionResetError("cable bump"), good_name: wpilog_bytes},
    )
    worker = RobotLogWorker(state, adapter=adapter)
    pulled = await worker.sync_once()
    assert pulled == 1
    assert state.roborio_state.status == "error"
    assert (state.config.archive_dir / "2026_TXMAN" / "Q12" / "robot" / good_name).is_file()
    await state.ledger.close()


@pytest.mark.asyncio
async def test_sftp_list_logs_dedups_symlinks_and_sorts_hoot_subdirs_by_mtime(
    tmp_path: Path,
) -> None:
    import stat as stat_mod
    from types import SimpleNamespace

    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        roborio_log_paths=["/U/logs", "/media/sda1/logs"],
        min_log_size_bytes=10,
    )
    adapter = RoboRioSftpAdapter()

    class FakeSftp:
        def __init__(self) -> None:
            self.readdir_calls: list[str] = []

        async def realpath(self, path: str) -> str:
            if path in ("/U/logs", "/media/sda1/logs"):
                return "/media/sda1/logs"
            return path

        async def readdir(self, path: str):
            self.readdir_calls.append(path)
            if path == "/U/logs":
                return [
                    SimpleNamespace(
                        filename=f"2026-01-0{i}",
                        attrs=SimpleNamespace(
                            permissions=stat_mod.S_IFDIR | 0o755,
                            size=0,
                            mtime=100.0 + i,
                        ),
                    )
                    for i in range(1, 11)
                ] + [
                    # Out-of-lexicographical subdir whose mtime is newest (should be scanned)
                    SimpleNamespace(
                        filename="00_newest_by_mtime",
                        attrs=SimpleNamespace(
                            permissions=stat_mod.S_IFDIR | 0o755,
                            size=0,
                            mtime=999.0,
                        ),
                    )
                ]
            if path == "/U/logs/00_newest_by_mtime":
                return [
                    SimpleNamespace(
                        filename="rio_newest.hoot",
                        attrs=SimpleNamespace(
                            permissions=stat_mod.S_IFREG | 0o644,
                            size=2048,
                            mtime=999.0,
                        ),
                    )
                ]
            return []

        def exit(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    fake_sftp = FakeSftp()

    class FakeConn:
        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    with patch.object(adapter, "_get_sftp", new=AsyncMock(return_value=(FakeConn(), fake_sftp, True))):
        logs = await adapter.list_logs(cfg)

    assert "/media/sda1/logs" not in fake_sftp.readdir_calls  # symlink deduplicated via realpath
    assert "/U/logs/00_newest_by_mtime" in fake_sftp.readdir_calls
    assert "/U/logs/2026-01-01" not in fake_sftp.readdir_calls  # oldest pruned beyond top 8
    assert [x.filename for x in logs] == ["rio_newest.hoot"]


@pytest.mark.asyncio
async def test_limelight_flush_skip_null_rtc_5min_guard_and_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ll_cfg = LimelightConfig(name="limelight-front", host="10.1.18.11", port=5801)
    state = await _make_cart_state(
        tmp_path,
        limelights=[ll_cfg],
        limelight_flush_poll_interval=0.01,
        limelight_flush_max_wait=0.045,
    )
    worker = LimelightWorker(state)

    # 1) Still flushing past deadline -> skips download and sets status="flushing"
    growing = {"video": "rewind_growing.avi", "size": 1000}

    def growing_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/recording-list":
            growing["size"] += 500
            return httpx.Response(200, json=[dict(growing)])
        raise AssertionError(f"Should not download unflushed clip: {req.url}")

    transport = httpx.MockTransport(growing_handler)
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(
        "cart_hub.workers.limelight_worker.httpx.AsyncClient",
        lambda *a, **kw: orig_client(*a, transport=transport, **kw),
    )
    pulled = await worker.sync_limelight(ll_cfg)
    assert pulled == 0
    assert state.limelight_states["limelight-front"].status == "flushing"
    live = await state.build_live_status()
    assert live.robot_safe_to_power_off is False

    # 2) Dead-RTC clip preserves captured_at=None, 5-min same-camera guard routes to staging,
    #    and truncated body with Content-Length fails cleanly without corrupting bundle.
    await state.set_active_event("TXMAN", source="pit")
    await state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=4)
    bdir, manifest = state.ensure_active_match_bundle()
    old_entry = BundleFileEntry(
        relative_path="limelight/limelight-front/prev.avi",
        category="limelight_video",
        source_device="limelight:limelight-front",
        original_filename="prev.avi",
        size_bytes=128,
        sha256="a" * 64,
        ingested_at=utc_now() - timedelta(minutes=10),
    )
    state.store.record_file(bdir, old_entry)

    # Disable wait iterations so settled recordings download directly
    state.config.limelight_flush_max_wait = 0.0
    valid_bytes = b"RIFF1234AVI"
    state.limelight_states["limelight-front"].error = None

    def single_guard_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/recording-list":
            return httpx.Response(
                200,
                json=[{"video": "rewind_19700101_000010.avi", "size": len(valid_bytes)}],
            )
        if req.url.path == "/recording/rewind_19700101_000010.avi":
            return httpx.Response(
                200,
                content=valid_bytes,
                headers={"Content-Length": str(len(valid_bytes))},
            )
        return httpx.Response(404)

    t2 = httpx.MockTransport(single_guard_handler)
    monkeypatch.setattr(
        "cart_hub.workers.limelight_worker.httpx.AsyncClient",
        lambda *a, **kw: orig_client(*a, transport=t2, **kw),
    )
    pulled2 = await worker.sync_limelight(ll_cfg)
    assert pulled2 == 1
    staged = state.store.get_bundle("_STAGING_INBOX")
    assert staged is not None
    staged_clip = next(f for f in staged[1].files if f.original_filename == "rewind_19700101_000010.avi")
    assert staged_clip.captured_at is None
    assert "limelight-front" in (staged_clip.sort_reason or "")

    # 3) Truncated HTTP response fails expected_size while valid second clip still completes
    def trunc_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/recording-list":
            return httpx.Response(
                200,
                json=[
                    {"video": "truncated.avi", "size": 500},
                    {"video": "rewind_20261217_120001.avi", "size": len(valid_bytes)},
                ],
            )
        if req.url.path == "/recording/truncated.avi":
            return httpx.Response(200, content=b"SHORT", headers={"Content-Length": "500"})
        if req.url.path == "/recording/rewind_20261217_120001.avi":
            return httpx.Response(
                200, content=valid_bytes, headers={"Content-Length": str(len(valid_bytes))}
            )
        return httpx.Response(404)

    t3 = httpx.MockTransport(trunc_handler)
    monkeypatch.setattr(
        "cart_hub.workers.limelight_worker.httpx.AsyncClient",
        lambda *a, **kw: orig_client(*a, transport=t3, **kw),
    )
    pulled3 = await worker.sync_limelight(ll_cfg)
    assert pulled3 == 1
    assert state.limelight_states["limelight-front"].status == "error"
    assert not list(bdir.rglob("*truncated*"))
    await state.ledger.close()


class _FakeMediaAdapter(MediaIngestAdapter):
    name = "fake_media"

    def __init__(self, clips: list[MediaClip], fail_clip_id: str | None = None) -> None:
        self._clips = clips
        self._fail_clip_id = fail_clip_id

    async def detect_devices(self, config: CartConfig) -> list[MediaDevice]:
        return [MediaDevice(adapter_name=self.name, device_id="dev:1", label="Fake SD")]

    async def list_clips(self, config: CartConfig, device: MediaDevice) -> list[MediaClip]:
        return list(self._clips)

    async def pull_clip(
        self, config: CartConfig, device: MediaDevice, clip: MediaClip, dest: Path, progress_cb=None
    ) -> tuple[int, str]:
        if clip.clip_id == self._fail_clip_id:
            raise OSError("SD card ejected")
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = b"MP4DATA_" + clip.clip_id.encode()
        dest.write_bytes(data)
        return len(data), compute_file_sha256(dest)


@pytest.mark.asyncio
async def test_media_worker_isolates_errors_dedups_collisions_and_adb_times_out(
    tmp_path: Path,
) -> None:
    state = await _make_cart_state(tmp_path)
    await state.set_active_event("TXMAN", source="pit")
    await state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=20)
    now_ep = datetime.now(timezone.utc).timestamp()

    clips = [
        MediaClip(
            clip_id="c1",
            adapter_name="fake_media",
            device_id="dev:1",
            device_label="Fake SD",
            filename="VID_20261217_120000_a.mp4",
            remote_path="/fake/a.mp4",
            size_bytes=10,
            mtime_epoch=now_ep,
        ),
        MediaClip(
            clip_id="c2_fail",
            adapter_name="fake_media",
            device_id="dev:1",
            device_label="Fake SD",
            filename="VID_20261217_120000_fail.mp4",
            remote_path="/fake/fail.mp4",
            size_bytes=10,
            mtime_epoch=now_ep,
        ),
        MediaClip(
            clip_id="c3",
            adapter_name="fake_media",
            device_id="dev:1",
            device_label="Fake SD",
            filename="VID_20261217_120000_b.mp4",
            remote_path="/fake/b.mp4",
            size_bytes=10,
            mtime_epoch=now_ep,
        ),
    ]
    worker = MediaIngestWorker(state, adapters=[_FakeMediaAdapter(clips, fail_clip_id="c2_fail")])
    with patch("cart_hub.workers.media_worker.is_plausible_capture_time", return_value=True):
        pulled = await worker.sync_once()
    assert pulled == 2
    assert state.media_state.status == "error"
    video_dir = state.config.archive_dir / "2026_TXMAN" / "Q20" / "video"
    videos = sorted(p.name for p in video_dir.glob("*.mp4"))
    assert len(videos) == 2
    assert any(name.endswith("_1.mp4") for name in videos)

    # AndroidAdbAdapter timeout kills hung subprocess cleanly
    killed = {"flag": False}

    class HungProc:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(5)
            return b"", b""

        def kill(self) -> None:
            killed["flag"] = True

        async def wait(self) -> int:
            return -9

    adb = AndroidAdbAdapter()
    with (
        patch("cart_hub.workers.media_worker.shutil.which", return_value="/usr/bin/adb"),
        patch("cart_hub.workers.media_worker.asyncio.create_subprocess_exec", return_value=HungProc()),
    ):
        rc, _, err = await adb._exec_adb("devices", "-l", timeout=0.05)
    assert rc == 124
    assert killed["flag"] is True
    assert "timed out" in err
    await state.ledger.close()


@pytest.mark.asyncio
async def test_transcode_worker_skips_staged_tracks_inflight_and_handles_delete_and_timeout(
    tmp_path: Path,
) -> None:
    state = await _make_cart_state(tmp_path, ffmpeg_enabled=True, ffmpeg_timeout_seconds=0.05)
    b_staged, _ = state.ensure_staging_bundle()
    staged_avi = b_staged / "limelight/front/staged.avi"
    staged_avi.parent.mkdir(parents=True, exist_ok=True)
    staged_avi.write_bytes(b"AVI")
    state.store.record_file(
        b_staged,
        BundleFileEntry(
            relative_path="limelight/front/staged.avi",
            category="limelight_video",
            source_device="limelight:front",
            original_filename="staged.avi",
            size_bytes=3,
            sha256=compute_file_sha256(staged_avi),
            ingested_at=utc_now(),
        ),
    )

    await state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=9)
    b_match, match_m = state.ensure_active_match_bundle()
    match_avi = b_match / "limelight/front/q9.avi"
    match_avi.parent.mkdir(parents=True, exist_ok=True)
    match_avi.write_bytes(b"AVI_MATCH")
    match_entry = BundleFileEntry(
        relative_path="limelight/front/q9.avi",
        category="limelight_video",
        source_device="limelight:front",
        original_filename="q9.avi",
        size_bytes=9,
        sha256=compute_file_sha256(match_avi),
        ingested_at=utc_now(),
    )
    state.store.record_file(b_match, match_entry)

    started = asyncio.Event()
    proceed = asyncio.Event()

    async def slow_exec(src: Path, part_dest: Path) -> bool:
        started.set()
        await proceed.wait()
        # Write finished temp file, then delete bundle before commit runs
        part_dest.write_bytes(b"MP4")
        state.store.delete_bundle(match_m.bundle_id)
        return True

    tw = CartTranscodeWorker(state, transcode_executor=slow_exec)
    added = await tw.enqueue_existing_pending()
    assert added == 1  # staged.avi skipped; only q9.avi queued

    proc_task = asyncio.create_task(tw.process_one(match_m.bundle_id, match_entry))
    await started.wait()
    # While in flight, classify_entry must report already_queued
    assert tw.classify_entry(match_m.bundle_id, match_entry) == "already_queued"
    proceed.set()
    res = await proc_task
    assert res is None
    assert not b_match.exists()  # must NOT recreate deleted bundle directory

    # Subprocess timeout kills hung ffmpeg cleanly
    killed = {"flag": False}

    class HungFfmpeg:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(5)
            return b"", b""

        def kill(self) -> None:
            killed["flag"] = True

        async def wait(self) -> int:
            return -9

    state.config.ffmpeg_timeout_seconds = 5.0
    tw_real = CartTranscodeWorker(state)
    fake_src = tmp_path / "src.avi"
    fake_src.write_bytes(b"AVI")
    part_dest = tmp_path / ".src.mp4.part"
    part_dest.write_bytes(b"partial")

    async def _close_and_timeout(coro: Any, **_kw: Any) -> Any:
        coro.close()
        raise asyncio.TimeoutError

    with (
        patch("cart_hub.workers.transcode_worker.shutil.which", return_value="/usr/bin/ffmpeg"),
        patch("cart_hub.workers.transcode_worker.asyncio.create_subprocess_exec", return_value=HungFfmpeg()),
        patch("cart_hub.workers.transcode_worker.asyncio.wait_for", side_effect=_close_and_timeout),
    ):
        ok = await tw_real._run_ffmpeg_subprocess(fake_src, part_dest)
    assert ok is False
    assert killed["flag"] is True
    assert not part_dest.exists()
    await state.ledger.close()


@pytest.mark.asyncio
async def test_shuttle_timestamp_check_metadata_sync_oserror_and_eject_failure(
    tmp_path: Path,
) -> None:
    shuttle = tmp_path / "shuttle"
    shuttle.mkdir()
    (shuttle / ".frc-shuttle.json").write_text(
        json.dumps({"label": "FRC_SHUTTLE", "version": 1}), encoding="utf-8"
    )
    stale_ev = ActiveEventState(
        event_code="OLD_EVENT",
        season_year=2026,
        updated_at=utc_now() - timedelta(hours=2),
        source="pit",
    )
    # Write with UTF-8 BOM
    (shuttle / ".frc-event.json").write_bytes(
        b"\xef\xbb\xbf" + json.dumps(stale_ev.model_dump(mode="json")).encode("utf-8")
    )

    state = await _make_cart_state(tmp_path, shuttle_mount_paths=[str(shuttle)])
    await state.set_active_event("NEW_EVENT", source="pit")

    from cart_hub.workers.shuttle_worker import ShuttleMirrorWorker

    worker = ShuttleMirrorWorker(state)
    await worker.mirror_once()
    assert state.active_event.event_code == "NEW_EVENT"  # stale shuttle event ignored

    # Mirror a match, then change metadata only (drive_approval) with bundle_dirty == False
    await state.set_manual_match(event_code="NEW_EVENT", match_type="Q", match_number=3)
    bdir, manifest = state.ensure_active_match_bundle()
    log_p = bdir / "robot/q3.wpilog"
    log_p.parent.mkdir(parents=True, exist_ok=True)
    log_p.write_bytes(b"WPILOG")
    state.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="robot/q3.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename="q3.wpilog",
            size_bytes=6,
            sha256=compute_file_sha256(log_p),
            ingested_at=utc_now(),
        ),
    )
    assert await worker.mirror_once() == 1

    # Update Cart metadata (custom_label & drive_approval) without changing files
    loaded_dir, loaded_m = state.store.get_bundle(manifest.bundle_id)  # type: ignore[misc]
    loaded_m.custom_label = "Semis prep"
    loaded_m.drive_approval = "approved"
    state.store.save_manifest(loaded_dir, loaded_m)
    assert await worker.mirror_once() == 0
    shuttle_m = json.loads(
        (shuttle / "2026_NEW_EVENT" / "Q3" / "manifest.json").read_text(encoding="utf-8")
    )
    assert shuttle_m["custom_label"] == "Semis prep"
    assert shuttle_m["drive_approval"] == "approved"

    # Eject failure sets error state instead of safe_to_pull
    with patch("cart_hub.workers.shuttle_worker.eject_volume", return_value=(False, "Device busy")):
        eject_res = await worker.safe_eject()
    assert eject_res["status"] == "error"
    assert state.shuttle_state_obj == "error"

    # OSError during copy sets shuttle_state == "error"
    with patch.object(worker, "_copy_file_atomic", side_effect=OSError("I/O error")):
        log_p2 = bdir / "robot/q3_b.wpilog"
        log_p2.write_bytes(b"WPILOG2")
        state.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path="robot/q3_b.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename="q3_b.wpilog",
                size_bytes=7,
                sha256=compute_file_sha256(log_p2),
                ingested_at=utc_now(),
            ),
        )
        await worker.mirror_once()
    assert state.shuttle_state_obj == "error"
    await state.ledger.close()
