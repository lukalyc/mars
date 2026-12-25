"""Tests for PR 1: video pipeline reliability, HW encoder fallback, Finals labels, and staging race fix."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from cart_hub.workers.limelight_worker import LimelightWorker
from cart_hub.workers.robot_worker import RemoteLogFile, RoboRioSftpAdapter, RobotLogWorker
from debrief_agent.config import DebriefConfig
from debrief_agent.sync import DebriefSyncEngine
from frc_match_core.config import load_yaml_dict
from frc_match_core.models import BundleFileEntry, utc_now
from frc_match_core.parser import parse_manual_match_label, parse_video_match_label
from frc_match_core.video_transcode import (
    VideoColorInfo,
    build_mp4_transcode_args,
    clear_encoder_caches,
    mark_encoder_failed,
    needs_field_video_transcode,
    resolve_video_encoder,
)
from pit_agent.cloud_uploader import CloudUploadWorker
from pit_agent.config import PitConfig
from pit_agent.sync_engine import PitLiveStatus


def test_finals_match_label_normalization(tmp_path: Path) -> None:
    assert parse_manual_match_label("F1") == ("E", 14)
    assert parse_manual_match_label("f2") == ("E", 15)
    assert parse_manual_match_label("F 3") == ("E", 16)
    assert parse_manual_match_label("F4") is None
    assert parse_manual_match_label("F0") is None

    hint_fn = parse_video_match_label("2026_TXMAN_F2_field-side.mp4")
    assert hint_fn is not None
    assert (hint_fn.match_type, hint_fn.match_number, hint_fn.event_code) == ("E", 15, "TXMAN")

    hint_only = parse_video_match_label("F1_clip.mov")
    assert hint_only is not None
    assert (hint_only.match_type, hint_only.match_number) == ("E", 14)

    sidecar = tmp_path / "clip.match.json"
    sidecar.write_text(
        json.dumps({"match_label": "F3", "event_code": "TXHOU", "season_year": 2026}),
        encoding="utf-8",
    )
    hint_sc = parse_video_match_label("clip.mp4", sidecar_path=sidecar)
    assert hint_sc is not None
    assert (hint_sc.match_type, hint_sc.match_number, hint_sc.event_code) == ("E", 16, "TXHOU")


def test_load_yaml_dict_handles_utf8_bom(tmp_path: Path) -> None:
    cfg = tmp_path / "cart.yaml"
    cfg.write_bytes(b"\xef\xbb\xbfteam_number: 118\ndefault_event_code: TXMAN\n")
    assert load_yaml_dict(cfg) == {"team_number": 118, "default_event_code": "TXMAN"}


def test_needs_field_video_transcode_policy() -> None:
    clean_sdr = VideoColorInfo(
        codec_name="h264", pix_fmt="yuv420p", color_transfer="bt709", color_range="tv"
    )
    assert needs_field_video_transcode(Path("match.mp4"), clean_sdr) is False
    assert needs_field_video_transcode(Path("match.mov"), clean_sdr) is True
    assert (
        needs_field_video_transcode(
            Path("match.mp4"),
            VideoColorInfo(codec_name="hevc", pix_fmt="yuv420p", color_range="tv"),
        )
        is True
    )
    assert (
        needs_field_video_transcode(
            Path("match.mp4"),
            VideoColorInfo(
                codec_name="h264", pix_fmt="yuv420p10le", color_transfer="bt709", color_range="tv"
            ),
        )
        is True
    )
    assert (
        needs_field_video_transcode(
            Path("match.mp4"),
            VideoColorInfo(
                codec_name="h264", pix_fmt="yuv420p", color_transfer="arib-std-b67", color_range="tv"
            ),
        )
        is True
    )
    assert (
        needs_field_video_transcode(
            Path("match.mp4"),
            VideoColorInfo(codec_name="h264", pix_fmt="yuv420p", color_range="pc"),
        )
        is True
    )
    assert needs_field_video_transcode(Path("stub.mp4"), VideoColorInfo()) is False


def test_build_mp4_transcode_args_hw_and_audio_mapping() -> None:
    color = VideoColorInfo(
        color_transfer="bt709",
        color_primaries="bt709",
        color_space="bt709",
        color_range="tv",
        pix_fmt="yuv420p",
        codec_name="hevc",
        has_audio=True,
        audio_codec="pcm_s16le",
    )
    qsv_args = build_mp4_transcode_args(
        "ffmpeg", Path("in.mov"), Path("out.part"), color, supports_zscale=True, encoder="h264_qsv", map_audio=True
    )
    assert "h264_qsv" in qsv_args
    assert "-global_quality" in qsv_args
    assert "-x264-params" not in qsv_args
    assert "-crf" not in qsv_args
    assert "-bsf:v" in qsv_args
    assert "-sn" in qsv_args and "-dn" in qsv_args
    assert "-c:a" in qsv_args and "aac" in qsv_args

    mf_args = build_mp4_transcode_args(
        "ffmpeg",
        Path("in.mov"),
        Path("out.part"),
        VideoColorInfo(color_transfer="bt709", has_audio=True, audio_codec="aac"),
        supports_zscale=True,
        encoder="h264_mf",
        map_audio=True,
    )
    assert "h264_mf" in mf_args
    assert "-rate_control" in mf_args
    assert "-x264-params" not in mf_args
    assert "copy" in mf_args


@pytest.mark.asyncio
async def test_resolve_video_encoder_fallback_and_demotion(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_encoder_caches()
    calls: list[str] = []

    async def fake_probe(ffmpeg_bin: str, encoder: str, timeout_seconds: float = 10.0) -> bool:
        calls.append(encoder)
        return encoder == "h264_qsv"

    monkeypatch.setattr("frc_match_core.video_transcode.probe_hw_encoder", fake_probe)
    assert await resolve_video_encoder("ffmpeg", "software") == "libx264"
    assert await resolve_video_encoder("ffmpeg", "auto") == "h264_qsv"

    # Once demoted, auto skips h264_qsv and falls back to libx264 (since fake h264_mf is False)
    mark_encoder_failed("ffmpeg", "h264_qsv")

    async def fake_probe_respecting_failed(ffmpeg_bin: str, encoder: str, timeout_seconds: float = 10.0) -> bool:
        from frc_match_core.video_transcode import _failed_encoders

        return (ffmpeg_bin, encoder) not in _failed_encoders and encoder == "h264_qsv"

    monkeypatch.setattr("frc_match_core.video_transcode.probe_hw_encoder", fake_probe_respecting_failed)
    assert await resolve_video_encoder("ffmpeg", "auto") == "libx264"
    clear_encoder_caches()


@pytest.mark.asyncio
async def test_staging_race_ignores_in_flight_robot_batch(tmp_path: Path) -> None:
    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=42, season_year=2026
    )

    sdir, _ = ctrl.state.ensure_staging_bundle()
    (sdir / "robot").mkdir(parents=True, exist_ok=True)
    (sdir / "robot" / "FRC_20260329_143000.wpilog").write_bytes(b"wpilog-data")
    ctrl.store.record_file(
        sdir,
        BundleFileEntry(
            relative_path="robot/FRC_20260329_143000.wpilog",
            category="robot_log",
            source_device="roborio-10.1.18.2",
            original_filename="FRC_20260329_143000.wpilog",
            size_bytes=11,
            sha256="a" * 64,
            sort_confidence="needs_review",
            sort_reason="Staging for routing",
        ),
    )
    # Without an active in-memory robot batch, orphaned "Staging for routing" MUST be treated
    # as unresolved so restarts never silently bypass staging.
    assert ctrl.state.has_unresolved_staged_files() is True

    # While RobotLogWorker has an active batch in memory, LimelightWorker and /api/ds/upload
    # should route to Active Match Q42, not _STAGING_INBOX.
    ctrl.state._robot_batch_in_progress = True
    assert ctrl.state.has_unresolved_staged_files() is False

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        ds_res = await api.post(
            "/api/ds/upload",
            files={"file": ("2026_03_29 14_30_00.dslog", b"ds-bytes", "application/octet-stream")},
        )
        assert ds_res.status_code == 200
        assert ds_res.json()["bundle_id"] != "_STAGING_INBOX"
        assert ds_res.json()["display_name"] == "Q42"

    ctrl.state._robot_batch_in_progress = False
    assert ctrl.state.recover_interrupted_staging_files() == 1
    staged_after = ctrl.store.get_bundle("_STAGING_INBOX")
    assert staged_after is not None
    assert staged_after[1].files[0].sort_reason == "Interrupted batch — review match"
    assert ctrl.state.has_unresolved_staged_files() is True

    # Once an operator-triage file arrives, has_unresolved_staged_files() remains True.
    ctrl.store.record_file(
        sdir,
        BundleFileEntry(
            relative_path="robot/mismatch.wpilog",
            category="robot_log",
            source_device="roborio-10.1.18.2",
            original_filename="mismatch.wpilog",
            size_bytes=5,
            sha256="b" * 64,
            sort_confidence="needs_review",
            sort_reason="FMS label mismatch",
        ),
    )
    assert ctrl.state.has_unresolved_staged_files() is True
    assert LimelightWorker(ctrl.state).state.has_unresolved_staged_files() is True
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_robot_worker_backs_off_on_error_and_cleans_part_on_cancel(tmp_path: Path) -> None:
    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    class _FailingListAdapter(RoboRioSftpAdapter):
        def __init__(self) -> None:
            super().__init__()
            self.list_calls = 0

        async def is_reachable(self, config: CartConfig) -> bool:
            return True

        async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
            self.list_calls += 1
            raise RuntimeError("sftp boom")

    adapter = _FailingListAdapter()
    worker = RobotLogWorker(ctrl.state, adapter=adapter)
    worker._idle_rescan_interval = 60.0
    await worker.sync_once()
    assert ctrl.state.roborio_state.status == "error"
    await worker.sync_once()
    assert adapter.list_calls == 1

    # Verify BaseException (CancelledError) removes .part files.
    class _CancelAdapter(RoboRioSftpAdapter):
        async def _get_sftp(self, config: CartConfig):
            raise asyncio.CancelledError()

    dest = tmp_path / "dl" / "match.wpilog"
    with pytest.raises(asyncio.CancelledError):
        await _CancelAdapter().download_log(
            cfg,
            RemoteLogFile(
                remote_path="/U/logs/m.wpilog",
                filename="m.wpilog",
                size_bytes=10,
                mtime_epoch=1.0,
                log_kind="wpilog",
                is_fms=True,
                event_code="TXMAN",
                match_id="Q1",
                is_stub=False,
            ),
            dest,
        )
    assert not list((tmp_path / "dl").glob("*.part"))
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_field_video_replace_in_place_mov_and_same_path_mp4(tmp_path: Path) -> None:
    async def fake_exec(src: Path, part_dest: Path) -> bool:
        part_dest.write_bytes(b"converted-sdr-h264-" + src.name.encode())
        return True

    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg, transcode_executor=fake_exec)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=42, season_year=2026
    )
    bdir, manifest = ctrl.state.ensure_active_match_bundle()

    # Case A: .mov -> .mp4 replaces raw, preserves metadata, emits delete_file, keeps ledger dup ACK
    mov_rel = "video/iphone_q42.mov"
    mov_path = bdir / mov_rel
    mov_path.parent.mkdir(parents=True, exist_ok=True)
    mov_path.write_bytes(b"raw-hlg-mov")
    mov_sha = "1" * 64
    mov_entry = BundleFileEntry(
        relative_path=mov_rel,
        category="field_video",
        source_device="field-recorder-1",
        original_filename="iphone_q42.mov",
        size_bytes=11,
        sha256=mov_sha,
        ingested_at=utc_now(),
        camera_view="Field-side",
        title_card_seconds=1.0,
        duration_seconds=142.5,
    )
    ctrl.store.record_file(bdir, mov_entry)
    await ctrl.ledger.mark_ingested(
        source_id="field-recorder-1",
        original_name="iphone_q42.mov",
        size_bytes=11,
        mtime_epoch=100.0,
        sha256=mov_sha,
        bundle_id=manifest.bundle_id,
        relative_path=mov_rel,
    )

    assert await ctrl.transcode_worker.enqueue_bundle_entry(manifest.bundle_id, mov_entry) is True
    assert ctrl.state.is_file_pending_transcode(manifest.bundle_id, mov_rel) is True

    # Debrief defers the pending raw field_video while keeping robot logs synced.
    d_engine = DebriefSyncEngine(DebriefConfig(data_dir=str(tmp_path / "d"), archive_root=str(tmp_path / "da")))
    log_entry = BundleFileEntry(
        relative_path="robot/q42.wpilog",
        category="robot_log",
        source_device="rio",
        original_filename="q42.wpilog",
        size_bytes=4,
        sha256="9" * 64,
    )
    m_with_log = ctrl.store.record_file(bdir, log_entry)
    selected = d_engine._select_bundle_entries(
        m_with_log,
        pending_transcode={manifest.bundle_id},
        pending_transcode_files={(manifest.bundle_id, mov_rel)},
    )
    assert [e.relative_path for e in selected] == ["robot/q42.wpilog"]

    assert await ctrl.transcode_worker.drain_once() == 1
    assert ctrl.state.is_file_pending_transcode(manifest.bundle_id, mov_rel) is False
    updated = ctrl.store.get_bundle(manifest.bundle_id)
    assert updated is not None
    rels = [f.relative_path for f in updated[1].files]
    assert "video/iphone_q42.mp4" in rels
    assert "video/iphone_q42.mov" not in rels
    assert not mov_path.exists()
    mp4_meta = next(f for f in updated[1].files if f.relative_path == "video/iphone_q42.mp4")
    assert mp4_meta.camera_view == "Field-side"
    assert mp4_meta.title_card_seconds == 1.0
    assert mp4_meta.duration_seconds == 142.5
    assert mp4_meta.source_device.endswith(":ffmpeg")

    edits = await ctrl.ledger.list_edits()
    assert any(
        op.op_type == "delete_file" and op.src_relative_path == mov_rel and op.file_sha256 == mov_sha
        for op in edits
    )

    # Field Recorder duplicate ACK still echoes original SHA-256 even after .mov -> .mp4 replace
    dup_row = await ctrl.ledger.get_ingested_by_sha256(mov_sha)
    assert dup_row is not None
    ack = ctrl.media_worker._build_duplicate_ack(dup_row)
    assert ack is not None
    assert ack["sha256"] == mov_sha
    assert ack["transcoded"] is True

    # Case B: same-path .mp4 -> .mp4 does NOT emit delete_file!
    edit_count_before = len(edits)
    mp4_rel = "video/hevc_q42.mp4"
    mp4_path = bdir / mp4_rel
    mp4_path.write_bytes(b"raw-hevc-mp4")
    raw_mp4_entry = BundleFileEntry(
        relative_path=mp4_rel,
        category="field_video",
        source_device="field-recorder-1",
        original_filename="hevc_q42.mp4",
        size_bytes=12,
        sha256="2" * 64,
        ingested_at=utc_now(),
    )
    ctrl.store.record_file(bdir, raw_mp4_entry)
    assert await ctrl.transcode_worker.enqueue_bundle_entry(manifest.bundle_id, raw_mp4_entry) is True
    assert await ctrl.transcode_worker.drain_once() == 1
    assert len(await ctrl.ledger.list_edits()) == edit_count_before
    final_bundle = ctrl.store.get_bundle(manifest.bundle_id)
    assert final_bundle is not None
    replaced = next(f for f in final_bundle[1].files if f.relative_path == mp4_rel)
    assert replaced.sha256 != "2" * 64
    assert replaced.source_device.endswith(":ffmpeg")
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_cloud_uploader_waits_for_manifest_json_before_marking_complete(tmp_path: Path) -> None:
    from frc_match_core import BundleStore, TransferLedger, compute_file_sha256

    archive = tmp_path / "pit_archive"
    store = BundleStore(archive)
    ledger = TransferLedger(tmp_path / "pit.db")
    await ledger.init()
    bdir, manifest = store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
    )
    log_p = bdir / "robot" / "q1.wpilog"
    log_p.parent.mkdir(parents=True, exist_ok=True)
    log_p.write_bytes(b"log")
    l_sha = compute_file_sha256(log_p)
    store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="robot/q1.wpilog",
            category="robot_log",
            source_device="rio",
            original_filename="q1.wpilog",
            size_bytes=3,
            sha256=l_sha,
        ),
    )
    cfg = PitConfig(archive_root=str(archive), data_dir=str(tmp_path), rclone_enabled=True, rclone_remote="local:/tmp/x")
    worker = CloudUploadWorker(cfg, store, ledger, PitLiveStatus(), upload_executor=AsyncMock())
    await ledger.mark_sync_status(
        bundle_id=manifest.bundle_id,
        relative_path="robot/q1.wpilog",
        target="google_drive",
        sha256=l_sha,
        status="complete",
    )
    await worker._refresh_bundle_cloud_status(manifest.bundle_id)
    assert store.get_bundle(manifest.bundle_id)[1].sync_state.google_drive != "complete"  # type: ignore[index]

    m_sha = compute_file_sha256(bdir / "manifest.json")
    await ledger.mark_sync_status(
        bundle_id=manifest.bundle_id,
        relative_path="manifest.json",
        target="google_drive",
        sha256=m_sha,
        status="complete",
    )
    await worker._refresh_bundle_cloud_status(manifest.bundle_id)
    assert store.get_bundle(manifest.bundle_id)[1].sync_state.google_drive == "complete"  # type: ignore[index]
    await ledger.close()


def test_finals_aperture_regex_and_sidecar_float_rejection(tmp_path: Path) -> None:
    assert parse_video_match_label("clip_f1.8.mp4") is None
    assert parse_video_match_label("clip_f2.8.mp4") is None
    assert parse_video_match_label("TXMAN_F2.0.mp4") is None
    assert parse_video_match_label("2026_TXMAN_F2.mp4") is not None

    sidecar = tmp_path / "bad_float.match.json"
    sidecar.write_text(
        json.dumps({"match_type": "F", "match_number": 1.9, "event_code": "TXHOU", "season_year": 2026}),
        encoding="utf-8",
    )
    assert parse_video_match_label("clip.mp4", sidecar_path=sidecar) is None


def test_hdr_untonemapped_hw_encoder_emits_h273_bsf() -> None:
    hdr = VideoColorInfo(
        color_transfer="arib-std-b67",
        color_primaries="bt2020",
        color_space="bt2020nc",
        color_range="tv",
        pix_fmt="yuv420p10le",
        codec_name="hevc",
    )
    qsv_args = build_mp4_transcode_args(
        "ffmpeg",
        Path("in.mov"),
        Path("out.part"),
        hdr,
        supports_zscale=False,
        encoder="h264_qsv",
        map_audio=True,
    )
    assert "-bsf:v" in qsv_args
    bsf = qsv_args[qsv_args.index("-bsf:v") + 1]
    assert "colour_primaries=9" in bsf
    assert "transfer_characteristics=18" in bsf
    assert "matrix_coefficients=9" in bsf


@pytest.mark.asyncio
async def test_probe_hw_encoder_checks_tv_range_and_cancel_does_not_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from frc_match_core.video_transcode import (
        _hw_encoder_probe_cache,
        probe_hw_encoder,
    )

    clear_encoder_caches()
    monkeypatch.setattr(
        "frc_match_core.video_transcode.resolve_ffprobe_executable", lambda _ff: "ffprobe"
    )

    class _CancelProc:
        def kill(self) -> None:
            pass

        async def wait(self) -> int:
            return -9

        async def communicate(self) -> tuple[bytes, bytes]:
            raise asyncio.CancelledError()

    async def _spawn_cancel(*_args: object, **_kwargs: object) -> _CancelProc:
        return _CancelProc()

    monkeypatch.setattr(
        "frc_match_core.video_transcode.asyncio.create_subprocess_exec", _spawn_cancel
    )
    with pytest.raises(asyncio.CancelledError):
        await probe_hw_encoder("ffmpeg", "h264_qsv")
    assert ("ffmpeg", "h264_qsv") not in _hw_encoder_probe_cache

    class _OkProc:
        returncode = 0

        def kill(self) -> None:
            pass

        async def wait(self) -> int:
            return 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    async def _spawn_ok(*args: object, **_kwargs: object) -> _OkProc:
        Path(str(args[-1])).write_bytes(b"mp4")
        return _OkProc()

    async def _probe_pc(*_args: object, **_kwargs: object) -> VideoColorInfo:
        return VideoColorInfo(
            codec_name="h264",
            pix_fmt="yuv420p",
            color_primaries="bt709",
            color_transfer="bt709",
            color_space="bt709",
            color_range="pc",
        )

    monkeypatch.setattr(
        "frc_match_core.video_transcode.asyncio.create_subprocess_exec", _spawn_ok
    )
    monkeypatch.setattr("frc_match_core.video_transcode.probe_video_color", _probe_pc)
    assert await probe_hw_encoder("ffmpeg", "h264_qsv") is False
    clear_encoder_caches()


@pytest.mark.asyncio
async def test_transcode_priority_queue_and_probe_pending_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    async def fake_exec(src: Path, part_dest: Path) -> bool:
        order.append(src.name)
        part_dest.write_bytes(b"mp4-" + src.name.encode())
        return True

    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg, transcode_executor=fake_exec)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=7, season_year=2026
    )
    bdir, manifest = ctrl.state.ensure_active_match_bundle()

    fv_path = bdir / "video" / "field.mov"
    fv_path.parent.mkdir(parents=True, exist_ok=True)
    fv_path.write_bytes(b"mov")
    fv_entry = BundleFileEntry(
        relative_path="video/field.mov",
        category="field_video",
        source_device="field-recorder-1",
        original_filename="field.mov",
        size_bytes=3,
        sha256="1" * 64,
    )
    ll_path = bdir / "limelight" / "ll-front" / "clip.avi"
    ll_path.parent.mkdir(parents=True, exist_ok=True)
    ll_path.write_bytes(b"avi")
    ll_entry = BundleFileEntry(
        relative_path="limelight/ll-front/clip.avi",
        category="limelight_video",
        source_device="limelight:ll-front",
        original_filename="clip.avi",
        size_bytes=3,
        sha256="2" * 64,
    )
    ctrl.store.record_file(bdir, fv_entry)
    ctrl.store.record_file(bdir, ll_entry)

    # Enqueue field_video FIRST, then Limelight .avi — Limelight must run ahead.
    assert await ctrl.transcode_worker.enqueue_bundle_entry(manifest.bundle_id, fv_entry) is True
    assert ctrl.transcode_worker.pending_limelight_bundle_ids() == []
    assert ctrl.transcode_worker.pending_field_file_refs() == [(manifest.bundle_id, "video/field.mov")]
    assert await ctrl.transcode_worker.enqueue_bundle_entry(manifest.bundle_id, ll_entry) is True
    assert ctrl.transcode_worker.pending_limelight_bundle_ids() == [manifest.bundle_id]

    assert await ctrl.transcode_worker.drain_once() == 2
    assert order == ["clip.avi", "field.mov"]

    # Verify probe race window keeps field_video in pending_file_refs while probing.
    ctrl.transcode_worker._transcode_executor = None
    monkeypatch.setattr(
        "cart_hub.workers.transcode_worker.shutil.which", lambda _exe: "ffmpeg"
    )
    fv2_path = bdir / "video" / "field2.mp4"
    fv2_path.write_bytes(b"mp42")
    fv2_entry = BundleFileEntry(
        relative_path="video/field2.mp4",
        category="field_video",
        source_device="field-recorder-1",
        original_filename="field2.mp4",
        size_bytes=4,
        sha256="3" * 64,
    )
    ctrl.store.record_file(bdir, fv2_entry)
    seen_pending_during_probe: list[list[tuple[str, str]]] = []

    async def slow_probe(*_args: object, **_kwargs: object) -> VideoColorInfo:
        seen_pending_during_probe.append(ctrl.transcode_worker.pending_file_refs())
        return VideoColorInfo(codec_name="h264", pix_fmt="yuv420p", color_transfer="bt709", color_range="tv")

    monkeypatch.setattr("cart_hub.workers.transcode_worker.probe_video_color", slow_probe)
    await ctrl.transcode_worker.process_one(manifest.bundle_id, fv2_entry)
    assert seen_pending_during_probe and (manifest.bundle_id, "video/field2.mp4") in seen_pending_during_probe[0]
    assert ctrl.transcode_worker.pending_file_refs() == []
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_transcode_post_replace_lock_and_delete_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_exec(src: Path, part_dest: Path) -> bool:
        part_dest.write_bytes(b"new-mp4-bytes")
        return True

    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg, transcode_executor=fake_exec)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=9, season_year=2026
    )
    bdir, manifest = ctrl.state.ensure_active_match_bundle()

    # Same-path .mp4 -> transient PermissionError during compute_file_sha256 AFTER os.replace
    mp4_rel = "video/hevc.mp4"
    mp4_path = bdir / mp4_rel
    mp4_path.parent.mkdir(parents=True, exist_ok=True)
    mp4_path.write_bytes(b"old-hevc")
    entry = BundleFileEntry(
        relative_path=mp4_rel,
        category="field_video",
        source_device="field-recorder-1",
        original_filename="hevc.mp4",
        size_bytes=8,
        sha256="4" * 64,
    )
    ctrl.store.record_file(bdir, entry)

    from frc_match_core import compute_file_sha256 as real_sha

    calls = {"n": 0}

    def flaky_sha(path: Path) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("defender scan")
        return real_sha(path)

    monkeypatch.setattr("cart_hub.workers.transcode_worker.compute_file_sha256", flaky_sha)
    res = await ctrl.transcode_worker.process_one(manifest.bundle_id, entry)
    assert res is not None
    assert calls["n"] == 2
    assert res.sha256 == real_sha(mp4_path)
    assert res.source_device.endswith(":ffmpeg")

    # .mov -> transient PermissionError on delete_file retries and succeeds
    mov_rel = "video/raw.mov"
    mov_path = bdir / mov_rel
    mov_path.write_bytes(b"raw-mov")
    mov_entry = BundleFileEntry(
        relative_path=mov_rel,
        category="field_video",
        source_device="field-recorder-1",
        original_filename="raw.mov",
        size_bytes=7,
        sha256="5" * 64,
    )
    ctrl.store.record_file(bdir, mov_entry)
    real_del = ctrl.store.delete_file
    del_calls = {"n": 0}

    def flaky_del(bid: str, rel: str) -> bool:
        del_calls["n"] += 1
        if del_calls["n"] == 1:
            raise PermissionError("locked by reader")
        return real_del(bid, rel)

    monkeypatch.setattr(ctrl.store, "delete_file", flaky_del)
    res_mov = await ctrl.transcode_worker.process_one(manifest.bundle_id, mov_entry)
    assert res_mov is not None
    assert del_calls["n"] == 2
    assert not mov_path.exists()
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_bundles_headers_mac_cap_and_debrief_preserves_existing_field_video(
    tmp_path: Path,
) -> None:
    from frc_match_core.http_security import (
        EMPTY_BODY_SHA256,
        PAIRING_CHALLENGE_HEADER,
        PAIRING_NONCE_HEADER,
        PAIRING_RESPONSE_HEADER,
        PAIRING_SIGNATURE_HEADER,
        build_cart_response_signed_headers,
        compute_pit_request_signature,
        verify_cart_response,
    )

    cfg = CartConfig(
        data_dir=str(tmp_path / "cart"),
        enable_mdns=False,
        ffmpeg_enabled=True,
        pairing_token="test-secret-token",
    )

    async def fake_exec(src: Path, part_dest: Path) -> bool:
        part_dest.write_bytes(b"mp4")
        return True

    ctrl = CartHubController(cfg, transcode_executor=fake_exec)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=11, season_year=2026
    )
    bdir, manifest = ctrl.state.ensure_active_match_bundle()
    # Queue many pending field videos so header cap engages.
    for i in range(90):
        rel = f"video/long_camera_clip_name_{i:03d}_txman_q11_field_side.mov"
        p = bdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"m")
        ent = BundleFileEntry(
            relative_path=rel,
            category="field_video",
            source_device="field-recorder-1",
            original_filename=p.name,
            size_bytes=1,
            sha256=f"{i:064x}",
        )
        ctrl.store.record_file(bdir, ent)
        assert await ctrl.transcode_worker.enqueue_bundle_entry(manifest.bundle_id, ent) is True

    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        nonce = (await api.get("/api/pairing/nonce")).json()["nonce"]
        challenge = "a" * 32
        sig = compute_pit_request_signature(
            "test-secret-token",
            nonce,
            "GET",
            "/api/bundles",
            "role=pit",
            EMPTY_BODY_SHA256,
            challenge,
        )
        resp = await api.get(
            "/api/bundles",
            params={"role": "pit"},
            headers={
                PAIRING_NONCE_HEADER: nonce,
                PAIRING_SIGNATURE_HEADER: sig,
                PAIRING_CHALLENGE_HEADER: challenge,
            },
        )
        assert resp.status_code == 200
        # Field-video-only queue MUST NOT populate X-Cart-Transcode-Pending-Bundles.
        assert resp.headers.get("x-cart-transcode-pending-bundles", "") == ""
        pf_hdr = resp.headers.get("x-cart-transcode-pending-files", "")
        assert pf_hdr and len(pf_hdr.encode("utf-8")) <= 4096
        assert verify_cart_response(
            "test-secret-token",
            challenge,
            resp.status_code,
            resp.content,
            build_cart_response_signed_headers("", pf_hdr, resp.headers.get("x-cart-active-event", "")),
            resp.headers.get(PAIRING_RESPONSE_HEADER),
        )
        # Tampering with pending-files header fails pairing verification.
        assert not verify_cart_response(
            "test-secret-token",
            challenge,
            resp.status_code,
            resp.content,
            build_cart_response_signed_headers("", "[]", resp.headers.get("x-cart-active-event", "")),
            resp.headers.get(PAIRING_RESPONSE_HEADER),
        )

    # Debrief stale reconciliation MUST preserve already-synced field video while pending.
    d_engine = DebriefSyncEngine(
        DebriefConfig(data_dir=str(tmp_path / "d"), archive_root=str(tmp_path / "da"))
    )
    fv_rel = "video/long_camera_clip_name_000_txman_q11_field_side.mov"
    dbdir, _ = d_engine.store.ensure_bundle(
        event_code=manifest.event_code,
        season_year=manifest.season_year,
        match_type=manifest.match_type,
        match_number=manifest.match_number,
        display_name=manifest.display_name,
        event_dir=manifest.event_dir,
        match_dir=manifest.match_dir,
        bundle_id=manifest.bundle_id,
    )
    local_fv = dbdir / fv_rel
    local_fv.parent.mkdir(parents=True, exist_ok=True)
    local_fv.write_bytes(b"m")
    fv_entry = next(f for f in ctrl.store.get_bundle(manifest.bundle_id)[1].files if f.relative_path == fv_rel)  # type: ignore[index]
    d_engine.store.record_file(dbdir, fv_entry)
    remote_m = ctrl.store.get_bundle(manifest.bundle_id)[1]  # type: ignore[index]
    changed = d_engine._reconcile_bundle_stale_files(
        remote_m,
        [],
        pending_transcode_files={(manifest.bundle_id, fv_rel)},
    )
    assert changed is False
    assert local_fv.is_file()
    await ctrl.ledger.close()


def test_updater_config_allows_video_encoder_and_rejects_invalid() -> None:
    from frc_match_core.updater import validate_cart_config_overrides
    from pydantic import ValidationError

    assert validate_cart_config_overrides({"video_encoder": "qsv"})["video_encoder"] == "qsv"
    assert validate_cart_config_overrides({"video_encoder": "auto"})["video_encoder"] == "auto"
    with pytest.raises((ValueError, ValidationError)):
        validate_cart_config_overrides({"video_encoder": "nvenc"})


@pytest.mark.asyncio
async def test_transcode_runtime_hw_fallback_to_libx264(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from frc_match_core.video_transcode import _failed_encoders

    clear_encoder_caches()
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart"),
        enable_mdns=False,
        ffmpeg_enabled=True,
        video_encoder="auto",
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    monkeypatch.setattr("cart_hub.workers.transcode_worker.shutil.which", lambda _e: "ffmpeg")

    async def _fake_resolve(_ff: str, _mode: str) -> str:
        return "h264_qsv"

    async def _fake_zscale(_ff: str) -> bool:
        return True

    cmds: list[list[str]] = []

    async def _fake_exec(cmd: list[str], _src: Path, part_dest: Path) -> tuple[bool, str]:
        cmds.append(cmd)
        if "h264_qsv" in cmd:
            return False, "qsv device busy"
        part_dest.write_bytes(b"ok-mp4")
        return True, ""

    monkeypatch.setattr("cart_hub.workers.transcode_worker.resolve_video_encoder", _fake_resolve)
    monkeypatch.setattr(
        "cart_hub.workers.transcode_worker.ffmpeg_supports_zscale_tonemap", _fake_zscale
    )
    monkeypatch.setattr(ctrl.transcode_worker, "_execute_ffmpeg_cmd", _fake_exec)

    src = tmp_path / "in.mov"
    src.write_bytes(b"mov")
    part = tmp_path / "out.part"
    ok = await ctrl.transcode_worker._run_ffmpeg_subprocess(
        src,
        part,
        is_field_video=True,
        pre_probed_color=VideoColorInfo(codec_name="hevc", pix_fmt="yuv420p", color_transfer="bt709"),
    )
    assert ok is True
    assert len(cmds) == 2
    assert "h264_qsv" in cmds[0]
    assert "libx264" in cmds[1]
    assert ("ffmpeg", "h264_qsv") in _failed_encoders
    clear_encoder_caches()
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_shuttle_and_pit_defer_complete_while_field_video_pending(
    tmp_path: Path,
) -> None:
    from cart_hub.workers.shuttle_worker import ShuttleMirrorWorker
    from frc_match_core import BundleStore, TransferLedger, compute_file_sha256
    from pit_agent.sync_engine import PitSyncEngine

    shuttle_dir = tmp_path / "shuttle"
    shuttle_dir.mkdir()
    (shuttle_dir / ".frc-shuttle.json").write_text('{"role":"shuttle"}', encoding="utf-8")
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart"),
        enable_mdns=False,
        ffmpeg_enabled=True,
        pairing_token="shuttle-pit-tok",
        shuttle_mount_paths=[str(shuttle_dir)],
        scan_system_drives=False,
    )

    async def fake_exec(src: Path, part_dest: Path) -> bool:
        part_dest.write_bytes(b"converted-mp4")
        return True

    ctrl = CartHubController(cfg, transcode_executor=fake_exec)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(
        event_code="TXMAN", match_type="Q", match_number=15, season_year=2026
    )
    bdir, manifest = ctrl.state.ensure_active_match_bundle()
    log_p = bdir / "robot" / "q15.wpilog"
    log_p.parent.mkdir(parents=True, exist_ok=True)
    log_p.write_bytes(b"log-bytes")
    log_entry = BundleFileEntry(
        relative_path="robot/q15.wpilog",
        category="robot_log",
        source_device="rio",
        original_filename="q15.wpilog",
        size_bytes=9,
        sha256=compute_file_sha256(log_p),
    )
    fv_p = bdir / "video" / "q15.mov"
    fv_p.parent.mkdir(parents=True, exist_ok=True)
    fv_p.write_bytes(b"raw-mov-bytes")
    fv_entry = BundleFileEntry(
        relative_path="video/q15.mov",
        category="field_video",
        source_device="field-recorder-1",
        original_filename="q15.mov",
        size_bytes=13,
        sha256=compute_file_sha256(fv_p),
    )
    ctrl.store.record_file(bdir, log_entry)
    ctrl.store.record_file(bdir, fv_entry)
    assert await ctrl.transcode_worker.enqueue_bundle_entry(manifest.bundle_id, fv_entry) is True

    # Shuttle mirrors log immediately but does NOT mark shuttle_ssd complete while field_video is pending.
    shuttle = ShuttleMirrorWorker(ctrl.state)
    await shuttle.mirror_once()
    assert ctrl.store.get_bundle(manifest.bundle_id)[1].sync_state.shuttle_ssd != "complete"  # type: ignore[index]
    assert ctrl.state.shuttle_state_obj == "syncing"
    assert "Waiting on video conversion" in ctrl.state.shuttle_device.detail

    # Pit syncs log immediately but does NOT mark pit_pc complete or POST ack-pit-sync.
    pit_archive = tmp_path / "pit_archive"
    pit_store = BundleStore(pit_archive)
    pit_ledger = TransferLedger(tmp_path / "pit.db")
    await pit_ledger.init()
    pit_cfg = PitConfig(
        archive_root=str(pit_archive),
        data_dir=str(tmp_path / "pit_data"),
        pairing_token="shuttle-pit-tok",
    )
    pit_engine = PitSyncEngine(pit_cfg, pit_store, pit_ledger, PitLiveStatus())
    app = create_app(cfg, start_workers=False, controller=ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        await pit_engine.sync_from_cart_http("http://127.0.0.1", http_client=api)
        assert ctrl.store.get_bundle(manifest.bundle_id)[1].sync_state.pit_pc != "complete"  # type: ignore[index]
        assert pit_store.get_bundle(manifest.bundle_id)[1].sync_state.pit_pc != "complete"  # type: ignore[index]

        # Once transcode completes, both Shuttle and Pit flip to complete.
        assert await ctrl.transcode_worker.drain_once() == 1
        await shuttle.mirror_once()
        assert ctrl.store.get_bundle(manifest.bundle_id)[1].sync_state.shuttle_ssd == "complete"  # type: ignore[index]
        assert ctrl.state.shuttle_state_obj == "synced"
        await pit_engine.sync_from_cart_http("http://127.0.0.1", http_client=api)
        assert ctrl.store.get_bundle(manifest.bundle_id)[1].sync_state.pit_pc == "complete"  # type: ignore[index]
        assert pit_store.get_bundle(manifest.bundle_id)[1].sync_state.pit_pc == "complete"  # type: ignore[index]
    await pit_ledger.close()
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_media_worker_finals_dict_hint_and_same_path_duplicate_ack(tmp_path: Path) -> None:
    import io

    from frc_match_core import compute_file_sha256

    cfg = CartConfig(data_dir=str(tmp_path / "cart"), enable_mdns=False, ffmpeg_enabled=False)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")

    res = await ctrl.media_worker.ingest_pushed_clip(
        "finals1.mp4",
        io.BytesIO(b"finals-video-data"),
        metadata={"match_type": "F", "match_number": 1, "event_code": "TXMAN", "season_year": 2026},
    )
    assert res["display_name"] == "E14"
    bid = res["bundle_id"]
    rel = res["relative_path"]
    orig_sha = res["sha256"]

    # Simulate same-path .mp4 replacement changing SHA-256 on disk and in manifest.
    bdir, manifest = ctrl.store.get_bundle(bid)  # type: ignore[misc]
    target = bdir / rel
    target.write_bytes(b"transcoded-h264-sdr")
    new_sha = compute_file_sha256(target)
    old_entry = next(f for f in manifest.files if f.relative_path == rel)
    ctrl.store.record_file(
        bdir,
        old_entry.model_copy(
            update={
                "sha256": new_sha,
                "size_bytes": len(b"transcoded-h264-sdr"),
                "source_device": f"{old_entry.source_device}:ffmpeg",
            }
        ),
    )
    dup_row = await ctrl.ledger.get_ingested_by_sha256(orig_sha)
    assert dup_row is not None
    ack = ctrl.media_worker._build_duplicate_ack(dup_row)
    assert ack is not None
    assert ack["sha256"] == orig_sha
    assert ack["transcoded"] is True
    await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_debrief_defers_both_limelight_avi_and_field_video_simultaneously(
    tmp_path: Path,
) -> None:
    from frc_match_core import BundleStore

    store = BundleStore(tmp_path / "cart_archive")
    bdir, manifest = store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=21,
        display_name="Q21",
    )
    entries = [
        BundleFileEntry(
            relative_path="robot/q21.wpilog",
            category="robot_log",
            source_device="rio",
            original_filename="q21.wpilog",
            size_bytes=4,
            sha256="a" * 64,
        ),
        BundleFileEntry(
            relative_path="limelight/ll-front/q21.avi",
            category="limelight_video",
            source_device="limelight:ll-front",
            original_filename="q21.avi",
            size_bytes=10,
            sha256="b" * 64,
        ),
        BundleFileEntry(
            relative_path="video/q21.mov",
            category="field_video",
            source_device="field-recorder-1",
            original_filename="q21.mov",
            size_bytes=12,
            sha256="c" * 64,
        ),
    ]
    for e in entries:
        manifest = store.record_file(bdir, e)

    d_engine = DebriefSyncEngine(
        DebriefConfig(data_dir=str(tmp_path / "d"), archive_root=str(tmp_path / "da"))
    )
    selected_same = d_engine._select_bundle_entries(
        manifest,
        pending_transcode={manifest.bundle_id},
        pending_transcode_files={(manifest.bundle_id, "video/q21.mov")},
    )
    assert [e.relative_path for e in selected_same] == ["robot/q21.wpilog"]

    # Even when the pending field_video belongs to a DIFFERENT bundle, the Limelight .avi stays deferred.
    selected_other = d_engine._select_bundle_entries(
        manifest,
        pending_transcode={manifest.bundle_id},
        pending_transcode_files={("2026_TXMAN_Q99", "video/other.mov")},
    )
    assert [e.relative_path for e in selected_other] == ["robot/q21.wpilog", "video/q21.mov"]



