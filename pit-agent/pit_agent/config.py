"""Configuration model and YAML loader for Pit Agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from frc_match_core.config import DEFAULT_TEAM_NUMBER, load_yaml_dict, save_yaml_dict
from pydantic import BaseModel, Field


class PitConfig(BaseModel):
    """Runtime settings for the Windows 11 Pit Computer sync agent."""

    team_number: int = DEFAULT_TEAM_NUMBER
    archive_root: str = "./data/pit_archive"
    data_dir: str = "./data/pit_agent"
    dashboard_host: str = "127.0.0.1"
    # Extra DNS names accepted in the Host header (IPs, localhost and single-label names always are)
    allowed_hosts: list[str] = Field(default_factory=list)
    dashboard_port: int = 8090

    cart_hub_url: str | None = None
    # Optional Cart host/IP allowlist (e.g. ["10.1.18.250"]). When set, rogue mDNS carts are ignored.
    allowed_cart_hosts: list[str] = Field(default_factory=list)
    # Optional shared secret pairing this Pit Station with its Cart Hub (never sent over the wire).
    pairing_token: str = ""
    # Optional Ed25519 public key override (base64 raw 32 bytes) for isolated tests.
    release_signing_public_key: str | None = None
    enable_mdns: bool = True
    poll_interval_seconds: float = 2.0

    rclone_enabled: bool = True
    rclone_executable: str = "rclone"
    rclone_config_file: str | None = None
    rclone_remote: str = "team118-gdrive:"
    rclone_root_folder: str = "FRC_MatchData"
    rclone_base_backoff_seconds: float = 5.0
    rclone_max_backoff_seconds: float = 120.0

    # Limelight .avi -> .mp4 conversion runs on Cart Hub by default so debrief tablets get playable MP4s.
    # Leave disabled on Pit by default; set true only as an opt-in fallback if Cart has no FFmpeg.
    ffmpeg_enabled: bool = False
    ffmpeg_executable: str = "ffmpeg"
    video_encoder: str = "auto"
    advantagescope_exe: str | None = None
    doglog_studio_exe: str | None = None
    scan_system_drives: bool = True
    extra_shuttle_watch_dirs: list[str] = Field(default_factory=list)
    log_dir: str | None = None
    dashboard_dist_dir: str | None = None
    install_root: str = r"C:\Team118"

    update_check_enabled: bool = True
    update_repo: str = "lukalyc/mars"
    update_check_interval_seconds: float = 1800.0
    github_token_file: str | None = None

    tba_api_key: str = ""
    tba_base_url: str = "https://www.thebluealliance.com/api/v3"
    tba_enabled: bool = False
    tba_poll_interval_seconds: float = 300.0
    active_event_code: str | None = None
    active_event_year: int | None = None

    @property
    def archive_path(self) -> Path:
        return Path(self.archive_root)

    @property
    def data_root_dir(self) -> Path:
        p = Path(self.data_dir)
        return p.parent if p.name == "pit_agent" else p

    @property
    def ledger_db_path(self) -> Path:
        return Path(self.data_dir) / "pit_state.db"

    def to_public_dict(self) -> dict[str, Any]:
        payload = self.model_dump()
        payload.pop("pairing_token", None)
        payload.pop("release_signing_public_key", None)
        payload.pop("tba_api_key", None)
        payload["tba_configured"] = bool(self.tba_api_key.strip())
        return payload


def load_pit_config(path: Path | None = None) -> PitConfig:
    if path is None:
        return PitConfig()
    return PitConfig.model_validate(load_yaml_dict(path))


def save_pit_config(path: Path, config: PitConfig) -> None:
    save_yaml_dict(path, config.model_dump())
