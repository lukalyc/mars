"""Local Debrief Video Browser preview launcher with synthetic Robonauts title card videos.

Seeds a local archive directory with realistic multi-event competition match bundles
(without touching any Cart Hub, USB-C NIC, or browser auto-launcher) so you can inspect
and iterate on the debrief Video Browser UI directly in a browser on a dev laptop.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _pkg_path in (
    REPO_ROOT / "shared",
    REPO_ROOT / "debrief-agent",
):
    if _pkg_path.is_dir() and str(_pkg_path) not in sys.path:
        sys.path.insert(0, str(_pkg_path))

import uvicorn  # noqa: E402
from debrief_agent.app import DebriefAgentController, create_app  # noqa: E402
from debrief_agent.config import DebriefConfig  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from frc_match_core.models import BundleFileEntry  # noqa: E402
from frc_match_core.storage import BundleStore  # noqa: E402
from frc_match_core.wpilog_inspector import build_synthetic_wpilog  # noqa: E402

DEFAULT_ARCHIVE_DIR = Path("./data/debrief-preview")
ACTIVE_EVENT_DIR = "2026_Houston"

_CANDIDATE_FONTS: tuple[str, ...] = (
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
)

# Minimal valid AVI header bytes so P1 renders an authentic offline "RAW AVI" badge.
_STUB_AVI_BYTES = b"RIFF$\x00\x00\x00AVI LIST\x18\x00\x00\x00hdrlavih\x08\x00\x00\x00\x00\x00\x00\x00"


def find_ffmpeg(explicit: Path | None = None) -> Path | None:
    """Locate an FFmpeg executable from explicit override, PATH, Team118 install, or build cache."""
    if explicit is not None:
        return explicit if explicit.is_file() else None

    which_path = shutil.which("ffmpeg")
    if which_path:
        return Path(which_path)

    installed = Path(r"C:\Team118\bin\ffmpeg.exe")
    if installed.is_file():
        return installed

    cache_dir = REPO_ROOT / ".build-cache"
    if cache_dir.is_dir():
        for name in ("ffmpeg.exe", "ffmpeg"):
            matches = sorted(cache_dir.rglob(name))
            for candidate in matches:
                if candidate.is_file():
                    return candidate
    return None


def find_font_file() -> Path | None:
    """Return a platform bold sans-serif font path for FFmpeg drawtext, if present."""
    for candidate in _CANDIDATE_FONTS:
        path = Path(candidate)
        if path.is_file():
            return path
    return None


def escape_ffmpeg_drawtext_path(path: Path | str) -> str:
    """Escape a filesystem path for FFmpeg's `drawtext=fontfile=...` option."""
    raw = str(path).replace("\\", "/")
    return raw.replace(":", r"\:").replace("'", r"\'")


def escape_ffmpeg_drawtext_text(text: str) -> str:
    """Escape dynamic text for FFmpeg's `drawtext=text='...'` option."""
    return (
        text.replace("\\", "\\\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("%", r"\%")
    )


def build_title_card_ffmpeg_args(
    dest: Path,
    *,
    ffmpeg_bin: Path,
    event_title: str,
    match_label: str,
    view_label: str,
    season_year: int,
    duration_s: float = 12.0,
    font_path: Path | None = None,
    use_drawtext: bool = True,
) -> list[str]:
    """Build FFmpeg CLI arguments for a 1s Robonauts title card + animated motion clip."""
    body_duration = max(2.0, duration_s - 1.0)
    card_base = (
        "drawbox=x=0:y=0:w=iw:h=18:color=#c71b29:t=fill,"
        "drawbox=x=120:y=462:w=1040:h=5:color=#f6b511:t=fill,"
        "drawbox=x=0:y=ih-12:w=iw:h=12:color=#f6b511:t=fill"
    )
    if use_drawtext:
        font_opt = f"fontfile='{escape_ffmpeg_drawtext_path(font_path)}':" if font_path else ""
        t_team = escape_ffmpeg_drawtext_text("TEAM 118 ROBONAUTS")
        t_event = escape_ffmpeg_drawtext_text(f"{season_year} - {event_title}")
        t_match = escape_ffmpeg_drawtext_text(f"Match {match_label}")
        t_view = escape_ffmpeg_drawtext_text(view_label)
        card_filter = (
            f"{card_base},"
            f"drawtext={font_opt}text='{t_team}':fontcolor=#f6b511:fontsize=34:"
            f"x=(w-text_w)/2:y=145,"
            f"drawtext={font_opt}text='{t_event}':fontcolor=white:fontsize=50:"
            f"x=(w-text_w)/2:y=240,"
            f"drawtext={font_opt}text='{t_match}':fontcolor=#f6b511:fontsize=88:"
            f"x=(w-text_w)/2:y=340,"
            f"drawtext={font_opt}text='{t_view}':fontcolor=#d4d4d4:fontsize=38:"
            f"x=(w-text_w)/2:y=505,"
            "setsar=1,format=yuv420p"
        )
    else:
        card_filter = (
            f"{card_base},"
            "drawbox=x=390:y=180:w=500:h=220:color=#1f1f1f:t=fill,"
            "drawbox=x=390:y=180:w=500:h=220:color=#f6b511:t=6,"
            "setsar=1,format=yuv420p"
        )

    filter_complex = (
        f"[0:v]{card_filter}[card];"
        "[1:v]setsar=1,format=yuv420p[body];"
        "[card][body]concat=n=2:v=1:a=0[v]"
    )
    return [
        str(ffmpeg_bin),
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=#050505:s=1280x720:d=1:r=30",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=1280x720:rate=30:duration={body_duration:.1f}",
        "-filter_complex",
        filter_complex,
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "26",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(dest),
    ]


def build_titled_field_mp4(
    dest: Path,
    *,
    ffmpeg_bin: Path,
    event_title: str,
    match_label: str,
    view_label: str,
    season_year: int,
    duration_s: float = 12.0,
) -> None:
    """Render a playable H.264 MP4 starting with a 1s Robonauts title card."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    font_path = find_font_file()
    cmd = build_title_card_ffmpeg_args(
        dest,
        ffmpeg_bin=ffmpeg_bin,
        event_title=event_title,
        match_label=match_label,
        view_label=view_label,
        season_year=season_year,
        duration_s=duration_s,
        font_path=font_path,
        use_drawtext=True,
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        # Retry without drawtext for minimal FFmpeg builds lacking libfreetype.
        fallback_cmd = build_title_card_ffmpeg_args(
            dest,
            ffmpeg_bin=ffmpeg_bin,
            event_title=event_title,
            match_label=match_label,
            view_label=view_label,
            season_year=season_year,
            duration_s=duration_s,
            font_path=None,
            use_drawtext=False,
        )
        proc2 = subprocess.run(fallback_cmd, capture_output=True, text=True, check=False)
        if proc2.returncode != 0:
            raise RuntimeError(
                f"FFmpeg title card render failed for {dest.name} "
                f"(primary rc={proc.returncode}: {proc.stderr.strip()}; "
                f"fallback rc={proc2.returncode}: {proc2.stderr.strip()})"
            )


def build_limelight_mp4(
    dest: Path,
    *,
    ffmpeg_bin: Path,
    camera_label: str,
    match_label: str,
    color_tint: str,
    duration_s: float = 12.0,
) -> None:
    """Render a distinct animated H.264 MP4 for a secondary camera angle."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    font_path = find_font_file()
    base_vf = (
        f"drawbox=x=0:y=0:w=iw:h=84:color={color_tint}@0.75:t=fill,"
        f"drawbox=x=0:y=ih-12:w=iw:h=12:color={color_tint}:t=fill,"
        "setsar=1,format=yuv420p"
    )
    drawtext_vf = base_vf
    if font_path is not None:
        font_opt = f"fontfile='{escape_ffmpeg_drawtext_path(font_path)}':"
        banner = escape_ffmpeg_drawtext_text(f"{camera_label} - {match_label}")
        drawtext_vf = (
            f"drawbox=x=0:y=0:w=iw:h=84:color={color_tint}@0.75:t=fill,"
            f"drawbox=x=0:y=ih-12:w=iw:h=12:color={color_tint}:t=fill,"
            f"drawtext={font_opt}text='{banner}':fontcolor=white:fontsize=38:x=32:y=24,"
            "setsar=1,format=yuv420p"
        )

    def _run(vf: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                str(ffmpeg_bin),
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"testsrc2=size=1280x720:rate=30:duration={duration_s:.1f}",
                "-vf",
                vf,
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "26",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(dest),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    proc = _run(drawtext_vf)
    if proc.returncode != 0:
        proc2 = _run(base_vf)
        proc2.check_returncode()


def _fallback_webm_bytes(duration_s: float = 15.0) -> bytes:
    helpers_dir = REPO_ROOT / "e2e" / "helpers"
    if str(helpers_dir) not in sys.path:
        sys.path.insert(0, str(helpers_dir))
    from synthetic_video import build_synthetic_webm

    return build_synthetic_webm(duration_s=duration_s)


def _sha256_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
            size += len(chunk)
    return size, h.hexdigest()


def _record_media(
    store: BundleStore,
    bdir: Path,
    rel_path: str,
    *,
    category: str,
    source_device: str,
    captured_at: datetime,
    camera_view: str | None = None,
    title_card_seconds: float | None = None,
    duration_seconds: float | None = None,
) -> None:
    full_path = bdir / rel_path
    size_bytes, sha256 = _sha256_file(full_path)
    entry = BundleFileEntry(
        relative_path=rel_path,
        category=category,  # type: ignore[arg-type]
        original_filename=full_path.name,
        size_bytes=size_bytes,
        sha256=sha256,
        source_device=source_device,
        captured_at=captured_at,
        ingested_at=captured_at,
        sort_confidence="verified",
        camera_view=camera_view,
        title_card_seconds=title_card_seconds,
        duration_seconds=duration_seconds,
    )
    store.record_file(bdir, entry, reset_downstream_sync=False)


def _seed_single_match(
    store: BundleStore,
    *,
    bundle_id: str,
    event_code: str,
    event_title: str,
    season_year: int,
    match_type: str,
    match_number: int,
    display_name: str,
    captured_at: datetime,
    wpilog_bytes: bytes,
    wpilog_sha: str,
    ffmpeg_bin: Path | None,
    fallback_webm: bytes | None,
    limelights: list[tuple[str, str, str]],
    include_other: bool = False,
    include_raw_avi: bool = False,
    include_wpilog: bool = True,
) -> None:
    bdir, _ = store.ensure_bundle(
        event_code=event_code,
        season_year=season_year,
        match_type=match_type,  # type: ignore[arg-type]
        match_number=match_number,
        display_name=display_name,
        event_dir=f"{season_year}_{event_code}",
        match_dir=display_name,
        bundle_id=bundle_id,
        bundle_kind="match",
        drive_approval="approved",
    )

    if ffmpeg_bin is not None:
        field_rel = f"video/{event_code}_{display_name}_Field-side.mp4"
        field_path = bdir / field_rel
        build_titled_field_mp4(
            field_path,
            ffmpeg_bin=ffmpeg_bin,
            event_title=event_title,
            match_label=display_name,
            view_label="Field-side",
            season_year=season_year,
        )
    else:
        assert fallback_webm is not None
        field_rel = f"video/{event_code}_{display_name}_Field-side.webm"
        field_path = bdir / field_rel
        field_path.parent.mkdir(parents=True, exist_ok=True)
        field_path.write_bytes(fallback_webm)

    _record_media(
        store,
        bdir,
        field_rel,
        category="field_video",
        source_device="preview-field-cam",
        captured_at=captured_at,
        camera_view="Field-side",
        title_card_seconds=1.0 if ffmpeg_bin is not None else 0.0,
        duration_seconds=12.0 if ffmpeg_bin is not None else 15.0,
    )

    for folder, label, tint in limelights:
        if ffmpeg_bin is not None:
            ll_rel = f"limelight/{folder}/{display_name}_{folder}.mp4"
            ll_path = bdir / ll_rel
            build_limelight_mp4(
                ll_path,
                ffmpeg_bin=ffmpeg_bin,
                camera_label=label,
                match_label=display_name,
                color_tint=tint,
            )
        else:
            assert fallback_webm is not None
            ll_rel = f"limelight/{folder}/{display_name}_{folder}.webm"
            ll_path = bdir / ll_rel
            ll_path.parent.mkdir(parents=True, exist_ok=True)
            ll_path.write_bytes(fallback_webm)

        _record_media(
            store,
            bdir,
            ll_rel,
            category="limelight_video",
            source_device=f"limelight-{folder}",
            captured_at=captured_at,
        )

    if include_raw_avi:
        avi_rel = f"limelight/intake/{display_name}_raw.avi"
        avi_path = bdir / avi_rel
        avi_path.parent.mkdir(parents=True, exist_ok=True)
        avi_path.write_bytes(_STUB_AVI_BYTES)
        _record_media(
            store,
            bdir,
            avi_rel,
            category="limelight_video",
            source_device="limelight-intake",
            captured_at=captured_at,
        )

    if include_other:
        if ffmpeg_bin is not None:
            other_rel = f"other/{display_name}_overhead.mp4"
            other_path = bdir / other_rel
            build_limelight_mp4(
                other_path,
                ffmpeg_bin=ffmpeg_bin,
                camera_label="Overhead Camera",
                match_label=display_name,
                color_tint="#6c5ce7",
            )
        else:
            assert fallback_webm is not None
            other_rel = f"other/{display_name}_overhead.webm"
            other_path = bdir / other_rel
            other_path.parent.mkdir(parents=True, exist_ok=True)
            other_path.write_bytes(fallback_webm)

        _record_media(
            store,
            bdir,
            other_rel,
            category="other",
            source_device="preview-overhead",
            captured_at=captured_at,
        )

    if include_wpilog:
        log_rel = f"robot/FRC_{season_year}_{event_code}_{display_name}.wpilog"
        log_path = bdir / log_rel
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(wpilog_bytes)
        log_entry = BundleFileEntry(
            relative_path=log_rel,
            category="robot_log",
            original_filename=log_path.name,
            size_bytes=len(wpilog_bytes),
            sha256=wpilog_sha,
            source_device="roborio",
            captured_at=captured_at,
            ingested_at=captured_at,
            fms_match_label=display_name,
            fms_event_code=event_code,
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=135.0,
            wpilog_had_auto=True,
            wpilog_had_teleop=True,
        )
        store.record_file(bdir, log_entry, reset_downstream_sync=False)

    manifest = store.load_manifest(bdir)
    if manifest is not None:
        manifest.created_at = captured_at
        manifest.updated_at = captured_at
        store.save_manifest(bdir, manifest)


def seed_preview_archive(
    archive_dir: Path,
    *,
    reset: bool = False,
    ffmpeg_bin: Path | None = None,
) -> dict[str, Any]:
    """Seed realistic multi-event competition match bundles into `archive_dir`."""
    archive_dir = archive_dir.resolve()
    if reset and archive_dir.exists():
        shutil.rmtree(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)

    store = BundleStore(archive_dir)
    existing = store.list_bundles()
    if existing and not reset:
        return {
            "seeded": False,
            "bundle_count": len(existing),
            "mode": "existing",
            "archive_dir": str(archive_dir),
        }

    fallback_webm = None if ffmpeg_bin is not None else _fallback_webm_bytes(duration_s=15.0)
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_wpilog = Path(tmp_dir) / "sample.wpilog"
        build_synthetic_wpilog(
            tmp_wpilog,
            enabled_segments=[(0.0, 15.0, True), (18.0, 138.0, False)],
            total_duration_s=140.0,
            fms_attached=True,
        )
        wpilog_bytes = tmp_wpilog.read_bytes()
    wpilog_sha = hashlib.sha256(wpilog_bytes).hexdigest()

    base_time = datetime(2026, 4, 4, 15, 0, tzinfo=timezone.utc)
    specs: list[dict[str, Any]] = [
        # Past event: 2026_Waco
        {
            "bundle_id": "preview-waco-q12",
            "event_code": "Waco",
            "event_title": "Waco District",
            "season_year": 2026,
            "match_type": "Q",
            "match_number": 12,
            "display_name": "Q12",
            "captured_at": base_time - timedelta(days=14),
            "limelights": [("intake", "Limelight Intake", "#198754")],
        },
        {
            "bundle_id": "preview-waco-e4",
            "event_code": "Waco",
            "event_title": "Waco District",
            "season_year": 2026,
            "match_type": "E",
            "match_number": 4,
            "display_name": "E4",
            "captured_at": base_time - timedelta(days=13, hours=20),
            "limelights": [("shooter", "Limelight Shooter", "#0d6efd")],
        },
        # Active event: 2026_Houston
        {
            "bundle_id": "preview-houston-p1",
            "event_code": "Houston",
            "event_title": "Houston District",
            "season_year": 2026,
            "match_type": "P",
            "match_number": 1,
            "display_name": "P1",
            "captured_at": base_time,
            "limelights": [],
            "include_raw_avi": True,
            "include_wpilog": False,
        },
        {
            "bundle_id": "preview-houston-q7",
            "event_code": "Houston",
            "event_title": "Houston District",
            "season_year": 2026,
            "match_type": "Q",
            "match_number": 7,
            "display_name": "Q7",
            "captured_at": base_time + timedelta(hours=1),
            "limelights": [("intake", "Limelight Intake", "#198754")],
        },
        {
            "bundle_id": "preview-houston-q17",
            "event_code": "Houston",
            "event_title": "Houston District",
            "season_year": 2026,
            "match_type": "Q",
            "match_number": 17,
            "display_name": "Q17",
            "captured_at": base_time + timedelta(hours=2),
            "limelights": [
                ("intake", "Limelight Intake", "#198754"),
                ("shooter", "Limelight Shooter", "#0d6efd"),
            ],
        },
        {
            "bundle_id": "preview-houston-q42",
            "event_code": "Houston",
            "event_title": "Houston District",
            "season_year": 2026,
            "match_type": "Q",
            "match_number": 42,
            "display_name": "Q42",
            "captured_at": base_time + timedelta(hours=3),
            "limelights": [
                ("intake", "Limelight Intake", "#198754"),
                ("shooter", "Limelight Shooter", "#0d6efd"),
            ],
            "include_other": True,
        },
        {
            "bundle_id": "preview-houston-e1",
            "event_code": "Houston",
            "event_title": "Houston District",
            "season_year": 2026,
            "match_type": "E",
            "match_number": 1,
            "display_name": "E1",
            "captured_at": base_time + timedelta(hours=4),
            "limelights": [("shooter", "Limelight Shooter", "#0d6efd")],
        },
    ]

    for spec in specs:
        _seed_single_match(
            store,
            wpilog_bytes=wpilog_bytes,
            wpilog_sha=wpilog_sha,
            ffmpeg_bin=ffmpeg_bin,
            fallback_webm=fallback_webm,
            **spec,
        )

    return {
        "seeded": True,
        "bundle_count": len(specs),
        "mode": "ffmpeg_mp4_title_cards" if ffmpeg_bin is not None else "synthetic_webm_fallback",
        "archive_dir": str(archive_dir),
    }


def _pick_active_event(archive_dir: Path) -> str | None:
    store = BundleStore(archive_dir)
    bundles = [m for m in store.list_bundles() if m.files and m.bundle_kind == "match"]
    if not bundles:
        return None
    if any(m.event_dir == ACTIVE_EVENT_DIR for m in bundles):
        return ACTIVE_EVENT_DIR
    bundles.sort(key=lambda m: m.updated_at, reverse=True)
    return bundles[0].event_dir


def create_preview_app(
    archive_dir: Path,
    *,
    port: int = 8095,
    host: str = "127.0.0.1",
) -> FastAPI:
    """Build a standalone loopback-only debrief preview FastAPI app with no background workers."""
    archive_dir = archive_dir.resolve()
    state_dir = archive_dir / "_preview_state"
    cfg = DebriefConfig(
        archive_root=str(archive_dir),
        data_dir=str(state_dir),
        player_host=host,
        player_port=port,
        auto_open_on_disconnect=False,
        auto_configure_usb_nic=False,
    )
    ctrl = DebriefAgentController(cfg)
    ctrl.sync_engine.cart_active_event = _pick_active_event(archive_dir)
    return create_app(cfg, start_workers=False, controller=ctrl)


def _ensure_player_built() -> None:
    player_dir = REPO_ROOT / "debrief-agent" / "player"
    dist_index = player_dir / "dist" / "index.html"
    if dist_index.is_file():
        return
    npm_cmd = shutil.which("npm")
    if not npm_cmd:
        raise RuntimeError(
            "debrief-agent/player/dist is missing and `npm` was not found on PATH. "
            "Install Node.js or build the player UI first."
        )
    if not (player_dir / "node_modules").is_dir():
        print("Installing debrief-agent/player npm dependencies...")
        subprocess.run([npm_cmd, "--prefix", str(player_dir), "ci"], check=True)
    print("Building debrief-agent/player frontend bundle...")
    subprocess.run([npm_cmd, "--prefix", str(player_dir), "run", "build"], check=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a standalone local preview of the MARS Debrief Video Browser."
    )
    parser.add_argument(
        "--archive-dir",
        type=Path,
        default=DEFAULT_ARCHIVE_DIR,
        help="Local archive directory for preview match bundles (default: ./data/debrief-preview).",
    )
    parser.add_argument("--port", type=int, default=8095, help="Local TCP port (default: 8095).")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Wipe --archive-dir and re-seed fresh sample matches.",
    )
    parser.add_argument(
        "--no-seed",
        action="store_true",
        help="Do not seed fake matches; serve whatever is already inside --archive-dir.",
    )
    parser.add_argument(
        "--seed-only",
        action="store_true",
        help="Seed sample matches into --archive-dir and exit without starting uvicorn.",
    )
    parser.add_argument(
        "--no-build",
        action="store_true",
        help="Skip checking/building debrief-agent/player/dist before starting.",
    )
    parser.add_argument(
        "--ffmpeg",
        type=Path,
        default=None,
        help="Explicit path to ffmpeg executable for generating Robonauts title card MP4s.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    archive_dir = args.archive_dir.resolve()
    ffmpeg_bin = find_ffmpeg(args.ffmpeg)

    if not args.no_seed:
        info = seed_preview_archive(archive_dir, reset=args.reset, ffmpeg_bin=ffmpeg_bin)
        if info["seeded"]:
            print(
                f"Seeded {info['bundle_count']} preview match bundles into {info['archive_dir']} "
                f"({info['mode']})."
            )
            if ffmpeg_bin is None:
                print(
                    "Tip: Install ffmpeg (or pass --ffmpeg <path>) to render 1-second "
                    "Robonauts title card MP4 clips instead of synthetic WebM placeholders."
                )
        else:
            print(
                f"Using existing {info['bundle_count']} match bundles in {info['archive_dir']} "
                "(pass --reset to regenerate sample data)."
            )

    if args.seed_only:
        return

    if not args.no_build:
        _ensure_player_built()

    app = create_preview_app(archive_dir, port=args.port, host=args.host)
    print(f"Debrief preview ready at: http://{args.host}:{args.port}")
    print(f"Archive directory:        {archive_dir}")
    print("Browser auto-launch:      DISABLED (open the URL above manually).")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
