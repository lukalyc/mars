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
