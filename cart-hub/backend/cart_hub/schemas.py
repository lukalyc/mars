"""Pydantic request schemas and validators for the Cart Hub HTTP API."""

from __future__ import annotations

from typing import Literal

from frc_match_core import BundleKind, DriveApprovalState, LimelightConfig, normalize_event_name
from frc_match_core.storage import UnsafePathError, safe_path_segment
from pydantic import BaseModel, Field, field_validator


def _check_event_code(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return normalize_event_name(value)
    except UnsafePathError as exc:
        raise ValueError("Event name must be 1-24 letters, digits, hyphens, or underscores") from exc


class SetMatchRequest(BaseModel):
    match_label: str
    event_code: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class SetEventRequest(BaseModel):
    event_code: str
    season_year: int | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class ReassignBundleRequest(BaseModel):
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    custom_label: str | None = None
    target_bundle_id: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class MoveFileRequest(BaseModel):
    relative_path: str
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    target_bundle_id: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class MoveFilesBatchRequest(BaseModel):
    relative_paths: list[str]
    match_label: str | None = None
    event_code: str | None = None
    bundle_kind: BundleKind | None = None
    target_bundle_id: str | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class AssignStagedRequest(BaseModel):
    relative_paths: list[str]
    target_mode: Literal["active", "match", "test", "unsorted"]
    match_label: str | None = None
    event_code: str | None = None
    switch_active_match: bool = False
    also_move_recent_from_bundle_id: str | None = None
    also_move_recent_paths: list[str] | None = None

    _event_code_ok = field_validator("event_code")(_check_event_code)


class ConfirmBundleRequest(BaseModel):
    drive_approval: DriveApprovalState | None = None


class DownloadPathsRequest(BaseModel):
    remote_paths: list[str]


class TranscodeRequest(BaseModel):
    relative_path: str


class DownloadClipsRequest(BaseModel):
    clip_ids: list[str]


class DebriefHeartbeatRequest(BaseModel):
    device_id: str
    label: str = ""
    status: str = "idle"
    synced_bundle_id: str | None = None
    synced_display_name: str | None = None
    progress_pct: float = 0.0
    files_synced: int = 0
    detail: str = ""
    disk_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    evicted_count: int = 0
    agent_version: str | None = None


class DebriefAckRequest(BaseModel):
    device_id: str
    label: str = ""
    bundle_id: str
    files_synced: int = 0
    detail: str = Field(default="", max_length=500)
    disk_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    evicted_count: int = 0
    agent_version: str | None = None


class DsHeartbeatRequest(BaseModel):
    status: Literal["syncing", "ready", "idle", "error"] = "idle"
    pending_files: int = Field(default=0, ge=0, le=10_000)
    latest_fms_match: str | None = Field(default=None, max_length=64)
    batch_in_progress: bool = False


class ConfigUpdateRequest(BaseModel):
    team_number: int | None = None
    default_event_code: str | None = None
    roborio_host: str | None = None
    roborio_port: int | None = None
    limelights: list[LimelightConfig] | None = None
    auto_pull_fms_logs: bool | None = None
    auto_pull_non_fms_logs: bool | None = None
    auto_pull_hoot_logs: bool | None = None
    auto_pull_limelights: bool | None = None
    auto_pull_media: bool | None = None
    audio_chimes: bool | None = None
    ffmpeg_enabled: bool | None = None
    video_encoder: Literal["auto", "software", "qsv", "mf"] | None = None

    _event_code_ok = field_validator("default_event_code")(_check_event_code)

    @field_validator("limelights")
    @classmethod
    def _limelight_names_ok(cls, value: list[LimelightConfig] | None) -> list[LimelightConfig] | None:
        for ll in value or []:
            try:
                safe_path_segment(ll.name)
            except UnsafePathError as exc:
                raise ValueError(f"Invalid Limelight name: {ll.name!r}") from exc
        return value
