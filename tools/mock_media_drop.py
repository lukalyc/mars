"""CLI helper to create mock field-video drops and initialize mock FRC_SHUTTLE volumes."""

from __future__ import annotations

import argparse
import os
import time
import uuid
from pathlib import Path

from frc_match_core.models import ShuttleMarker
from frc_match_core.storage import atomic_write_json


def create_mock_video(dest_dir: Path, filename: str | None = None, size_bytes: int = 128_000) -> Path:
    """Drop a synthetic MP4 file with fresh mtime into a media directory."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = filename or f"VID_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
    target = dest_dir / name
    # Minimal ftyp MP4 header box + random bytes
    header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    target.write_bytes(header + os.urandom(max(0, size_bytes - len(header))))
    return target


def init_mock_shuttle(shuttle_dir: Path, team_number: int = 118) -> Path:
    """Create a `.frc-shuttle.json` marker inside shuttle_dir."""
    shuttle_dir.mkdir(parents=True, exist_ok=True)
    marker = ShuttleMarker(team_number=team_number, shuttle_id=f"shuttle-{uuid.uuid4().hex[:8]}")
    marker_path = shuttle_dir / ".frc-shuttle.json"
    atomic_write_json(marker_path, marker.model_dump(mode="json"))
    return marker_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock media & FRC_SHUTTLE helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    drop_cmd = sub.add_parser("video", help="Create a mock field video file")
    drop_cmd.add_argument("dir", type=Path)
    drop_cmd.add_argument("--name", default=None)
    drop_cmd.add_argument("--size", type=int, default=128_000)

    shuttle_cmd = sub.add_parser("shuttle", help="Initialize a mock FRC_SHUTTLE directory")
    shuttle_cmd.add_argument("dir", type=Path)

    args = parser.parse_args()
    if args.cmd == "video":
        created = create_mock_video(args.dir, args.name, args.size)
        print(f"Created mock video: {created}")
    elif args.cmd == "shuttle":
        marker = init_mock_shuttle(args.dir)
        print(f"Initialized mock FRC_SHUTTLE: {marker}")


if __name__ == "__main__":
    main()
