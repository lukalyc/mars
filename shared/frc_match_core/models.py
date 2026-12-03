"""Pydantic v2 models for canonical match bundles, manifests, and Shuttle markers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

FileCategory = Literal[
    "robot_log",
    "hoot_log",
    "ds_log",
    "limelight_video",
    "limelight_manifest",
    "limelight_bootlog",
    "field_video",
    "other",
]

SyncStatus = Literal["pending", "in_progress", "complete", "failed"]


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


class BundleFileEntry(BaseModel):
    """Metadata and integrity hash for a single file stored inside a match bundle."""

    relative_path: str
    category: FileCategory
    source_device: str
    original_filename: str
    size_bytes: int
    sha256: str
    ingested_at: datetime = Field(default_factory=utc_now)


class SyncState(BaseModel):
    """High-level synchronization state across storage tiers."""

    cart_nvme: SyncStatus = "pending"
    debrief_devices: SyncStatus = "pending"
    shuttle_ssd: SyncStatus = "pending"
    pit_pc: SyncStatus = "pending"
    google_drive: SyncStatus = "pending"


class MatchManifest(BaseModel):
    """Single source of truth describing a match bundle on disk or in cloud storage."""

    schema_version: int = 1
    bundle_id: str
    event_code: str
    season_year: int
    match_type: Literal["P", "Q", "E"] | None = None
    match_number: int | None = None
    display_name: str
    event_dir: str
    match_dir: str
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    files: list[BundleFileEntry] = Field(default_factory=list)
    sync_state: SyncState = Field(default_factory=SyncState)


class ShuttleMarker(BaseModel):
    """Marker file `.frc-shuttle.json` placed at the root of an FRC_SHUTTLE drive."""

    schema_version: int = 1
    label: str = "FRC_SHUTTLE"
    team_number: int = 118
    shuttle_id: str


class SyncRecord(BaseModel):
    """Per-file per-target sync status record."""

    bundle_id: str
    relative_path: str
    target: str
    sha256: str
    status: SyncStatus
    attempts: int = 0
    last_error: str | None = None
    updated_at: datetime = Field(default_factory=utc_now)
