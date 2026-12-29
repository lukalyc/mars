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
SortConfidence = Literal["verified", "auto", "needs_review"]
BundleKind = Literal["match", "test", "pending", "staged", "unsorted"]
DriveApprovalState = Literal["auto", "pending_review", "approved", "local_only"]
EditOpType = Literal[
    "move_file",
    "reassign_bundle",
    "delete_bundle",
    "delete_file",
    "set_drive_approval",
]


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
    captured_at: datetime | None = None
    sort_confidence: SortConfidence = "verified"
    sort_reason: str | None = None
    suggested_match_label: str | None = None
    suggested_event_code: str | None = None
    wpilog_was_enabled: bool | None = None
    wpilog_enabled_seconds: float | None = None
    wpilog_had_auto: bool | None = None
    wpilog_had_teleop: bool | None = None
    fms_match_label: str | None = None
    fms_event_code: str | None = None
    camera_view: str | None = None
    title_card_seconds: float | None = None
    duration_seconds: float | None = None
    fms_replay_number: int | None = None
    wpilog_segment: int | None = None
    has_disabled_fms: bool | None = None
    wpilog_duration_seconds: float | None = None


class ActiveEventState(BaseModel):
    """Authoritative Active Event configured on the Pit PC and synced to Cart."""

    schema_version: int = 1
    event_code: str
    season_year: int = Field(default_factory=lambda: datetime.now(timezone.utc).year)
    updated_at: datetime = Field(default_factory=utc_now)
    source: Literal["pit", "cart", "default"] = "default"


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
    bundle_kind: BundleKind = "match"
    drive_approval: DriveApprovalState = "auto"
    match_started_at: datetime | None = None
    match_ended_at: datetime | None = None
    custom_label: str | None = None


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


class BundleEditOp(BaseModel):
    """Idempotent edit operation replicated between Cart Hub and Pit Agent."""

    op_id: str
    origin: Literal["cart", "pit"]
    created_at: datetime = Field(default_factory=utc_now)
    op_type: EditOpType
    src_bundle_id: str
    src_relative_path: str | None = None
    file_sha256: str | None = None
    target_bundle_id: str | None = None
    target_event_code: str | None = None
    target_season_year: int | None = None
    target_match_type: Literal["P", "Q", "E"] | None = None
    target_match_number: int | None = None
    target_display_name: str | None = None
    target_event_dir: str | None = None
    target_match_dir: str | None = None
    target_bundle_kind: BundleKind | None = None
    drive_approval: DriveApprovalState | None = None
    custom_label: str | None = None


def compute_drive_approval(manifest: MatchManifest) -> DriveApprovalState:
    """Compute the Drive upload approval state for a bundle manifest."""
    if manifest.bundle_kind == "unsorted" or manifest.event_code == "_UNSORTED":
        return "local_only"
    if manifest.bundle_kind == "staged" or manifest.event_code == "_STAGING":
        return "pending_review"
    has_review = any(f.sort_confidence == "needs_review" for f in manifest.files)
    if manifest.drive_approval == "approved" and not has_review:
        return "approved"
    if manifest.bundle_kind == "test":
        return "local_only"
    if manifest.bundle_kind == "pending" or manifest.event_code == "UNMATCHED":
        return "pending_review"
    if has_review:
        return "pending_review"
    return "auto"


def should_upload_to_drive(manifest: MatchManifest) -> bool:
    """Return True if a bundle is cleared for automatic Google Drive upload (Option A)."""
    if not manifest.files:
        return False
    if manifest.bundle_kind in ("staged", "unsorted") or manifest.event_code in (
        "_STAGING",
        "_UNSORTED",
    ):
        return False
    if manifest.drive_approval in ("pending_review", "local_only"):
        return False
    if manifest.event_code == "UNMATCHED" and manifest.drive_approval != "approved":
        return False
    if (
        any(f.sort_confidence == "needs_review" for f in manifest.files)
        and manifest.drive_approval != "approved"
    ):
        return False
    return True
