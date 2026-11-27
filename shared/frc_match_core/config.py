"""Team 118 defaults and YAML configuration helpers."""

from __future__ import annotations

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
    cart_robot_ip: str = "10.1.18.50"
    driver_station_ip: str = "10.1.18.5"
    limelights: tuple[LimelightConfig, ...] = (
        LimelightConfig(name="limelight-front", host="10.1.18.11", port=5801),
        LimelightConfig(name="limelight-back", host="10.1.18.12", port=5801),
    )


def load_yaml_dict(path: Path) -> dict[str, Any]:
    """Load a YAML file as a dictionary, returning {} if absent."""
    if not path.is_file():
        return {}
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return {}
    return loaded


def save_yaml_dict(path: Path, data: dict[str, Any]) -> None:
    """Atomically write a YAML dictionary to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.tmp"
    dumped = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    tmp_path.write_text(dumped, encoding="utf-8", newline="\n")
    tmp_path.replace(path)
