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
    assert "zscale=t=bt709:m=bt709:r=tv" in vf_hlg or "zscale=w=trunc(iw/2)*2:h=trunc(ih/2)*2:t=bt709:m=bt709:r=tv" in vf_hlg
    assert "format=yuv420p" in vf_hlg
    assert "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv" in vf_hlg
    # Ensure scale never runs inside gbrpf32le before tonemap (would clamp HDR highlights > 1.0)
    assert vf_hlg.index("tonemap=") < vf_hlg.index("trunc(iw/2)*2")

    hlg_full = VideoColorInfo(
        color_transfer="arib-std-b67",
        color_primaries="bt2020",
        color_space="bt2020nc",
        color_range="pc",
    )
    assert ":rin=full:" in build_sdr_bt709_video_filter(hlg_full, supports_zscale=True)

    pq_unknown_meta = VideoColorInfo(
        color_transfer="smpte2084",
        color_primaries="reserved",
        color_space="unknown",
    )
    vf_pq = build_sdr_bt709_video_filter(pq_unknown_meta, supports_zscale=True)
    assert "zscale=tin=smpte2084:pin=bt2020:min=bt2020nc:t=linear:npl=100" in vf_pq

    # Without zscale/tonemap, HDR must NOT falsely stamp BT.709 onto untonemapped data.
    vf_fallback = build_sdr_bt709_video_filter(hlg, supports_zscale=False)
    assert "setparams=color_primaries=bt709" not in vf_fallback
    assert "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p" == vf_fallback

    mjpeg = VideoColorInfo(color_range="pc", pix_fmt="yuvj420p")
    assert "in_range=full" in build_sdr_bt709_video_filter(mjpeg, supports_zscale=True)
    assert "out_color_matrix=bt709:out_range=tv" in build_sdr_bt709_video_filter(
        VideoColorInfo(color_transfer="bt709", pix_fmt="yuv420p"),
        supports_zscale=True,
    )


def test_build_mp4_transcode_args_vui_behavior() -> None:
    sdr_args = build_mp4_transcode_args(
        "ffmpeg",
        Path("in.mov"),
        Path("out.part"),
        VideoColorInfo(color_transfer="bt709"),
        supports_zscale=False,
    )
    for token in BT709_VUI_ARGS:
        assert token in sdr_args

    hdr_fallback_args = build_mp4_transcode_args(
        "ffmpeg",
        Path("in_hlg.mov"),
        Path("out.part"),
        VideoColorInfo(
            color_transfer="arib-std-b67",
            color_primaries="bt2020",
            color_space="bt2020nc",
        ),
        supports_zscale=False,
    )
    # Preserves source HDR tags instead of falsely stamping BT.709
    assert "arib-std-b67" in hdr_fallback_args
    assert "bt2020nc" in hdr_fallback_args
    assert "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:fullrange=off" in hdr_fallback_args


def test_field_recorder_and_pit_postprocess_wire_color_handling() -> None:
    recorder_src = (REPO_ROOT / "field-recorder/recorder.mjs").read_text(encoding="utf-8")
    assert "color_transfer,color_primaries,color_space,color_range,pix_fmt" in recorder_src
    assert "tonemap=tonemap=hable:desat=0" in recorder_src
    assert "buildOutputVuiArgs" in recorder_src
    assert "'-colorspace', 'bt709'" in recorder_src
    assert "'-color_primaries', 'bt709'" in recorder_src
    assert "'-color_trc', 'bt709'" in recorder_src
    assert "'-color_range', 'tv'" in recorder_src
    assert "rin=full" in recorder_src

    pit_src = (REPO_ROOT / "pit-agent/pit_agent/postprocess.py").read_text(encoding="utf-8")
    assert "build_mp4_transcode_args" in pit_src
    assert "probe_video_color" in pit_src
    assert "ffmpeg_supports_zscale_tonemap" in pit_src


def _ffprobe_stream(path: Path) -> dict:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=color_transfer,color_primaries,color_space,color_range,pix_fmt,width,height",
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
async def test_real_ffmpeg_hlg_and_pq_tonemap_to_consistent_bt709(tmp_path: Path) -> None:
    """True SDR->HLG and SDR->PQ clips both tone-map consistently via zscale+hable and stamp BT.709 TV-range VUI."""
    sdr_ref = tmp_path / "sdr_ref.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x808080:s=320x180:r=10:d=0.3",
            "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sdr_ref),
        ],
        check=True,
    )

    ffmpeg_bin = shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
    assert await ffmpeg_supports_zscale_tonemap(ffmpeg_bin) is True

    cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg)
    raw_lumas: dict[str, float] = {}
    tm_lumas: dict[str, float] = {}

    for transfer in ("arib-std-b67", "smpte2084"):
        src_hdr = tmp_path / f"src_{transfer}.mov"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-i", str(sdr_ref),
                "-vf", f"zscale=tin=bt709:pin=bt709:min=bt709:t=linear:npl=100,zscale=t={transfer}:p=bt2020:m=bt2020nc:npl=100:r=tv,format=yuv420p10le",
                "-c:v", "libx264",
                "-x264-params", f"colorprim=bt2020:transfer={transfer}:colormatrix=bt2020nc",
                "-color_primaries", "bt2020", "-color_trc", transfer,
                "-colorspace", "bt2020nc", "-color_range", "tv",
                "-pix_fmt", "yuv420p10le", str(src_hdr),
            ],
            check=True,
        )
        info = await probe_video_color(src_hdr, ffmpeg_bin=ffmpeg_bin)
        assert info.is_hdr is True
        assert info.color_transfer == transfer

        dest_mp4 = tmp_path / f"out_{transfer}.mp4"
        ok = await ctrl.transcode_worker._run_ffmpeg_subprocess(src_hdr, dest_mp4)
        assert ok is True, ctrl.state.ffmpeg_last_error
        out_stream = _ffprobe_stream(dest_mp4)
        assert out_stream["pix_fmt"] == "yuv420p"
        assert out_stream["color_primaries"] == "bt709"
        assert out_stream["color_transfer"] == "bt709"
        assert out_stream["color_space"] == "bt709"
        assert out_stream["color_range"] == "tv"

        raw_lumas[transfer] = _mean_y_luma(src_hdr)
        tm_lumas[transfer] = _mean_y_luma(dest_mp4)

    # Raw HLG and PQ encodings differ in code value, but after proper tone-mapping both converge.
    assert abs(raw_lumas["arib-std-b67"] - raw_lumas["smpte2084"]) > 3.0
    assert abs(tm_lumas["arib-std-b67"] - tm_lumas["smpte2084"]) < 2.0


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_real_ffmpeg_field_recorder_hdr_title_card_and_audio_mux(tmp_path: Path) -> None:
    """Exact field-recorder concat (title card + HLG video) and -c copy audio mux preserve BT.709 VUI."""
    card_png = tmp_path / "title.png"
    src_hdr = tmp_path / "game_hlg.mov"
    inter_mp4 = tmp_path / "titled-video.mp4"
    audio_m4a = tmp_path / "titled-audio.m4a"
    final_mp4 = tmp_path / "export.mp4"

    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=0x111111:s=320x180:d=0.1", "-frames:v", "1", str(card_png)],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0xB8B8B8:s=320x180:r=10:d=0.3",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=0.3",
            "-vf", "format=yuv420p10le",
            "-c:v", "libx264",
            "-x264-params", "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
            "-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
            "-colorspace", "bt2020nc", "-color_range", "tv", "-pix_fmt", "yuv420p10le",
            "-c:a", "aac", str(src_hdr),
        ],
        check=True,
    )
    card_f = "scale=320:180:force_original_aspect_ratio=decrease:out_color_matrix=bt709:out_range=tv,pad=320:180:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=10,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    game_f = (
        "zscale=tin=arib-std-b67:pin=bt2020:min=bt2020nc:t=linear:npl=100,format=gbrpf32le,"
        "zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
        "scale=320:180:force_original_aspect_ratio=decrease:out_color_matrix=bt709:out_range=tv,"
        "pad=320:180:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=10,format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(src_hdr), "-framerate", "10", "-i", str(card_png),
            "-filter_complex", f"[1:v]tpad=stop_mode=clone:stop=9,{card_f},setpts=PTS-STARTPTS[card];[0:v]{game_f},setpts=PTS-STARTPTS[game];[card][game]concat=n=2:v=1:a=0[video]",
            "-map", "[video]", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "21",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709",
            "-color_trc", "bt709", "-color_range", "tv",
            "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
            str(inter_mp4),
        ],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src_hdr), "-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", str(audio_m4a)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(inter_mp4), "-i", str(audio_m4a), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart", str(final_mp4)],
        check=True,
    )
    st = _ffprobe_stream(final_mp4)
    assert st["pix_fmt"] == "yuv420p"
    assert st["color_primaries"] == "bt709"
    assert st["color_transfer"] == "bt709"
    assert st["color_space"] == "bt709"
    assert st["color_range"] == "tv"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
@pytest.mark.asyncio
async def test_real_ffmpeg_odd_resolution_sdr_and_hdr(tmp_path: Path) -> None:
    """Odd-resolution SDR and HDR inputs scale cleanly to even dimensions without crashing."""
    src_sdr = tmp_path / "odd_sdr.avi"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", "testsrc2=duration=0.3:size=321x181:rate=10",
            "-c:v", "mpeg4", str(src_sdr),
        ],
        check=True,
    )
    src_hdr_even = tmp_path / "even_hdr.mov"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", "color=c=0xFFFFFF:s=320x180:r=10:d=0.3",
            "-vf", "format=yuv444p10le",
            "-c:v", "libx264",
            "-x264-params", "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084",
            "-colorspace", "bt2020nc", "-color_range", "tv",
            "-pix_fmt", "yuv444p10le",
            str(src_hdr_even),
        ],
        check=True,
    )
    src_hdr = tmp_path / "odd_hdr.mov"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", "color=c=0xFFFFFF:s=321x181:r=10:d=0.3",
            "-vf", "format=yuv444p10le",
            "-c:v", "libx264",
            "-x264-params", "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084",
            "-colorspace", "bt2020nc", "-color_range", "tv",
            "-pix_fmt", "yuv444p10le",
            str(src_hdr),
        ],
        check=True,
    )

    cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, ffmpeg_enabled=True)
    ctrl = CartHubController(cfg)

    even_dest = tmp_path / "even_hdr.mp4"
    assert await ctrl.transcode_worker._run_ffmpeg_subprocess(src_hdr_even, even_dest) is True
    for src, name in ((src_sdr, "odd_sdr.mp4"), (src_hdr, "odd_hdr.mp4")):
        dest = tmp_path / name
        ok = await ctrl.transcode_worker._run_ffmpeg_subprocess(src, dest)
        assert ok is True, ctrl.state.ffmpeg_last_error
        st = _ffprobe_stream(dest)
        assert st["width"] % 2 == 0 and st["height"] % 2 == 0
        assert st["color_primaries"] == "bt709"
        assert st["color_transfer"] == "bt709"
        assert st["color_space"] == "bt709"
        assert st["color_range"] == "tv"
    # Odd HDR highlights must match even HDR highlights (no swscale clamping in gbrpf32le)
    assert abs(_mean_y_luma(tmp_path / "odd_hdr.mp4") - _mean_y_luma(even_dest)) < 2.0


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
