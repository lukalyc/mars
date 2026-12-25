"""Configuration model and YAML loader for the Debrief Agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from frc_match_core.config import DEFAULT_TEAM_NUMBER, load_yaml_dict, save_yaml_dict
from pydantic import BaseModel, Field, model_validator


class DebriefConfig(BaseModel):
    """Runtime configuration for a Flight Crew Debrief Laptop (ThinkPad X12 Gen 1)."""

    team_number: int = DEFAULT_TEAM_NUMBER
    unit_number: int = Field(default=1, ge=1, le=9)
    device_id: str = "debrief-1"
    label: str = "Debrief 1"
    cart_url: str = "http://10.1.18.250:8080"
    debrief_ip: str = "10.1.18.245"

    archive_root: str = r"C:\FRC_DebriefData"
    data_dir: str = r"C:\ProgramData\Team118\debrief_agent"
    player_host: str = "127.0.0.1"
    player_port: int = 8095
    player_dist_dir: str | None = None
    log_dir: str | None = None
    install_root: str = r"C:\Team118"

    poll_interval_seconds: float = 2.0
    # Only real competition/practice matches (P/Q/E) sync by default; Test_* runs stay on Cart/Pit.
    include_test_runs: bool = False
    # Target keeping as much history as fits above min_free_gb (clamped to 15 GB on <=160 GB volumes).
    min_free_gb: float = 20.0
    # 0 = retain as many past events as disk capacity allows; >0 caps total distinct events kept.
    max_retained_events: int = 0

    auto_open_on_disconnect: bool = True
    min_dock_seconds_for_auto_open: float = 3.0
    disconnect_probe_threshold: int = 2
    auto_open_cooldown_seconds: float = 15.0

    auto_configure_usb_nic: bool = True
    browser_executable: str | None = None
    pairing_token: str = ""

    @model_validator(mode="after")
    def _derive_unit_defaults(self) -> "DebriefConfig":
        # Derive device_id / label / IP cleanly from team_number + unit_number if defaults untouched.
        if self.device_id == "debrief-1" and self.unit_number != 1:
            self.device_id = f"debrief-{self.unit_number}"
        if self.label == "Debrief 1" and self.unit_number != 1:
            self.label = f"Debrief {self.unit_number}"
        if self.debrief_ip == "10.1.18.245" and (self.team_number != 118 or self.unit_number != 1):
            high = self.team_number // 100
            low = self.team_number % 100
            self.debrief_ip = f"10.{high}.{low}.{244 + self.unit_number}"
        return self

    @property
    def archive_dir(self) -> Path:
        return Path(self.archive_root)

    @property
    def data_root_dir(self) -> Path:
        p = Path(self.data_dir)
        return p.parent if p.name == "debrief_agent" else p

    @property
    def evicted_state_path(self) -> Path:
        return Path(self.data_dir) / "evicted_bundles.json"

    @property
    def edits_state_path(self) -> Path:
        return Path(self.data_dir) / "applied_edits.json"

    def to_public_dict(self) -> dict[str, Any]:
        payload = self.model_dump()
        payload.pop("pairing_token", None)
        payload["pairing_configured"] = bool(self.pairing_token.strip())
        return payload


def load_debrief_config(path: Path | None = None) -> DebriefConfig:
    if path is None:
        return DebriefConfig()
    raw = load_yaml_dict(path)
    return DebriefConfig.model_validate(raw)


def save_debrief_config(path: Path, config: DebriefConfig) -> None:
    save_yaml_dict(path, config.model_dump())
