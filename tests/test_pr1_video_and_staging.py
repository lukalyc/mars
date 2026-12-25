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
    assert ctrl.state.has_unresolved_staged_files() is False

    # LimelightWorker and /api/ds/upload should route to Active Match Q42, not _STAGING_INBOX.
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

    # Once an operator-triage file arrives, has_unresolved_staged_files() becomes True.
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
