"""Tests for PR 2: tiered ENOSPC disk guards across shared storage, Cart Hub, and Pit Agent."""

from __future__ import annotations

import errno
import io
import shutil
import time
from collections import namedtuple
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from cart_hub.workers.limelight_worker import LimelightWorker
from cart_hub.workers.robot_worker import RemoteLogFile, RoboRioSftpAdapter, RobotLogWorker
from cart_hub.workers.shuttle_worker import ShuttleMirrorWorker
from frc_match_core import (
    MIN_FREE_LOG_BYTES,
    MIN_FREE_VIDEO_BYTES,
    BundleFileEntry,
    BundleStore,
    DiskSpaceError,
    TransferLedger,
    check_disk_space,
    compute_file_sha256,
    ensure_disk_space,
)
from pit_agent.config import PitConfig
from pit_agent.postprocess import PostProcessWorker
from pit_agent.sync_engine import PitLiveStatus, PitSyncEngine

_DiskUsage = namedtuple("_DiskUsage", ["total", "used", "free"])
_GIB = 1024**3


def test_check_and_ensure_disk_space_tiered_floors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing_child = tmp_path / "does" / "not" / "exist" / "file.mp4"
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _DiskUsage(100 * _GIB, 97 * _GIB, 3 * _GIB))

    log_chk = check_disk_space(
        missing_child, needed_bytes=10 * 1024 * 1024, min_free_bytes=MIN_FREE_LOG_BYTES, warn_free_bytes=15 * _GIB
    )
    assert log_chk.ok is True
    assert log_chk.low_warning is True

    vid_chk = check_disk_space(
        missing_child, needed_bytes=10 * 1024 * 1024, min_free_bytes=MIN_FREE_VIDEO_BYTES
    )
    assert vid_chk.ok is False

    with pytest.raises(DiskSpaceError) as exc_info:
        ensure_disk_space(
            missing_child,
            needed_bytes=10 * 1024 * 1024,
            min_free_bytes=MIN_FREE_VIDEO_BYTES,
            label="Cart NVMe",
        )
    assert exc_info.value.errno == errno.ENOSPC
    assert "Cart NVMe" in str(exc_info.value)


@pytest.mark.asyncio
async def test_cart_http_uploads_return_507_on_low_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")

    # 500 MB free -> fails BOTH 1 GB log floor and 5 GB video floor.
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _DiskUsage(100 * _GIB, 99 * _GIB, 500 * 1024 * 1024))

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        ds_res = await api.post(
            "/api/ds/upload",
            files={"file": ("match.dslog", b"ds-data", "application/octet-stream")},
        )
        assert ds_res.status_code == 507

        up_res = await api.post(
            "/api/media/upload",
            files={"file": ("clip.mp4", b"video-data", "video/mp4")},
        )
        assert up_res.status_code == 507

        push_res = await api.post(
            "/api/media/push",
            files={"file": ("clip.mp4", b"video-data", "video/mp4")},
        )
        assert push_res.status_code == 507

    # Also verify /api/update/apply returns 507 when free disk is below 1 GB log floor.
    ctrl.state.update_state = "requested"
    ctrl.state.update_requested_version = "9.9.9"
    ctrl.state.update_confirmed_ip = "127.0.0.1"
    ctrl.deploy_executor = AsyncMock()
    import frc_match_core.updater as upd_mod
    from cart_hub import app as cart_app_mod

    monkeypatch.setattr(cart_app_mod, "verify_release_signature", lambda *a, **kw: True)
    monkeypatch.setattr(upd_mod, "verify_release_signature", lambda *a, **kw: True)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        upd_res = await api.post(
            "/api/update/apply",
            data={"version": "9.9.9", "sha256": "a" * 64, "signature": "sig"},
            files={"package": ("team118-mars-9.9.9.zip", b"zip-bytes", "application/zip")},
        )
        assert upd_res.status_code == 507

    assert list(tmp_path.rglob("*.part")) == []
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_cart_workers_guard_disk_and_shuttle_is_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shuttle_dir = tmp_path / "shuttle"
    shuttle_dir.mkdir()
    (shuttle_dir / ".frc-shuttle.json").write_text(
        '{"schema_version":1,"label":"FRC_SHUTTLE","team_number":118,"shuttle_id":"test-shuttle"}',
        encoding="utf-8",
    )
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart"),
        enable_mdns=False,
        ffmpeg_enabled=True,
        shuttle_mount_paths=[str(shuttle_dir)],
        scan_system_drives=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=3, season_year=2026
    )

    # 1) Full Cart NVMe stops RobotLogWorker cleanly.
    class _OneLogAdapter(RoboRioSftpAdapter):
        async def is_reachable(self, config: CartConfig) -> bool:
            return True

        async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
            return [
                RemoteLogFile(
                    remote_path="/U/logs/FRC_20260329_143000_TXMAN_Q3.wpilog",
                    filename="FRC_20260329_143000_TXMAN_Q3.wpilog",
                    size_bytes=2048,
                    mtime_epoch=time.time(),
                    log_kind="wpilog",
                    is_fms=True,
                    event_code="TXMAN",
                    match_id="Q3",
                    is_stub=False,
                )
            ]

    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _DiskUsage(100 * _GIB, 99 * _GIB, 100 * 1024 * 1024))
    robot_w = RobotLogWorker(ctrl.state, adapter=_OneLogAdapter())
    assert await robot_w.sync_once() == 0
    assert ctrl.state.roborio_state.status == "error"
    assert "Low disk space" in ctrl.state.roborio_state.detail

    # 2) Full Cart NVMe skips CartTranscodeWorker without deleting raw clip.
    bdir, manifest = ctrl.state.ensure_active_match_bundle()
    raw_mov = bdir / "video" / "raw.mov"
    raw_mov.parent.mkdir(parents=True, exist_ok=True)
    raw_mov.write_bytes(b"raw")
    mov_entry = BundleFileEntry(
        relative_path="video/raw.mov",
        category="field_video",
        source_device="field-recorder-1",
        original_filename="raw.mov",
        size_bytes=3,
        sha256=compute_file_sha256(raw_mov),
    )
    ctrl.store.record_file(bdir, mov_entry)
    ctrl.transcode_worker._transcode_executor = AsyncMock(return_value=True)
    assert await ctrl.transcode_worker.process_one(manifest.bundle_id, mov_entry) is None
    assert "Low disk space" in (ctrl.state.ffmpeg_last_error or "")
    assert raw_mov.is_file()

    # 3) Full Cart NVMe stops LimelightWorker before downloading.
    from frc_match_core.config import LimelightConfig

    ll_w = LimelightWorker(ctrl.state)
    ll_cfg = LimelightConfig(name="ll-front", host="10.1.18.11", port=5807)
    ctrl.state.config.limelights.append(ll_cfg)
    ctrl.state.rebuild_limelight_states()
    monkeypatch.setattr(
        ll_w, "_fetch_recordings", AsyncMock(return_value=[{"video": "clip.avi", "size": 1000}])
    )
    monkeypatch.setattr(
        ll_w, "_wait_until_flushed", AsyncMock(return_value=({"video": "clip.avi", "size": 1000}, 1000, True))
    )
    assert await ll_w.sync_limelight(ll_cfg) == 0
    assert ctrl.state.limelight_states["ll-front"].status == "error"
    assert "Low disk space" in ctrl.state.limelight_states["ll-front"].detail

    # 4) Independent Shuttle volume: Cart NVMe has 50 GB free, Shuttle SSD has 100 MB free.
    def _per_volume_usage(path: Path) -> _DiskUsage:
        if "shuttle" in str(path):
            return _DiskUsage(100 * _GIB, 99 * _GIB, 100 * 1024 * 1024)
        return _DiskUsage(100 * _GIB, 50 * _GIB, 50 * _GIB)

    monkeypatch.setattr(shutil, "disk_usage", _per_volume_usage)
    shuttle_w = ShuttleMirrorWorker(ctrl.state)
    assert await shuttle_w.mirror_once() == 0
    assert ctrl.state.shuttle_state_obj == "error"
    assert ctrl.state.shuttle_device.detail == "Shuttle SSD full"
    assert ctrl.store.get_bundle(manifest.bundle_id)[1].sync_state.shuttle_ssd != "complete"  # type: ignore[index]

    # Cart NVMe still accepts uploads normally!
    pushed = await ctrl.media_worker.ingest_pushed_clip(
        "ok.mp4",
        io.BytesIO(b"video-ok"),
        metadata={"match_type": "Q", "match_number": 3, "event_code": "TXMAN", "season_year": 2026},
    )
    assert pushed["status"] == "ingested"

    # CartLiveStatus flags low disk appropriately.
    status = await ctrl.state.build_live_status()
    assert status.disk_cart_low is False
    assert status.disk_shuttle_low is True
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_pit_disk_metrics_and_low_disk_halts_cart_shuttle_and_postprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seed Cart bundle with 1 video file.
    cart_cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cart_cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=5, season_year=2026
    )
    bdir, manifest = ctrl.state.ensure_active_match_bundle()
    vid = bdir / "video" / "q5.mp4"
    vid.parent.mkdir(parents=True, exist_ok=True)
    vid.write_bytes(b"mp4-data")
    entry = BundleFileEntry(
        relative_path="video/q5.mp4",
        category="field_video",
        source_device="field-recorder-1",
        original_filename="q5.mp4",
        size_bytes=8,
        sha256=compute_file_sha256(vid),
    )
    ctrl.store.record_file(bdir, entry)

    # Seed Shuttle SSD copy too.
    shuttle_dir = tmp_path / "shuttle"
    shuttle_store = BundleStore(shuttle_dir)
    (shuttle_dir / ".frc-shuttle.json").write_text(
        '{"schema_version":1,"label":"FRC_SHUTTLE","team_number":118,"shuttle_id":"test-shuttle"}',
        encoding="utf-8",
    )
    sbdir, _ = shuttle_store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=5,
        display_name="Q5",
    )
    (sbdir / "video").mkdir(parents=True, exist_ok=True)
    (sbdir / "video" / "q5.mp4").write_bytes(b"mp4-data")
    shuttle_store.record_file(sbdir, entry)

    pit_archive = tmp_path / "pit_archive"
    pit_store = BundleStore(pit_archive)
    pit_ledger = TransferLedger(tmp_path / "pit.db")
    await pit_ledger.init()
    pit_status = PitLiveStatus()
    pit_cfg = PitConfig(archive_root=str(pit_archive), data_dir=str(tmp_path / "pit_data"), ffmpeg_enabled=True)
    pit_engine = PitSyncEngine(pit_cfg, pit_store, pit_ledger, pit_status)

    # 2 GB free -> Pit disk_pit_low=True (<20 GB) and video pull (<5 GB) halts without ACKing complete.
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _DiskUsage(100 * _GIB, 98 * _GIB, 2 * _GIB))
    await pit_engine.refresh_disk_usage(force=True)
    assert pit_status.disk_pit_free_gb == 2.0
    assert pit_status.disk_pit_total_gb == 100.0
    assert pit_status.disk_pit_low is True

    app = create_app(cart_cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        assert await pit_engine.sync_from_cart_http("http://127.0.0.1", http_client=api) == 0
        assert "Low disk" in pit_status.cart_detail
        assert ctrl.store.get_bundle(manifest.bundle_id)[1].sync_state.pit_pc != "complete"  # type: ignore[index]

    assert await pit_engine.sync_from_shuttle_dir(shuttle_dir) == 0
    assert "Low disk" in pit_status.shuttle_detail
    assert pit_status.shuttle_safe_to_remove is False

    # PostProcessWorker also skips on low disk.
    monkeypatch.setattr("pit_agent.postprocess.shutil.which", lambda _e: "ffmpeg")
    pp = PostProcessWorker(pit_cfg, pit_store, pit_status)
    avi = bdir / "limelight" / "c.avi"
    avi.parent.mkdir(parents=True, exist_ok=True)
    avi.write_bytes(b"avi")
    avi_entry = BundleFileEntry(
        relative_path="limelight/c.avi",
        category="limelight_video",
        source_device="ll",
        original_filename="c.avi",
        size_bytes=3,
        sha256=compute_file_sha256(avi),
    )
    pit_bdir, pit_m = pit_store.ensure_bundle(
        event_code="TXMAN", season_year=2026, match_type="Q", match_number=5, display_name="Q5"
    )
    (pit_bdir / "limelight").mkdir(parents=True, exist_ok=True)
    (pit_bdir / "limelight" / "c.avi").write_bytes(b"avi")
    pit_store.record_file(pit_bdir, avi_entry)
    assert await pp.process_one(pit_bdir, pit_m.bundle_id, avi_entry) is None

    await pit_ledger.close()
    await ctrl.ledger.close()


def test_storage_broken_symlink_negative_inputs_and_atomic_write_base_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from frc_match_core.storage import _existing_ancestor, atomic_write_json

    target_dir = tmp_path / "real_target"
    target_dir.mkdir()
    broken_link = tmp_path / "link_to_missing"
    try:
        broken_link.symlink_to(target_dir / "nested" / "missing.mp4")
    except OSError:
        # Windows without symlink privilege
        pass
    else:
        assert _existing_ancestor(broken_link) == target_dir

    # Negative needed/min_free clamped to 0 and total==0 suppresses low_warning.
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _DiskUsage(0, 0, 0))
    chk = check_disk_space(
        tmp_path, needed_bytes=-100, min_free_bytes=-50, warn_free_bytes=10 * _GIB
    )
    assert chk.ok is True
    assert chk.required_bytes == 0
    assert chk.low_warning is False

    # atomic_write_json cleans up temp file on BaseException and does not mask original error.
    orig_unlink = Path.unlink

    def _boom_replace(_src: Path | str, _dst: Path | str) -> None:
        raise KeyboardInterrupt("aborted")

    def _boom_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".tmp"):
            raise OSError(errno.EACCES, "locked")
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(KeyboardInterrupt, match="aborted"):
        atomic_write_json(tmp_path / "manifest.json", {"ok": True})
    assert list(tmp_path.glob("*.tmp")) == []

    monkeypatch.setattr(Path, "unlink", _boom_unlink)
    with pytest.raises(KeyboardInterrupt, match="aborted"):
        atomic_write_json(tmp_path / "manifest2.json", {"ok": True})


@pytest.mark.asyncio
async def test_limelight_media_robot_mid_stream_enospc_and_staging_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cart_hub.workers.media_worker import MediaClip, MediaDevice, MediaIngestAdapter
    from frc_match_core.config import LimelightConfig
    from frc_match_core.storage import StreamingAtomicWriter

    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=7, season_year=2026
    )

    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _DiskUsage(100 * _GIB, 50 * _GIB, 50 * _GIB))

    # 1) LimelightWorker mid-stream ENOSPC is NOT misclassified as disconnected robot.
    ll_w = LimelightWorker(ctrl.state)
    ll_cfg = LimelightConfig(name="ll-front", host="10.1.18.11", port=5807)
    ctrl.state.config.limelights.append(ll_cfg)
    ctrl.state.rebuild_limelight_states()
    monkeypatch.setattr(
        ll_w, "_fetch_recordings", AsyncMock(return_value=[{"video": "clip1.avi", "size": 10}, {"video": "clip2.avi", "size": 10}])
    )
    monkeypatch.setattr(
        ll_w, "_wait_until_flushed", AsyncMock(side_effect=[({"video": "clip1.avi", "size": 10}, 10, True), ({"video": "clip2.avi", "size": 10}, 10, True)])
    )
    call_count = 0

    async def _dl_side_effect(*_args: object, **_kwargs: object) -> object:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            bdir, m = ctrl.state.ensure_active_match_bundle()
            return (bdir, m, None)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(ll_w, "_download_limelight_file", _dl_side_effect)
    pulled = await ll_w.sync_limelight(ll_cfg)
    assert pulled == 1
    ll_state = ctrl.state.limelight_states["ll-front"]
    assert ll_state.status == "error"
    assert ll_state.detail == "Low disk space on Cart NVMe"
    assert ll_state.files_completed == 1
    assert ctrl.state.limelight_probed_gen.get("ll-front", -1) >= 0

    # 2) MediaIngestWorker mid-stream ENOSPC resets media.status="error" and protects _STAGING / sibling .part files.
    staging_bdir, _ = ctrl.state.ensure_staging_bundle()
    sibling_part = staging_bdir / "video" / "other.part"
    sibling_part.parent.mkdir(parents=True, exist_ok=True)
    sibling_part.write_bytes(b"in-flight")

    def _writer_enospc(self: StreamingAtomicWriter, _data: bytes) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(StreamingAtomicWriter, "write", _writer_enospc)
    with pytest.raises(OSError) as exc_info:
        await ctrl.media_worker.ingest_pushed_clip("fail.mp4", io.BytesIO(b"video-data"))
    assert exc_info.value.errno == errno.ENOSPC
    assert ctrl.state.media_state.status == "error"
    assert ctrl.state.media_state.detail == "Low disk space on Cart NVMe"
    assert sibling_part.is_file()

    with pytest.raises(OSError):
        await ctrl.media_worker.ingest_uploaded_stream("fail2.mp4", io.BytesIO(b"video-data"))
    assert ctrl.state.media_state.status == "error"
    assert ctrl.state.media_state.detail == "Low disk space on Cart NVMe"
    assert sibling_part.is_file()

    # _pull_one mid-stream ENOSPC raises DiskSpaceError and sets error detail.
    class _EnospcAdapter(MediaIngestAdapter):
        name = "mass_storage"

        async def detect_devices(self, config: CartConfig) -> list[MediaDevice]:
            return []

        async def list_clips(self, config: CartConfig, device: MediaDevice) -> list[MediaClip]:
            return []

        async def pull_clip(
            self, config: CartConfig, device: MediaDevice, clip: MediaClip, dest: Path, on_progress: object
        ) -> tuple[int, str]:
            raise OSError(errno.ENOSPC, "No space left on device")

    dev = MediaDevice(adapter_name="mass_storage", device_id="sd1", label="SD")
    clip = MediaClip(
        clip_id="c1",
        adapter_name="mass_storage",
        device_id="sd1",
        device_label="SD",
        filename="c1.mp4",
        remote_path=str(tmp_path / "c1.mp4"),
        size_bytes=10,
        mtime_epoch=time.time(),
    )
    with pytest.raises(DiskSpaceError):
        await ctrl.media_worker._pull_one(_EnospcAdapter(), dev, clip)
    assert ctrl.state.media_state.status == "error"
    assert ctrl.state.media_state.detail == "Low disk space on Cart NVMe"

    # 3) RobotLogWorker mid-stream ENOSPC sets error status and engages consecutive backoff.
    class _EnospcRioAdapter(RoboRioSftpAdapter):
        def __init__(self) -> None:
            super().__init__()
            self.list_calls = 0

        async def is_reachable(self, config: CartConfig) -> bool:
            return True

        async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
            self.list_calls += 1
            return [
                RemoteLogFile(
                    remote_path="/U/logs/FRC_TXMAN_Q7.wpilog",
                    filename="FRC_TXMAN_Q7.wpilog",
                    size_bytes=100,
                    mtime_epoch=time.time(),
                    log_kind="wpilog",
                    is_fms=True,
                    event_code="TXMAN",
                    match_id="Q7",
                    is_stub=False,
                )
            ]

    rio_adapter = _EnospcRioAdapter()
    robot_w = RobotLogWorker(ctrl.state, adapter=rio_adapter)
    monkeypatch.setattr(robot_w, "_download_one", AsyncMock(side_effect=OSError(errno.ENOSPC, "disk full")))
    assert await robot_w.sync_once() == 0
    assert ctrl.state.roborio_state.status == "error"
    assert ctrl.state.roborio_state.detail == "Low disk space on Cart NVMe"
    assert rio_adapter.list_calls == 1
    # Immediate second scan should back off without re-listing.
    assert await robot_w.sync_once() == 0
    assert rio_adapter.list_calls == 1

    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_shuttle_tiered_copy_pit_ensure_bundle_enospc_and_cart_api_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seed Cart bundle with 1 log and 1 video.
    shuttle_dir = tmp_path / "shuttle"
    shuttle_dir.mkdir()
    (shuttle_dir / ".frc-shuttle.json").write_text(
        '{"schema_version":1,"label":"FRC_SHUTTLE","team_number":118,"shuttle_id":"test-shuttle"}',
        encoding="utf-8",
    )
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        shuttle_mount_paths=[str(shuttle_dir)],
        scan_system_drives=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=9, season_year=2026
    )
    bdir, manifest = ctrl.state.ensure_active_match_bundle()
    log_file = bdir / "robot" / "q9.wpilog"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_bytes(b"wpilog-data")
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="robot/q9.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename="q9.wpilog",
            size_bytes=11,
            sha256=compute_file_sha256(log_file),
        ),
    )
    vid_file = bdir / "video" / "q9.mp4"
    vid_file.parent.mkdir(parents=True, exist_ok=True)
    vid_file.write_bytes(b"video-data")
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="video/q9.mp4",
            category="field_video",
            source_device="field-recorder-1",
            original_filename="q9.mp4",
            size_bytes=10,
            sha256=compute_file_sha256(vid_file),
        ),
    )

    # 2 GiB free on Shuttle -> copies .wpilog (1 GiB floor), skips video (5 GiB floor), stays error/incomplete.
    def _shuttle_2g(path: Path) -> _DiskUsage:
        if "shuttle" in str(path):
            return _DiskUsage(100 * _GIB, 98 * _GIB, 2 * _GIB)
        return _DiskUsage(100 * _GIB, 50 * _GIB, 50 * _GIB)

    monkeypatch.setattr(shutil, "disk_usage", _shuttle_2g)
    shuttle_w = ShuttleMirrorWorker(ctrl.state)
    assert await shuttle_w.mirror_once() == 1
    assert ctrl.state.shuttle_state_obj == "error"
    assert ctrl.state.shuttle_device.detail == "Shuttle SSD full"
    assert ctrl.store.get_bundle(manifest.bundle_id)[1].sync_state.shuttle_ssd != "complete"  # type: ignore[index]
    assert list(shuttle_dir.rglob("q9.wpilog"))
    assert not list(shuttle_dir.rglob("q9.mp4"))

    # Pit ensure_bundle ENOSPC resets previously-true shuttle_safe_to_remove to False.
    pit_shuttle = tmp_path / "pit_shuttle"
    pit_shuttle_store = BundleStore(pit_shuttle)
    (pit_shuttle / ".frc-shuttle.json").write_text(
        '{"schema_version":1,"label":"FRC_SHUTTLE","team_number":118,"shuttle_id":"test-shuttle"}',
        encoding="utf-8",
    )
    psb, _ = pit_shuttle_store.ensure_bundle(
        event_code="TXMAN", season_year=2026, match_type="Q", match_number=9, display_name="Q9"
    )
    (psb / "robot").mkdir(parents=True, exist_ok=True)
    (psb / "robot" / "q9.wpilog").write_bytes(b"wpilog-data")
    pit_shuttle_store.record_file(
        psb,
        BundleFileEntry(
            relative_path="robot/q9.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename="q9.wpilog",
            size_bytes=11,
            sha256=compute_file_sha256(psb / "robot" / "q9.wpilog"),
        ),
    )
    pit_archive = tmp_path / "pit_archive"
    pit_store = BundleStore(pit_archive)
    pit_ledger = TransferLedger(tmp_path / "pit.db")
    await pit_ledger.init()
    pit_status = PitLiveStatus(shuttle_safe_to_remove=True)
    pit_cfg = PitConfig(archive_root=str(pit_archive), data_dir=str(tmp_path / "pit_data"), ffmpeg_enabled=False)
    pit_engine = PitSyncEngine(pit_cfg, pit_store, pit_ledger, pit_status)
    monkeypatch.setattr(pit_store, "ensure_bundle", lambda **_kw: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
    assert await pit_engine.sync_from_shuttle_dir(pit_shuttle) == 0
    assert pit_status.shuttle_safe_to_remove is False
    assert "Low disk" in pit_status.shuttle_detail

    # Cart /api/update/apply mkdir ENOSPC returns 507 and resets update_state="error".
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _DiskUsage(100 * _GIB, 50 * _GIB, 50 * _GIB))
    ctrl.state.update_state = "requested"
    ctrl.state.update_requested_version = "9.9.9"
    ctrl.state.update_confirmed_ip = "127.0.0.1"
    ctrl.deploy_executor = AsyncMock()
    import frc_match_core.updater as upd_mod
    from cart_hub import app as cart_app_mod

    monkeypatch.setattr(cart_app_mod, "verify_release_signature", lambda *a, **kw: True)
    monkeypatch.setattr(upd_mod, "verify_release_signature", lambda *a, **kw: True)
    orig_mkdir = Path.mkdir

    def _fail_updates_mkdir(self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        if "updates" in self.parts and "incoming" in self.parts:
            raise OSError(errno.ENOSPC, "disk full")
        orig_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", _fail_updates_mkdir)
    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        upd_res = await api.post(
            "/api/update/apply",
            data={"version": "9.9.9", "sha256": "a" * 64, "signature": "sig"},
            files={"package": ("team118-mars-9.9.9.zip", b"zip-bytes", "application/zip")},
        )
        assert upd_res.status_code == 507
        assert ctrl.state.update_state == "error"

    await pit_ledger.close()
    await ctrl.ledger.close()
