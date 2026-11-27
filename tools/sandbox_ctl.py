"""Local sandbox controller for zero-hardware full-stack verification on a dev laptop."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from frc_match_core import parse_manual_match_label, parse_wpilog_filename, save_yaml_dict

from tools.mock_limelight_http import seed_sample_recordings
from tools.mock_media_drop import create_mock_video, init_mock_shuttle
from tools.mock_roborio_sftp import seed_sample_logs

DEFAULT_SANDBOX_DIR = Path("./data/sandbox")


def init_sandbox(
    sandbox_dir: Path,
    *,
    real_logs_dir: Path | None = None,
    copy_real_count: int = 2,
) -> dict[str, Path]:
    """Initialize sandbox directories, mock Shuttle marker, sample data, and YAML configs."""
    sandbox_dir = sandbox_dir.resolve()
    rio_dir = sandbox_dir / "rio_logs"
    ll_dir = sandbox_dir / "ll_front"
    media_dir = sandbox_dir / "media_in"
    shuttle_dir = sandbox_dir / "shuttle"
    cart_data = sandbox_dir / "cart_data"
    pit_archive = sandbox_dir / "pit_archive"
    pit_data = sandbox_dir / "pit_data"
    logs_dir = sandbox_dir / "logs"

    for d in (rio_dir, ll_dir, media_dir, shuttle_dir, cart_data, pit_archive, pit_data, logs_dir):
        d.mkdir(parents=True, exist_ok=True)

    init_mock_shuttle(shuttle_dir, team_number=118)
    seed_sample_recordings(ll_dir, clip_name="recording_0042")

    copied_real = 0
    if real_logs_dir is not None and real_logs_dir.is_dir() and copy_real_count > 0:
        candidates = sorted(real_logs_dir.glob("*.wpilog"))
        fms_candidates = [p for p in candidates if (parsed := parse_wpilog_filename(p.name)) and parsed.is_fms]
        for src in (fms_candidates or candidates)[:copy_real_count]:
            dest = rio_dir / src.name
            if not dest.exists():
                shutil.copy2(src, dest)
            # Touch mtime so sandbox auto-pull does not skip older real competition logs
            now = time.time()
            os.utime(dest, (now, now))
            copied_real += 1

    if copied_real == 0:
        seed_sample_logs(rio_dir)
        now = time.time()
        for p in rio_dir.glob("*.wpilog"):
            os.utime(p, (now, now))

    cart_cfg_path = sandbox_dir / "sandbox-cart.yaml"
    save_yaml_dict(
        cart_cfg_path,
        {
            "team_number": 118,
            "default_event_code": "TXHOU",
            "cart_robot_ip": "127.0.0.1",
            "http_host": "127.0.0.1",
            "http_port": 8080,
            "roborio_host": "127.0.0.1",
            "roborio_port": 2222,
            "roborio_username": "lvuser",
            "roborio_password": "",
            "roborio_log_paths": ["/U/logs", "/home/lvuser/logs"],
            "limelights": [
                {"name": "limelight-front", "host": "127.0.0.1", "port": 5801},
            ],
            "limelight_flush_poll_interval": 1.0,
            "limelight_flush_max_wait": 15.0,
            "probe_interval_seconds": 1.5,
            "fms_log_max_age_days": 3,
            "scan_system_drives": False,
            "media_watch_dirs": [str(media_dir)],
            "shuttle_mount_paths": [str(shuttle_dir)],
            "enable_mdns": False,
            "enable_adb_adapter": False,
            "enable_ifuse_adapter": False,
            "enable_mass_storage_adapter": True,
            "data_dir": str(cart_data),
            "log_dir": str(logs_dir),
        },
    )

    pit_cfg_path = sandbox_dir / "sandbox-pit.yaml"
    save_yaml_dict(
        pit_cfg_path,
        {
            "team_number": 118,
            "archive_root": str(pit_archive),
            "data_dir": str(pit_data),
            "dashboard_host": "127.0.0.1",
            "dashboard_port": 8090,
            "cart_hub_url": "http://127.0.0.1:8080",
            "enable_mdns": False,
            "poll_interval_seconds": 2.0,
            "rclone_enabled": False,
            "ffmpeg_enabled": shutil.which("ffmpeg") is not None,
            "scan_system_drives": False,
            "extra_shuttle_watch_dirs": [str(shuttle_dir)],
            "log_dir": str(logs_dir),
        },
    )

    return {
        "sandbox_dir": sandbox_dir,
        "rio_dir": rio_dir,
        "ll_dir": ll_dir,
        "media_dir": media_dir,
        "shuttle_dir": shuttle_dir,
        "cart_config": cart_cfg_path,
        "pit_config": pit_cfg_path,
        "pit_archive": pit_archive,
    }


def drop_match(
    sandbox_dir: Path,
    match_label: str,
    *,
    event_code: str = "TXMAN",
    size_mb: float = 2.0,
    with_video: bool = False,
    with_limelight: bool = False,
) -> dict[str, Path]:
    """Simulate a newly finished match landing on the mock roboRIO, Limelight, and Media tablet."""
    parsed = parse_manual_match_label(match_label)
    if parsed is None:
        raise ValueError(f"Invalid match label '{match_label}' (expected e.g. Q42, P6, E11)")
    mtype, mnum = parsed
    canonical = f"{mtype}{mnum}"
    now_utc = datetime.now(timezone.utc)
    stamp = now_utc.strftime("%Y%m%d_%H%M%S")

    rio_dir = sandbox_dir / "rio_logs"
    rio_dir.mkdir(parents=True, exist_ok=True)
    wpilog_name = f"FRC_{stamp}_{event_code.upper()}_{canonical}.wpilog"
    wpilog_path = rio_dir / wpilog_name
    size_bytes = max(64_000, int(size_mb * 1024 * 1024))
    header = b"WPILOG\x00\x01\x00\x00\x00\x00"
    wpilog_path.write_bytes(header + os.urandom(size_bytes - len(header)))
    created: dict[str, Path] = {"wpilog": wpilog_path}

    if with_limelight:
        ll_dir = sandbox_dir / "ll_front"
        ll_dir.mkdir(parents=True, exist_ok=True)
        clip_stem = f"recording_{canonical}_{stamp}"
        avi_path = ll_dir / f"{clip_stem}.avi"
        avi_path.write_bytes(b"RIFF\x24\x00\x00\x00AVI " + os.urandom(256_000))
        manifest_path = ll_dir / f"{clip_stem}_manifest.jsonl"
        manifest_path.write_text(
            json.dumps({"match": canonical, "ts_ms": 0, "tv": 1}) + "\n",
            encoding="utf-8",
        )
        created["limelight_avi"] = avi_path

    if with_video:
        media_dir = sandbox_dir / "media_in"
        vid_path = create_mock_video(
            media_dir,
            filename=f"VID_{stamp}_{canonical}.mp4",
            size_bytes=max(128_000, int(size_mb * 512 * 1024)),
        )
        created["field_video"] = vid_path

    return created


def main() -> None:
    parser = argparse.ArgumentParser(description="Team 118 Local Sandbox Helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    init_p = sub.add_parser("init", help="Initialize sandbox directories and YAML configs")
    init_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)
    init_p.add_argument("--real-logs", type=Path, default=Path("../match-logs"))
    init_p.add_argument("--copy-real-count", type=int, default=2)

    drop_p = sub.add_parser("drop-match", help="Drop a simulated match onto mock hardware")
    drop_p.add_argument("match_label", help="e.g. Q42, P6, E11")
    drop_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)
    drop_p.add_argument("--event", default="TXMAN")
    drop_p.add_argument("--size-mb", type=float, default=2.0)
    drop_p.add_argument("--with-video", action="store_true")
    drop_p.add_argument("--with-limelight", action="store_true")

    vid_p = sub.add_parser("drop-video", help="Drop a simulated field video into media_in")
    vid_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)
    vid_p.add_argument("--name", default=None)
    vid_p.add_argument("--size-mb", type=float, default=1.0)

    rst_p = sub.add_parser("reset", help="Delete sandbox directory")
    rst_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)

    args = parser.parse_args()
    if args.cmd == "init":
        paths = init_sandbox(
            args.sandbox_dir,
            real_logs_dir=args.real_logs,
            copy_real_count=args.copy_real_count,
        )
        print(f"Sandbox initialized at {paths['sandbox_dir']}")
        print(f"  Cart config: {paths['cart_config']}")
        print(f"  Pit config:  {paths['pit_config']}")
    elif args.cmd == "drop-match":
        created = drop_match(
            args.sandbox_dir.resolve(),
            args.match_label,
            event_code=args.event,
            size_mb=args.size_mb,
            with_video=args.with_video,
            with_limelight=args.with_limelight,
        )
        for kind, path in created.items():
            print(f"Dropped {kind}: {path}")
    elif args.cmd == "drop-video":
        media_dir = args.sandbox_dir.resolve() / "media_in"
        vid = create_mock_video(
            media_dir,
            filename=args.name,
            size_bytes=max(64_000, int(args.size_mb * 1024 * 1024)),
        )
        print(f"Dropped field video: {vid}")
    elif args.cmd == "reset":
        target = args.sandbox_dir.resolve()
        if target.exists():
            shutil.rmtree(target)
            print(f"Removed sandbox: {target}")
        else:
            print(f"Sandbox not found: {target}")


if __name__ == "__main__":
    main()
