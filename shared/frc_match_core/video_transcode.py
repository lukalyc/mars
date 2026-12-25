"""Shared video probing, HDR->SDR tone-mapping, HW encoder self-test, and BT.709 VUI helpers."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

VideoEncoderMode = Literal["auto", "software", "qsv", "mf"]
ResolvedVideoEncoder = Literal["libx264", "h264_qsv", "h264_mf"]

HDR_TRANSFERS = frozenset({"arib-std-b67", "smpte2084"})
BT709_VUI_ARGS = (
    "-colorspace",
    "bt709",
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
    "-color_range",
    "tv",
    "-x264-params",
    "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
)
_BT709_BASE_VUI_ARGS = (
    "-colorspace",
    "bt709",
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
    "-color_range",
    "tv",
)
_BT709_H264_BSF = (
    "h264_metadata=colour_primaries=1:transfer_characteristics=1:"
    "matrix_coefficients=1:video_full_range_flag=0"
)
_BT709_SETPARAMS = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
_EVEN_SCALE_BASE = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
_ZSCALE_FILTER_RE = re.compile(r"^\s*[TSC.]{2,3}\s+zscale\s+", re.MULTILINE)
_TONEMAP_FILTER_RE = re.compile(r"^\s*[TSC.]{2,3}\s+tonemap\s+", re.MULTILINE)

_KNOWN_ZSCALE_PRIMARIES = frozenset(
    {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "bt2020", "smpte431", "smpte432"}
)
_KNOWN_ZSCALE_MATRICES = frozenset(
    {"bt709", "fcc", "bt470bg", "smpte170m", "smpte240m", "bt2020nc", "bt2020c"}
)
_H273_PRIMARIES = {
    "bt709": 1,
    "bt470m": 4,
    "bt470bg": 5,
    "smpte170m": 6,
    "smpte240m": 7,
    "bt2020": 9,
    "smpte431": 11,
    "smpte432": 12,
}
_H273_TRANSFERS = {"bt709": 1, "smpte2084": 16, "arib-std-b67": 18}
_H273_MATRICES = {
    "bt709": 1,
    "fcc": 4,
    "bt470bg": 5,
    "smpte170m": 6,
    "smpte240m": 7,
    "bt2020nc": 9,
    "bt2020c": 10,
}

_zscale_support_cache: dict[str, bool] = {}
_hw_encoder_probe_cache: dict[tuple[str, str], bool] = {}
_failed_encoders: set[tuple[str, str]] = set()


@dataclass(frozen=True, slots=True)
class VideoColorInfo:
    """Color, codec, and audio metadata extracted from the primary streams via ffprobe."""

    color_transfer: str | None = None
    color_primaries: str | None = None
    color_space: str | None = None
    color_range: str | None = None
    pix_fmt: str | None = None
    codec_name: str | None = None
    has_audio: bool = False
    audio_codec: str | None = None
    probe_failed: bool = False
    probe_timed_out: bool = False

    @property
    def is_hdr(self) -> bool:
        return (self.color_transfer or "").strip().lower() in HDR_TRANSFERS

    @property
    def is_full_range(self) -> bool:
        cr = (self.color_range or "").strip().lower()
        pf = (self.pix_fmt or "").strip().lower()
        return cr == "pc" or pf.startswith("yuvj")


def _clean_tag(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if not cleaned or cleaned == "unknown":
        return None
    return cleaned


def resolve_ffprobe_executable(ffmpeg_bin: str) -> str | None:
    """Locate ffprobe alongside ffmpeg_bin, falling back to PATH."""
    try:
        ff_path = Path(ffmpeg_bin)
        if ff_path.parent and str(ff_path.parent) not in ("", "."):
            for name in ("ffprobe.exe", "ffprobe"):
                sibling = ff_path.parent / name
                if sibling.is_file():
                    return str(sibling)
    except OSError:
        pass
    return shutil.which("ffprobe")


def normalize_video_encoder_mode(raw: str | None) -> VideoEncoderMode:
    val = (raw or "auto").strip().lower()
    if val in ("auto", "software", "qsv", "mf"):
        return val  # type: ignore[return-value]
    if val == "libx264":
        return "software"
    return "auto"


def mark_encoder_failed(ffmpeg_bin: str, encoder: str) -> None:
    """Demote a failing hardware encoder for the remainder of the process session."""
    if encoder != "libx264":
        _failed_encoders.add((ffmpeg_bin, encoder))


def clear_encoder_caches() -> None:
    """Clear encoder probe caches (used in tests)."""
    _hw_encoder_probe_cache.clear()
    _failed_encoders.clear()
    _zscale_support_cache.clear()


def needs_field_video_transcode(src: Path, info: VideoColorInfo) -> bool:
    """Return True if a field video should be normalized into browser-ready SDR H.264 MP4.

    Skips clips when ffprobe positively confirms an `.mp4` container with 8-bit
    `yuv420p` H.264 video, SDR transfer, and TV color range — and also skips `.mp4`
    files that cannot be probed (missing ffprobe or synthetic stub fixtures) so valid
    MP4 uploads are never stalled in the transcode queue.
    """
    if src.suffix.lower() != ".mp4":
        return True
    if info.probe_timed_out:
        return True
    codec = (info.codec_name or "").strip().lower()
    pix_fmt = (info.pix_fmt or "").strip().lower()
    if not codec and not pix_fmt and not info.color_transfer:
        return False
    if codec != "h264":
        return True
    if pix_fmt != "yuv420p":
        return True
    if info.is_hdr or info.is_full_range:
        return True
    return False


async def probe_video_color(
    src: Path,
    *,
    ffmpeg_bin: str = "ffmpeg",
    timeout_seconds: float = 10.0,
) -> VideoColorInfo:
    """Probe color, video codec, and audio metadata of ``src`` using ffprobe."""
    ffprobe_bin = resolve_ffprobe_executable(ffmpeg_bin)
    if not ffprobe_bin:
        return VideoColorInfo()

    try:
        proc = await asyncio.create_subprocess_exec(
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,color_transfer,color_primaries,color_space,color_range,pix_fmt",
            "-of",
            "json",
            str(src),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            return VideoColorInfo(probe_failed=True, probe_timed_out=True)
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise
        if proc.returncode != 0 or not out_b:
            return VideoColorInfo(probe_failed=True)
        payload = json.loads(out_b.decode(errors="replace"))
        streams = payload.get("streams") or []
        if not isinstance(streams, list):
            return VideoColorInfo(probe_failed=True)
        video_st = next(
            (s for s in streams if isinstance(s, dict) and s.get("codec_type", "video") == "video"),
            None,
        )
        if video_st is None:
            return VideoColorInfo()
        audio_st = next(
            (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"),
            None,
        )
        return VideoColorInfo(
            color_transfer=_clean_tag(video_st.get("color_transfer")),
            color_primaries=_clean_tag(video_st.get("color_primaries")),
            color_space=_clean_tag(video_st.get("color_space")),
            color_range=_clean_tag(video_st.get("color_range")),
            pix_fmt=_clean_tag(video_st.get("pix_fmt")),
            codec_name=_clean_tag(video_st.get("codec_name")),
            has_audio=audio_st is not None,
            audio_codec=_clean_tag(audio_st.get("codec_name")) if audio_st is not None else None,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("ffprobe color metadata probe failed for %s: %s", src.name, exc)
        return VideoColorInfo(probe_failed=True)


async def ffmpeg_supports_zscale_tonemap(
    ffmpeg_bin: str,
    *,
    timeout_seconds: float = 10.0,
) -> bool:
    """Return True if ``ffmpeg_bin`` was compiled with both zscale and tonemap filters."""
    cached = _zscale_support_cache.get(ffmpeg_bin)
    if cached is not None:
        return cached
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            "-hide_banner",
            "-filters",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            return False
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise
        text = out_b.decode(errors="replace")
        supported = bool(
            proc.returncode == 0
            and _ZSCALE_FILTER_RE.search(text)
            and _TONEMAP_FILTER_RE.search(text)
        )
        if proc.returncode == 0:
            _zscale_support_cache[ffmpeg_bin] = supported
        return supported
    except asyncio.CancelledError:
        raise
    except Exception:
        return False


def _encoder_args(encoder: str, *, preset: str, crf: int) -> list[str]:
    if encoder == "h264_qsv":
        qsv_preset = preset if preset in ("veryfast", "faster", "fast", "medium", "slow") else "veryfast"
        return ["-c:v", "h264_qsv", "-preset", qsv_preset, "-global_quality", str(crf)]
    if encoder == "h264_mf":
        quality = max(1, min(100, int(round(100 - (crf * 1.1)))))
        return ["-c:v", "h264_mf", "-rate_control", "quality", "-quality", str(quality)]
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]


async def probe_hw_encoder(
    ffmpeg_bin: str,
    encoder: Literal["h264_qsv", "h264_mf"],
    *,
    timeout_seconds: float = 10.0,
) -> bool:
    """Run a tiny synthetic encode and verify H.264 8-bit yuv420p + BT.709 VUI with ffprobe."""
    key = (ffmpeg_bin, encoder)
    if key in _failed_encoders:
        return False
    cached = _hw_encoder_probe_cache.get(key)
    if cached is not None:
        return cached
    ffprobe_bin = resolve_ffprobe_executable(ffmpeg_bin)
    if not ffprobe_bin:
        _hw_encoder_probe_cache[key] = False
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="mars-enc-probe-") as tmpdir:
            sample = Path(tmpdir) / "probe.mp4"
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=128x128:r=30:d=0.1",
                "-vf",
                f"format=yuv420p,{_BT709_SETPARAMS}",
                *_encoder_args(encoder, preset="veryfast", crf=23),
                "-pix_fmt",
                "yuv420p",
                *_BT709_BASE_VUI_ARGS,
                "-bsf:v",
                _BT709_H264_BSF,
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
                str(sample),
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
                _hw_encoder_probe_cache[key] = False
                return False
            except asyncio.CancelledError:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
                raise
            if proc.returncode != 0 or not sample.is_file():
                _hw_encoder_probe_cache[key] = False
                return False
            info = await probe_video_color(sample, ffmpeg_bin=ffmpeg_bin, timeout_seconds=timeout_seconds)
            ok = (
                info.codec_name == "h264"
                and info.pix_fmt == "yuv420p"
                and info.color_primaries == "bt709"
                and info.color_transfer == "bt709"
                and info.color_space == "bt709"
                and info.color_range == "tv"
            )
            _hw_encoder_probe_cache[key] = ok
            if not ok:
                logger.info(
                    "Hardware encoder %s failed VUI/format self-test (codec=%s pix=%s pri=%s trc=%s cs=%s rng=%s); falling back",
                    encoder,
                    info.codec_name,
                    info.pix_fmt,
                    info.color_primaries,
                    info.color_transfer,
                    info.color_space,
                    info.color_range,
                )
            return ok
    except asyncio.CancelledError:
        raise
    except Exception:
        _hw_encoder_probe_cache[key] = False
        return False


async def resolve_video_encoder(
    ffmpeg_bin: str,
    mode: str | None = "auto",
) -> ResolvedVideoEncoder:
    """Resolve the best usable H.264 encoder for the requested mode with libx264 fallback."""
    norm = normalize_video_encoder_mode(mode)
    if norm == "software":
        return "libx264"
    candidates: tuple[Literal["h264_qsv", "h264_mf"], ...]
    if norm == "qsv":
        candidates = ("h264_qsv",)
    elif norm == "mf":
        candidates = ("h264_mf",)
    else:
        candidates = ("h264_qsv", "h264_mf")
    for cand in candidates:
        if await probe_hw_encoder(ffmpeg_bin, cand):
            return cand
    return "libx264"


def build_sdr_bt709_video_filter(
    color: VideoColorInfo,
    *,
    supports_zscale: bool,
) -> str:
    """Build an FFmpeg ``-vf`` graph producing even-sized BT.709 TV-range ``yuv420p`` output.

    When the source is HDR (`arib-std-b67` / `smpte2084`) and this FFmpeg build lacks
    `zscale`/`tonemap`, we log a warning and preserve the source color curve without
    falsely stamping BT.709 onto untonemapped HDR data.
    """
    if color.is_hdr:
        tin = (color.color_transfer or "").strip().lower()
        pin = (color.color_primaries or "").strip().lower()
        if pin not in _KNOWN_ZSCALE_PRIMARIES:
            pin = "bt2020"
        min_mat = (color.color_space or "").strip().lower()
        if min_mat not in _KNOWN_ZSCALE_MATRICES:
            min_mat = "bt2020nc"
        if supports_zscale:
            rin_opt = ":rin=full" if color.is_full_range else ""
            # Round to even dimensions AFTER tonemapping (on the final zscale) so swscale never
            # runs on linear HDR float RGB (gbrpf32le), where it would clamp highlights > 1.0.
            return (
                f"zscale=tin={tin}:pin={pin}:min={min_mat}{rin_opt}:t=linear:npl=100,"
                "format=gbrpf32le,"
                "zscale=p=bt709,"
                "tonemap=tonemap=hable:desat=0,"
                "zscale=w=trunc(iw/2)*2:h=trunc(ih/2)*2:t=bt709:m=bt709:r=tv,"
                f"format=yuv420p,{_BT709_SETPARAMS}"
            )
        logger.warning(
            "FFmpeg build lacks zscale/tonemap filters; cannot tone-map HDR transfer=%s — preserving source color tags instead of stamping BT.709",
            tin,
        )
        return f"{_EVEN_SCALE_BASE},format=yuv420p"

    in_range = ":in_range=full" if color.is_full_range else ""
    return f"{_EVEN_SCALE_BASE}{in_range}:out_color_matrix=bt709:out_range=tv,format=yuv420p,{_BT709_SETPARAMS}"


def _build_output_vui_args(
    color: VideoColorInfo,
    *,
    supports_zscale: bool,
    encoder: str = "libx264",
) -> tuple[str, ...]:
    """Emit BT.709 TV-range VUI args unless HDR could not be tone-mapped."""
    if color.is_hdr and not supports_zscale:
        tin = (color.color_transfer or "").strip().lower()
        pin = (color.color_primaries or "").strip().lower()
        if pin not in _KNOWN_ZSCALE_PRIMARIES:
            pin = "bt2020"
        min_mat = (color.color_space or "").strip().lower()
        if min_mat not in _KNOWN_ZSCALE_MATRICES:
            min_mat = "bt2020nc"
        rng = "pc" if color.is_full_range else "tv"
        fullrange = "on" if color.is_full_range else "off"
        base = (
            "-colorspace",
            min_mat,
            "-color_primaries",
            pin,
            "-color_trc",
            tin,
            "-color_range",
            rng,
        )
        if encoder == "libx264":
            return (
                *base,
                "-x264-params",
                f"colorprim={pin}:transfer={tin}:colormatrix={min_mat}:fullrange={fullrange}",
            )
        p_code = _H273_PRIMARIES.get(pin)
        t_code = _H273_TRANSFERS.get(tin)
        m_code = _H273_MATRICES.get(min_mat)
        if p_code is not None and t_code is not None and m_code is not None:
            fr_flag = 1 if color.is_full_range else 0
            return (
                *base,
                "-bsf:v",
                f"h264_metadata=colour_primaries={p_code}:transfer_characteristics={t_code}:matrix_coefficients={m_code}:video_full_range_flag={fr_flag}",
            )
        return base
    if encoder == "libx264":
        return BT709_VUI_ARGS
    return (*_BT709_BASE_VUI_ARGS, "-bsf:v", _BT709_H264_BSF)


def build_mp4_transcode_args(
    ffmpeg_bin: str,
    src: Path,
    part_dest: Path,
    color: VideoColorInfo,
    *,
    supports_zscale: bool,
    preset: str = "veryfast",
    crf: int = 23,
    encoder: str = "libx264",
    map_audio: bool = False,
) -> list[str]:
    """Build complete FFmpeg CLI arguments for H.264 MP4 output with accurate VUI metadata."""
    vf = build_sdr_bt709_video_filter(color, supports_zscale=supports_zscale)
    vui_args = _build_output_vui_args(color, supports_zscale=supports_zscale, encoder=encoder)
    stream_args: list[str] = []
    if map_audio:
        stream_args.extend(["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"])
        if color.has_audio:
            if (color.audio_codec or "").strip().lower() == "aac":
                stream_args.extend(["-c:a", "copy"])
            else:
                stream_args.extend(["-c:a", "aac", "-b:a", "192k"])
    return [
        ffmpeg_bin,
        "-y",
        "-i",
        str(src),
        *stream_args,
        "-vf",
        vf,
        *_encoder_args(encoder, preset=preset, crf=crf),
        "-pix_fmt",
        "yuv420p",
        *vui_args,
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        str(part_dest),
    ]
