"""Shared video color-space probing, HDR->SDR tone-mapping, and BT.709 VUI transcode helpers."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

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

_zscale_support_cache: dict[str, bool] = {}


@dataclass(frozen=True, slots=True)
class VideoColorInfo:
    """Color metadata extracted from the primary video stream via ffprobe."""

    color_transfer: str | None = None
    color_primaries: str | None = None
    color_space: str | None = None
    color_range: str | None = None
    pix_fmt: str | None = None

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


async def probe_video_color(
    src: Path,
    *,
    ffmpeg_bin: str = "ffmpeg",
    timeout_seconds: float = 10.0,
) -> VideoColorInfo:
    """Probe color metadata of the first video stream in ``src`` using ffprobe."""
    ffprobe_bin = resolve_ffprobe_executable(ffmpeg_bin)
    if not ffprobe_bin:
        return VideoColorInfo()

    try:
        proc = await asyncio.create_subprocess_exec(
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=color_transfer,color_primaries,color_space,color_range,pix_fmt",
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
            return VideoColorInfo()
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise
        if proc.returncode != 0 or not out_b:
            return VideoColorInfo()
        payload = json.loads(out_b.decode(errors="replace"))
        streams = payload.get("streams") or []
        if not streams or not isinstance(streams[0], dict):
            return VideoColorInfo()
        st = streams[0]
        return VideoColorInfo(
            color_transfer=_clean_tag(st.get("color_transfer")),
            color_primaries=_clean_tag(st.get("color_primaries")),
            color_space=_clean_tag(st.get("color_space")),
            color_range=_clean_tag(st.get("color_range")),
            pix_fmt=_clean_tag(st.get("pix_fmt")),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("ffprobe color metadata probe failed for %s: %s", src.name, exc)
        return VideoColorInfo()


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


def _build_output_vui_args(color: VideoColorInfo, *, supports_zscale: bool) -> tuple[str, ...]:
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
        return (
            "-colorspace",
            min_mat,
            "-color_primaries",
            pin,
            "-color_trc",
            tin,
            "-color_range",
            rng,
            "-x264-params",
            f"colorprim={pin}:transfer={tin}:colormatrix={min_mat}:fullrange={fullrange}",
        )
    return BT709_VUI_ARGS


def build_mp4_transcode_args(
    ffmpeg_bin: str,
    src: Path,
    part_dest: Path,
    color: VideoColorInfo,
    *,
    supports_zscale: bool,
    preset: str = "veryfast",
    crf: int = 23,
) -> list[str]:
    """Build complete FFmpeg CLI arguments for H.264 MP4 output with accurate VUI metadata."""
    vf = build_sdr_bt709_video_filter(color, supports_zscale=supports_zscale)
    vui_args = _build_output_vui_args(color, supports_zscale=supports_zscale)
    return [
        ffmpeg_bin,
        "-y",
        "-i",
        str(src),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        *vui_args,
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        str(part_dest),
    ]
