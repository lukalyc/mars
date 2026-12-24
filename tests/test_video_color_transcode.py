"""Unit and real-FFmpeg integration tests for HDR->SDR tone-mapping and BT.709 VUI tagging."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from cart_hub.app import CartHubController
from cart_hub.config import CartConfig
from frc_match_core.video_transcode import (
    BT709_VUI_ARGS,
    VideoColorInfo,
    build_mp4_transcode_args,
    build_sdr_bt709_video_filter,
    ffmpeg_supports_zscale_tonemap,
    probe_video_color,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def test_video_color_info_classification() -> None:
    assert VideoColorInfo(color_transfer="arib-std-b67").is_hdr is True
    assert VideoColorInfo(color_transfer="smpte2084").is_hdr is True
    assert VideoColorInfo(color_transfer="bt709").is_hdr is False
    assert VideoColorInfo().is_hdr is False

    assert VideoColorInfo(color_range="pc").is_full_range is True
    assert VideoColorInfo(pix_fmt="yuvj420p").is_full_range is True
    assert VideoColorInfo(color_range="tv", pix_fmt="yuv420p").is_full_range is False


def test_build_sdr_bt709_video_filter_variants() -> None:
    hlg = VideoColorInfo(
        color_transfer="arib-std-b67",
        color_primaries="bt2020",
        color_space="bt2020nc",
        pix_fmt="yuv420p10le",
    )
    vf_hlg = build_sdr_bt709_video_filter(hlg, supports_zscale=True)
    assert "zscale=tin=arib-std-b67:pin=bt2020:min=bt2020nc:t=linear:npl=100" in vf_hlg
    assert "tonemap=tonemap=hable:desat=0" in vf_hlg
    assert "zscale=t=bt709:m=bt709:r=tv" in vf_hlg
    assert "format=yuv420p" in vf_hlg
    assert "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv" in vf_hlg

    pq_unknown_meta = VideoColorInfo(
        color_transfer="smpte2084",
        color_primaries="reserved",
        color_space="unknown",
    )
    vf_pq = build_sdr_bt709_video_filter(pq_unknown_meta, supports_zscale=True)
    assert "zscale=tin=smpte2084:pin=bt2020:min=bt2020nc:t=linear:npl=100" in vf_pq

    vf_fallback = build_sdr_bt709_video_filter(hlg, supports_zscale=False)
    assert "colorspace=all=bt709" in vf_fallback
    assert "range=tv" in vf_fallback

    mjpeg = VideoColorInfo(color_range="pc", pix_fmt="yuvj420p")
    assert "in_range=full" in build_sdr_bt709_video_filter(mjpeg, supports_zscale=True)
    assert "out_color_matrix=bt709:out_range=tv" in build_sdr_bt709_video_filter(
        VideoColorInfo(color_transfer="bt709", pix_fmt="yuv420p"),
        supports_zscale=True,
    )


def test_build_mp4_transcode_args_stamps_bt709_vui() -> None:
    args = build_mp4_transcode_args(
        "ffmpeg",
        Path("in.mov"),
        Path("out.part"),
        VideoColorInfo(color_transfer="bt709"),
        supports_zscale=False,
    )
    for token in BT709_VUI_ARGS:
        assert token in args
    assert "-pix_fmt" in args
    assert "yuv420p" in args


def test_field_recorder_stamps_bt709_and_hdr_tonemap() -> None:
    source = (REPO_ROOT / "field-recorder/recorder.mjs").read_text(encoding="utf-8")
    assert "color_transfer,color_primaries,color_space,color_range,pix_fmt" in source
    assert "tonemap=tonemap=hable:desat=0" in source
    assert "'-colorspace', 'bt709'" in source
    assert "'-color_primaries', 'bt709'" in source
    assert "'-color_trc', 'bt709'" in source
    assert "'-color_range', 'tv'" in source


def _ffprobe_stream(path: Path) -> dict:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=color_transfer,color_primaries,color_space,color_range,pix_fmt",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(res.stdout)["streams"][0]


def _mean_y_luma(path: Path) -> float:
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vf",
            "scale=64:36,format=gray",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-",
        ],
        check=True,
        capture_output=True,
    )
    data = res.stdout
    assert data
    return sum(data) / len(data)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
@pytest.mark.asyncio
async def test_real_ffmpeg_hlg_hdr_tonemaps_and_tags_bt709(tmp_path: Path) -> None:
    """Synthetic 10-bit HLG clip transcodes cleanly to BT.709 TV-range MP4 via CartTranscodeWorker."""
    src_hlg = tmp_path / "iphone_hlg.mov"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x808080:s=320x180:r=10:d=0.5",
            "-vf",
            "format=yuv420p10le",
            "-c:v",
            "libx264",
            "-x264-params",
            "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "arib-std-b67",
            "-colorspace",
            "bt2020nc",
            "-color_range",
            "tv",
            "-pix_fmt",
            "yuv420p10le",
            str(src_hlg),
        ],
        check=True,
    )

    ffmpeg_bin = shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
    info = await probe_video_color(src_hlg, ffmpeg_bin=ffmpeg_bin)
    assert info.is_hdr is True
    assert info.color_transfer == "arib-std-b67"
    assert await ffmpeg_supports_zscale_tonemap(ffmpeg_bin) is True

    cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg)
    dest_mp4 = tmp_path / "out_tonemapped.mp4"
    ok = await ctrl.transcode_worker._run_ffmpeg_subprocess(src_hlg, dest_mp4)
    assert ok is True, ctrl.state.ffmpeg_last_error
    assert dest_mp4.is_file()

    out_stream = _ffprobe_stream(dest_mp4)
    assert out_stream["pix_fmt"] == "yuv420p"
    assert out_stream["color_primaries"] == "bt709"
    assert out_stream["color_transfer"] == "bt709"
    assert out_stream["color_space"] == "bt709"
    assert out_stream["color_range"] == "tv"

    # Naive conversion leaves HLG mid-gray significantly brighter than properly tone-mapped SDR.
    naive_mp4 = tmp_path / "out_naive.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src_hlg),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(naive_mp4),
        ],
        check=True,
    )
    tonemapped_luma = _mean_y_luma(dest_mp4)
    naive_luma = _mean_y_luma(naive_mp4)
    assert tonemapped_luma != pytest.approx(naive_luma, abs=3.0)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
@pytest.mark.asyncio
async def test_real_ffmpeg_mjpeg_avi_outputs_bt709_tv_range(tmp_path: Path) -> None:
    """Limelight-style full-range MJPEG .avi transcodes with explicit BT.709 TV-range VUI metadata."""
    src_avi = tmp_path / "limelight_rewind.avi"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=0.4:size=320x180:rate=10",
            "-c:v",
            "mjpeg",
            "-pix_fmt",
            "yuvj420p",
            str(src_avi),
        ],
        check=True,
    )

    cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg)
    dest_mp4 = tmp_path / "limelight_rewind.mp4"
    ok = await ctrl.transcode_worker._run_ffmpeg_subprocess(src_avi, dest_mp4)
    assert ok is True, ctrl.state.ffmpeg_last_error

    out_stream = _ffprobe_stream(dest_mp4)
    assert out_stream["pix_fmt"] == "yuv420p"
    assert out_stream["color_primaries"] == "bt709"
    assert out_stream["color_transfer"] == "bt709"
    assert out_stream["color_space"] == "bt709"
    assert out_stream["color_range"] == "tv"
