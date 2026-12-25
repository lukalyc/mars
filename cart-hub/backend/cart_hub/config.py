"""Configuration model and YAML loader for Cart Hub."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from frc_match_core.config import DEFAULT_TEAM_NUMBER, LimelightConfig, load_yaml_dict, save_yaml_dict
from pydantic import BaseModel, Field


class CartConfig(BaseModel):
    """Runtime configuration for the Robot Cart Computing Hub."""

    team_number: int = DEFAULT_TEAM_NUMBER
    default_event_code: str = "TXHOU"
    cart_robot_ip: str = "10.1.18.250"
    http_host: str = "0.0.0.0"
    http_port: int = 8080
    # Extra DNS names accepted in the Host header (IPs, single-label and *.local names always are)
    allowed_hosts: list[str] = Field(default_factory=list)
    # Extra client IPs allowed to use touchscreen-only actions (the on-cart kiosk is always allowed)
    control_allowed_ips: list[str] = Field(default_factory=list)
    # Optional shared secret pairing this Cart Hub with its trusted Pit Station
    pairing_token: str = ""
    # Optional Ed25519 public key override (base64 raw 32 bytes) for isolated tests
    release_signing_public_key: str | None = None

    roborio_host: str = "10.1.18.2"
    roborio_port: int = 22
    roborio_username: str = "lvuser"
    roborio_password: str = ""
    roborio_fallback_username: str = "systemcore"
    roborio_fallback_password: str = "systemcore"
    roborio_log_paths: list[str] = Field(
        default_factory=lambda: [
            "/U/logs",
            "/u/logs",
            "/media/sda1/logs",
            "/home/lvuser/logs",
            "/home/systemcore/logs",
            "/U/ctre-logs",
            "/media/sda1/ctre-logs",
            "/home/lvuser/ctre-logs",
        ]
    )

    limelights: list[LimelightConfig] = Field(
        default_factory=lambda: [
            LimelightConfig(name="limelight-front", host="10.1.18.11", port=5801),
            LimelightConfig(name="limelight-back", host="10.1.18.12", port=5801),
        ]
    )
    limelight_flush_poll_interval: float = 1.5
    limelight_flush_max_wait: float = 30.0
    probe_interval_seconds: float = 1.5

    auto_pull_fms_logs: bool = True
    auto_pull_non_fms_logs: bool = True
    auto_pull_hoot_logs: bool = True
    auto_pull_limelights: bool = True
    auto_pull_media: bool = True
    audio_chimes: bool = True
    ffmpeg_enabled: bool = True
    ffmpeg_executable: str = "ffmpeg"
    ffmpeg_timeout_seconds: float = 300.0
    video_encoder: str = "auto"

    min_log_size_bytes: int = 50_000
    fms_log_max_age_days: int = 3
    media_recency_minutes: int = 45
    scan_system_drives: bool = True
    media_watch_dirs: list[str] = Field(default_factory=lambda: ["/media", "/run/media"])
    shuttle_mount_paths: list[str] = Field(
        default_factory=lambda: ["/mnt/shuttle", "/media", "/run/media"]
    )

    enable_mdns: bool = True
    enable_adb_adapter: bool = True
    enable_ifuse_adapter: bool = True
    enable_mass_storage_adapter: bool = True

    data_dir: str = "./data/cart_hub"
    log_dir: str | None = None
    frontend_dist_dir: str | None = None
    install_root: str = r"C:\Team118"

    @property
    def archive_dir(self) -> Path:
        return Path(self.data_dir) / "archive"

    @property
    def data_root_dir(self) -> Path:
        p = Path(self.data_dir)
        return p.parent if p.name == "cart_hub" else p

    @property
    def ledger_db_path(self) -> Path:
        return Path(self.data_dir) / "cart_state.db"

    def to_public_dict(self) -> dict[str, Any]:
        payload = self.model_dump()
        payload.pop("roborio_password", None)
        payload.pop("roborio_fallback_password", None)
        payload.pop("pairing_token", None)
        payload.pop("control_allowed_ips", None)
        payload.pop("release_signing_public_key", None)
        return payload


def load_cart_config(path: Path | None = None) -> CartConfig:
    if path is None:
        return CartConfig()
    raw = load_yaml_dict(path)
    return CartConfig.model_validate(raw)


def save_cart_config(path: Path, config: CartConfig) -> None:
    save_yaml_dict(path, config.model_dump())
