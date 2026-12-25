"""Team 118 defaults and YAML configuration helpers."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

DEFAULT_TEAM_NUMBER = 118


class LimelightConfig(BaseModel):
    """Configuration for a single Limelight camera on the robot."""

    name: str
    host: str
    port: int = 5801


class Team118Defaults:
    """Default FRC Team 118 networking and host parameters."""

    team_number: int = DEFAULT_TEAM_NUMBER
    roborio_host: str = "10.1.18.2"
    roborio_mdns: str = "roborio-118-frc.local"
    cart_robot_ip: str = "10.1.18.250"
    pit_pc_ip: str = "10.1.18.240"
    field_recorder_ip: str = "10.1.18.248"
    driver_station_ip: str = "10.1.18.5"
    limelights: tuple[LimelightConfig, ...] = (
        LimelightConfig(name="limelight-front", host="10.1.18.11", port=5801),
        LimelightConfig(name="limelight-back", host="10.1.18.12", port=5801),
    )


def load_yaml_dict(path: Path) -> dict[str, Any]:
    """Load a YAML file as a dictionary, returning {} if absent."""
    if not path.is_file():
        return {}
    loaded = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    if not isinstance(loaded, dict):
        return {}
    return loaded


def save_yaml_dict(path: Path, data: dict[str, Any]) -> None:
    """Atomically write a YAML dictionary to disk with fsync and Windows replace retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    dumped = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(dumped)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp_path, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
