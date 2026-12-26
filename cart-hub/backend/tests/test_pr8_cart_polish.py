"""Focused tests for Cart Hub backend worker polish and debrief_ack formatting."""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from cart_hub.workers import transcode_worker as transcode_mod
from cart_hub.workers.media_worker import MassStorageAdapter, MediaDevice
from cart_hub.workers.transcode_worker import CartTranscodeWorker
from frc_match_core import BundleFileEntry, SortDecision, compute_file_sha256
from frc_match_core.config import LimelightConfig
from frc_match_core.models import utc_now
from frc_match_core.storage import DiskSpaceError

from tools.mock_media_drop import create_mock_video, init_mock_shuttle


def _make_config(tmp_path: Path, **overrides: object) -> CartConfig:
    return CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        **overrides,  # type: ignore[arg-type]
    )


def _seed_dummy_file(
    ctrl: CartHubController,
    *,
    event_code: str = "TXHOU",
    season_year: int = 2026,
    match_type: str = "Q",
    match_number: int = 42,
    display_name: str = "Q42",
    rel_path: str = "robot/log.wpilog",
    category: str = "robot_log",
    source_device: str = "roborio",
    payload: bytes = b"dummy-payload-118",
) -> tuple[Path, str, BundleFileEntry]:
    bdir, manifest = ctrl.store.ensure_bundle(
        event_code=event_code,
        season_year=season_year,
        match_type=match_type,
        match_number=match_number,
        display_name=display_name,
    )
    target = bdir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    entry = BundleFileEntry(
        relative_path=rel_path,
        category=category,  # type: ignore[arg-type]
        source_device=source_device,
        original_filename=target.name,
        size_bytes=len(payload),
        sha256=compute_file_sha256(target),
        ingested_at=utc_now(),
    )
    ctrl.store.record_file(bdir, entry)
    return bdir, manifest.bundle_id, entry


@pytest.mark.asyncio
async def test_debrief_ack_formats_finals_and_preserves_custom_detail(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    finals_ids = []
    for num in (14, 15, 16):
        _, bid, _ = _seed_dummy_file(
            ctrl,
            season_year=2026,
            match_type="E",
            match_number=num,
            display_name=f"E{num}",
        )
        finals_ids.append((num, bid))

    _, pre2023_bid, _ = _seed_dummy_file(
        ctrl,
        season_year=2022,
        match_type="E",
        match_number=14,
        display_name="E14",
    )
    _, elim11_bid, _ = _seed_dummy_file(
        ctrl,
        season_year=2026,
        match_type="E",
        match_number=11,
        display_name="E11",
    )

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        for num, bid in finals_ids:
            resp = await api.post(
                "/api/debrief/ack",
                json={"device_id": "tab-1", "label": "Tab 1", "bundle_id": bid, "files_synced": 1},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["synced_display_name"] == f"E{num}"
            assert data["detail"] == f"F{num - 13} synced · Ready to grab"

        # Pre-2023 E14 and non-finals E11 keep their manifest display_name.
        for bid, expected in ((pre2023_bid, "E14"), (elim11_bid, "E11")):
            resp = await api.post(
                "/api/debrief/ack",
                json={"device_id": "tab-1", "label": "Tab 1", "bundle_id": bid, "files_synced": 1},
            )
            assert resp.status_code == 200
            assert resp.json()["detail"] == f"{expected} synced · Ready to grab"

        # Caller-supplied detail is preserved (stripped), while blank falls back to formatted default.
        custom = await api.post(
            "/api/debrief/ack",
            json={
                "device_id": "tab-1",
                "label": "Tab 1",
                "bundle_id": finals_ids[0][1],
                "files_synced": 2,
                "detail": "  Custom F1 ready note  ",
            },
        )
        assert custom.status_code == 200
        assert custom.json()["detail"] == "Custom F1 ready note"

        blank = await api.post(
            "/api/debrief/ack",
            json={
                "device_id": "tab-1",
                "label": "Tab 1",
                "bundle_id": finals_ids[0][1],
                "files_synced": 2,
                "detail": "   ",
            },
        )
        assert blank.status_code == 200
        assert blank.json()["detail"] == "F1 synced · Ready to grab"


@pytest.mark.asyncio
async def test_shuttle_worker_clears_stale_error_and_notifies(tmp_path: Path) -> None:
    shuttle_dir = tmp_path / "shuttle_ssd"
    init_mock_shuttle(shuttle_dir, team_number=118)
    cfg = _make_config(tmp_path, shuttle_mount_paths=[str(shuttle_dir)])
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    _seed_dummy_file(ctrl)

    copied = await ctrl.shuttle_worker.mirror_once()
    assert copied == 1
    assert ctrl.state.shuttle_state_obj == "synced"
    assert ctrl.state.shuttle_device.status == "complete"
    assert ctrl.state.shuttle_device.error is None

    # Inject stale error while status/state/detail already match healthy target state.
    ctrl.state.shuttle_device.error = "Transient I/O error"
    notify_calls: list[bool] = []
    orig_notify = ctrl.state.notify

    async def _spy_notify(*, force: bool = False) -> None:
        notify_calls.append(force)
        await orig_notify(force=force)

    ctrl.state.notify = _spy_notify  # type: ignore[method-assign]

    copied_again = await ctrl.shuttle_worker.mirror_once()
    assert copied_again == 0
    assert ctrl.state.shuttle_state_obj == "synced"
    assert ctrl.state.shuttle_device.status == "complete"
    assert ctrl.state.shuttle_device.error is None
    assert True in notify_calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fail_stage", "exc_factory", "expected_pulled"),
    [
        ("clip", lambda: DiskSpaceError("disk full on clip"), 0),
        ("clip", lambda: OSError(errno.ENOSPC, "No space left on device"), 0),
        ("manifest", lambda: OSError(errno.ENOSPC, "No space left on device"), 1),
        ("bootlog", lambda: OSError(errno.ENOSPC, "No space left on device"), 1),
    ],
)
async def test_limelight_worker_routes_enospc_through_shared_helper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_stage: str,
    exc_factory: object,
    expected_pulled: int,
) -> None:
    ll_cfg = LimelightConfig(name="limelight-front", host="127.0.0.1", port=5807)
    cfg = _make_config(tmp_path, limelights=[ll_cfg])
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    bdir, bid, video_entry = _seed_dummy_file(
        ctrl,
        rel_path="limelight/limelight-front/clip_001.avi",
        category="limelight_video",
        source_device="limelight:limelight-front",
    )
    found = ctrl.store.get_bundle(bid)
    assert found is not None
    manifest = found[1]
    decision = SortDecision(
        target_kind="match",
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=42,
        display_name="Q42",
        event_dir=manifest.event_dir,
        match_dir=manifest.match_dir,
        confidence="verified",
        reason="test",
    )
    rec = {
        "video": "clip_001.avi",
        "size": video_entry.size_bytes,
        "manifest": "clip_001_manifest.jsonl",
        "bootlog": "clip_001_bootlog.txt.gz",
    }

    worker = ctrl.limelight_worker
    monkeypatch.setattr(worker, "_fetch_recordings", AsyncMock(return_value=[rec]))
    monkeypatch.setattr(worker, "_wait_until_flushed", AsyncMock(return_value=(rec, 1024, True)))
    monkeypatch.setattr(worker, "_is_clip_ingested", AsyncMock(return_value=False))

    exc = exc_factory()  # type: ignore[operator]
    call_log: list[str] = []

    async def _fake_download(
        _client: object,
        _cfg: LimelightConfig,
        filename: str,
        category: str,
        **_kwargs: object,
    ) -> tuple[Path, object, SortDecision]:
        if category == "limelight_video" and fail_stage == "clip":
            raise exc
        if category == "limelight_manifest" and fail_stage == "manifest":
            raise exc
        if category == "limelight_bootlog" and fail_stage == "bootlog":
            raise exc
        return bdir, manifest, decision

    monkeypatch.setattr(worker, "_download_limelight_file", _fake_download)

    cache_calls: list[bool] = []
    monkeypatch.setattr(
        ctrl.state, "invalidate_disk_usage_cache", lambda: cache_calls.append(True)
    )
    notify_forces: list[bool] = []

    async def _spy_notify(*, force: bool = False) -> None:
        notify_forces.append(force)

    monkeypatch.setattr(ctrl.state, "notify", _spy_notify)

    orig_handle = worker._handle_enospc

    async def _spy_handle(*args: object, **kwargs: object) -> int:
        call_log.append(str(args[4]))
        return await orig_handle(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(worker, "_handle_enospc", _spy_handle)
    ctrl.state.shuttle_sync_event.clear()

    pulled = await worker.sync_limelight(ll_cfg)
    assert pulled == expected_pulled
    assert call_log == [fail_stage]
    assert cache_calls == [True]
    assert True in notify_forces
    ll_state = ctrl.state.limelight_states[ll_cfg.name]
    assert ll_state.status == "error"
    assert ll_state.current_file is None
    assert ll_state.detail == "Low disk space on Cart NVMe"
    assert ll_state.error == str(exc)
    assert ctrl.state.limelight_probed_gen[ll_cfg.name] == ctrl.state.robot_connect_gen
    if expected_pulled > 0:
        assert ll_state.files_completed == expected_pulled
        assert ctrl.state.shuttle_sync_event.is_set()
    else:
        assert ll_state.files_completed == 0
        assert not ctrl.state.shuttle_sync_event.is_set()


@pytest.mark.asyncio
async def test_transcode_worker_disk_deferred_retries_after_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_config(tmp_path, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    _, bid, avi_entry = _seed_dummy_file(
        ctrl,
        rel_path="limelight/ll/clip.avi",
        category="limelight_video",
        source_device="limelight:ll",
        payload=b"fake-avi-bytes",
    )

    async def _noop_executor(_src: Path, _part: Path) -> bool:
        return True

    worker = CartTranscodeWorker(ctrl.state, transcode_executor=_noop_executor)
    worker.DISK_RETRY_INTERVAL_SECONDS = 10.0

    fake_now = 100.0
    monkeypatch.setattr(transcode_mod.time, "monotonic", lambda: fake_now)

    def _raise_disk_full(*_args: object, **_kwargs: object) -> None:
        raise DiskSpaceError("Cart NVMe full")

    monkeypatch.setattr(transcode_mod, "ensure_disk_space", _raise_disk_full)

    res = await worker.process_one(bid, avi_entry)
    assert res is None
    assert worker._disk_deferred is True
    assert worker._last_disk_retry_mono == 100.0
    assert ctrl.state.ffmpeg_last_error == "Low disk space on Cart NVMe; skipping conversion"

    # Before retry interval elapses, stays deferred without re-checking disk.
    fake_now = 105.0
    assert await worker.maybe_retry_disk_deferred() == 0
    assert worker._disk_deferred is True

    # After interval elapses while disk is still full, stays deferred.
    fake_now = 111.0
    assert await worker.maybe_retry_disk_deferred() == 0
    assert worker._disk_deferred is True
    assert worker._last_disk_retry_mono == 111.0

    # Transient OSError also keeps job deferred.
    def _raise_oserror(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "transient I/O error")

    monkeypatch.setattr(transcode_mod, "ensure_disk_space", _raise_oserror)
    fake_now = 122.0
    assert await worker.maybe_retry_disk_deferred() == 0
    assert worker._disk_deferred is True

    # Once disk space recovers, clears deferral and re-enqueues pending clip.
    monkeypatch.setattr(transcode_mod, "ensure_disk_space", lambda *_a, **_kw: None)
    fake_now = 133.0
    added = await worker.maybe_retry_disk_deferred()
    assert added == 1
    assert worker._disk_deferred is False
    assert worker._queue.qsize() == 1


def test_mass_storage_depth_bound_and_hidden_skip_pruning(tmp_path: Path) -> None:
    root = tmp_path / "sd_card"
    included = [
        root / "d0.mp4",
        root / "DCIM" / "d1.mp4",
        root / "DCIM" / "100GOPRO" / "d2.mp4",
        root / "PRIVATE" / "M4ROOT" / "CLIP" / "d3.mp4",
    ]
    excluded = [
        root / "PRIVATE" / "M4ROOT" / "CLIP" / "TOO_DEEP" / "d4.mp4",
        root / ".hidden" / "hid.mp4",
        root / ".dotfile.mp4",
        root / "$RECYCLE.BIN" / "trash.mp4",
        root / ".Trashes" / "t.mp4",
    ]
    for path in included + excluded:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video-bytes")

    adapter = MassStorageAdapter()
    dev = MediaDevice(
        adapter_name=adapter.name,
        device_id="storage:sd_card",
        label="SD/USB (sd_card)",
        root_path=root,
    )
    clips = adapter._list_clips_sync(dev)
    assert {c.filename for c in clips} == {"d0.mp4", "d1.mp4", "d2.mp4", "d3.mp4"}


@pytest.mark.asyncio
async def test_media_worker_reports_skipped_old_clips_warning(tmp_path: Path) -> None:
    media_dir = tmp_path / "media_old"
    dcim_dir = media_dir / "DCIM"
    dcim_dir.mkdir(parents=True)
    old_ts = time.time() - (120 * 60)
    clip1 = create_mock_video(dcim_dir, filename="old_1.mp4", size_bytes=16_000)
    clip2 = create_mock_video(dcim_dir, filename="old_2.mp4", size_bytes=16_000)
    os.utime(clip1, (old_ts, old_ts))
    os.utime(clip2, (old_ts, old_ts))

    cfg = _make_config(
        tmp_path,
        media_watch_dirs=[str(media_dir)],
        media_recency_minutes=60,
        auto_pull_media=True,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    pulled = await ctrl.media_worker.sync_once()
    assert pulled == 0
    assert ctrl.state.media_state.status == "idle"
    assert (
        ctrl.state.media_state.detail
        == "Connected (SD/USB (media_old)) · 2 older clips skipped (>60m) — use Import video manually"
    )

    clip2.unlink()
    pulled_single = await ctrl.media_worker.sync_once()
    assert pulled_single == 0
    assert (
        ctrl.state.media_state.detail
        == "Connected (SD/USB (media_old)) · 1 older clip skipped (>60m) — use Import video manually"
    )

    clip1.unlink()
    pulled_empty = await ctrl.media_worker.sync_once()
    assert pulled_empty == 0
    assert ctrl.state.media_state.detail == "Connected (SD/USB (media_old)) · No new clips"
