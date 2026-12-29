export type CardStatus = "idle" | "transferring" | "attention" | "complete" | "error";
export type DeviceStatus =
  | "idle"
  | "connecting"
  | "flushing"
  | "transferring"
  | "complete"
  | "attention"
  | "error";
export type ShuttleState =
  | "disconnected"
  | "syncing"
  | "synced"
  | "ejecting"
  | "safe_to_pull"
  | "error";

export interface DeviceTransferState {
  id: string;
  name: string;
  kind: "roborio" | "limelight" | "media" | "shuttle";
  status: DeviceStatus;
  connected: boolean;
  detail: string;
  current_file: string | null;
  progress_pct: number;
  speed_mbps: number;
  eta_seconds: number | null;
  bytes_done: number;
  bytes_total: number;
  files_completed: number;
  error: string | null;
  extra: Record<string, unknown>;
}

export type SortConfidence = "verified" | "auto" | "needs_review";
export type BundleKind = "match" | "test" | "pending" | "staged" | "unsorted";
export type DriveApprovalState = "auto" | "pending_review" | "approved" | "local_only";

export type StagedGroupKind =
  | "fms_match"
  | "non_fms_run"
  | "media_only"
  | "ds_only"
  | "unstamped_clips";

export interface StagedFileItem {
  relative_path: string;
  original_filename: string;
  category: BundleFileEntry["category"];
  source_device: string;
  size_bytes: number;
  captured_at: string | null;
  ingested_at: string | null;
  fms_match_label: string | null;
  fms_event_code: string | null;
  wpilog_was_enabled: boolean | null;
  wpilog_enabled_seconds: number | null;
  wpilog_had_auto: boolean | null;
  wpilog_had_teleop: boolean | null;
  sort_reason: string | null;
  fms_replay_number?: number | null;
  wpilog_segment?: number | null;
  has_disabled_fms?: boolean | null;
  wpilog_duration_seconds?: number | null;
  suggested_match_label?: string | null;
}

export interface RecentMatchFileRef {
  bundle_id: string;
  bundle_display_name: string;
  relative_path: string;
  original_filename: string;
  category: BundleFileEntry["category"];
  ingested_at: string;
}

export interface StagedRunGroup {
  group_id: string;
  group_kind: StagedGroupKind;
  title: string;
  reason: string;
  suggested_match_label: string | null;
  matches_active: boolean;
  is_mismatch: boolean;
  timestamp_utc: string | null;
  was_enabled: boolean | null;
  enabled_seconds: number | null;
  had_auto: boolean | null;
  had_teleop: boolean | null;
  total_bytes: number;
  files: StagedFileItem[];
  recent_active_files: RecentMatchFileRef[];
  replay_number?: number | null;
}

export interface TbaEventSummary {
  event_key: string;
  event_code: string;
  name: string;
  short_name: string | null;
  year: number;
  start_date: string;
  end_date: string;
  timezone: string | null;
}

export interface TbaScheduledMatch {
  match_key: string;
  match_type: "P" | "Q" | "E";
  match_number: number;
  match_label: string;
  display_label: string;
  alliance: "red" | "blue" | null;
  scheduled_time: string | null;
  predicted_time: string | null;
  actual_time: string | null;
  played: boolean;
}

export interface EventScheduleSnapshot {
  schema_version: number;
  team_number: number;
  season_year: number;
  active_event_code: string;
  active_event_key: string | null;
  active_event_name: string | null;
  active_event_source: "default" | "tba_auto" | "fms_auto" | "manual";
  events: TbaEventSummary[];
  matches: TbaScheduledMatch[];
  fetched_at: string | null;
  pushed_to_cart_at: string | null;
  tba_configured: boolean;
  last_error: string | null;
}

export interface RecentArrival {
  id: string;
  bundle_id: string;
  bundle_display_name: string;
  event_code: string;
  relative_path: string;
  filename: string;
  category: BundleFileEntry["category"];
  sort_confidence: SortConfidence;
  sort_reason: string | null;
  suggested_match_label: string | null;
  captured_at: string | null;
  arrived_at: string;
}

export interface ActiveMatchSession {
  mode: "idle" | "provisional" | "active";
  bundle_id: string | null;
  event_code: string;
  season_year: number;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  display_name: string;
  started_at: string | null;
  manual_override?: boolean;
  source?: "manual" | "ds_fms" | "provisional" | "idle";
  replay_number?: number | null;
}

export interface DebriefDeviceState {
  device_id: string;
  label: string;
  ip: string | null;
  status: "idle" | "syncing" | "ready" | "error" | "unplugged";
  connected: boolean;
  ready_to_unplug: boolean;
  synced_bundle_id: string | null;
  synced_display_name: string | null;
  progress_pct: number;
  files_synced: number;
  detail: string;
  last_seen_at: string;
  disk_free_bytes?: number | null;
  disk_total_bytes?: number | null;
  evicted_count?: number;
  agent_version?: string | null;
}

export type UpdateWorkflowState =
  | "idle"
  | "checking"
  | "available"
  | "requested"
  | "downloading"
  | "transferring"
  | "installing"
  | "restarting"
  | "up_to_date"
  | "error";

export interface CartLiveStatus {
  team_number: number;
  event_code: string;
  active_event_source?: "pit" | "cart" | "default";
  active_event_name?: string | null;
  schedule_synced_at?: string | null;
  schedule_status?: "fresh" | "stale" | "missing";
  schedule_match_count?: number;
  needs_review_count?: number;
  test_run_count?: number;
  staged_file_count?: number;
  unsorted_file_count?: number;
  staged_runs?: StagedRunGroup[];
  recent_arrivals?: RecentArrival[];
  session: ActiveMatchSession;
  robot_card_status: CardStatus;
  robot_safe_to_power_off: boolean;
  robot_devices: DeviceTransferState[];
  media_card_status: CardStatus;
  media_safe_to_unplug: boolean;
  media_device: DeviceTransferState;
  shuttle_state: ShuttleState;
  shuttle_device: DeviceTransferState;
  shuttle_mirrored_matches: number;
  pit_connected: boolean;
  pit_status_text: string;
  pit_last_sync_at: string | null;
  unsynced_pit_bundles: number;
  ds_connected: boolean;
  ds_ip: string | null;
  ds_logs_ingested: number;
  ds_status?: "idle" | "syncing" | "ready" | "error" | "disconnected";
  ds_pending_files?: number;
  ds_latest_fms_match?: string | null;
  ds_batch_in_progress?: boolean;
  debrief_devices: DebriefDeviceState[];
  debrief_any_ready: boolean;
  debrief_ready_labels: string[];
  ffmpeg_available?: boolean;
  ffmpeg_active_file?: string | null;
  ffmpeg_pending_count?: number;
  ffmpeg_pending_bundles?: string[];
  ffmpeg_last_error?: string | null;
  match_count: number;
  disk_cart_free_gb: number;
  disk_cart_total_gb: number;
  disk_cart_low?: boolean;
  disk_shuttle_free_gb: number | null;
  disk_shuttle_total_gb: number | null;
  disk_shuttle_low?: boolean;
  audio_chimes: boolean;
  app_version?: string;
  install_managed?: boolean;
  update_state?: UpdateWorkflowState;
  update_available_version?: string | null;
  update_release_notes?: string;
  update_asset_size_mb?: number | null;
  update_detail?: string;
  update_error?: string | null;
  update_dismissed?: boolean;
  update_progress_pct?: number | null;
  updated_at: string;
}

export interface BundleFileEntry {
  relative_path: string;
  category:
    | "robot_log"
    | "hoot_log"
    | "ds_log"
    | "limelight_video"
    | "limelight_manifest"
    | "limelight_bootlog"
    | "field_video"
    | "other";
  source_device: string;
  original_filename: string;
  size_bytes: number;
  sha256: string;
  ingested_at: string;
  captured_at?: string | null;
  sort_confidence?: SortConfidence;
  sort_reason?: string | null;
  suggested_match_label?: string | null;
  suggested_event_code?: string | null;
  camera_view?: string | null;
  title_card_seconds?: number | null;
  duration_seconds?: number | null;
  wpilog_was_enabled?: boolean | null;
  wpilog_enabled_seconds?: number | null;
  wpilog_had_auto?: boolean | null;
  wpilog_had_teleop?: boolean | null;
  fms_match_label?: string | null;
  fms_event_code?: string | null;
  fms_replay_number?: number | null;
  wpilog_segment?: number | null;
  has_disabled_fms?: boolean | null;
  wpilog_duration_seconds?: number | null;
}

export interface MatchManifest {
  bundle_id: string;
  event_code: string;
  season_year: number;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  display_name: string;
  event_dir: string;
  match_dir: string;
  created_at: string;
  updated_at: string;
  files: BundleFileEntry[];
  bundle_kind?: BundleKind;
  drive_approval?: DriveApprovalState;
  match_started_at?: string | null;
  match_ended_at?: string | null;
  custom_label?: string | null;
  sync_state: {
    cart_nvme: string;
    shuttle_ssd: string;
    debrief_devices?: string;
    pit_pc: string;
    google_drive: string;
  };
}

export interface RemoteLogFile {
  filename: string;
  remote_path: string;
  size_bytes: number;
  mtime_epoch: number;
  log_kind?: "wpilog" | "hoot";
  is_fms: boolean;
  is_stub: boolean;
  event_code: string | null;
  match_id: string | null;
  on_cart: boolean;
}

export interface MediaClipItem {
  clip_id: string;
  adapter_name: string;
  device_id: string;
  device_label: string;
  filename: string;
  size_bytes: number;
  mtime_epoch: number;
  on_cart: boolean;
}

export interface LimelightConfig {
  name: string;
  host: string;
  port: number;
}

export interface CartConfig {
  team_number: number;
  default_event_code: string;
  cart_robot_ip: string;
  roborio_host: string;
  roborio_port: number;
  limelights: LimelightConfig[];
  auto_pull_fms_logs: boolean;
  auto_pull_non_fms_logs: boolean;
  auto_pull_hoot_logs: boolean;
  auto_pull_limelights: boolean;
  auto_pull_media: boolean;
  audio_chimes: boolean;
  ffmpeg_enabled: boolean;
}

export interface DiagnosticsSnapshot {
  hostname: string;
  roborio_reachable: boolean;
  limelights: Record<string, boolean>;
  adb_installed: boolean;
  adb_devices: string[];
  ifuse_installed: boolean;
  ffmpeg_installed?: boolean;
  ffmpeg_path?: string | null;
  shuttle_mount: string | null;
}
