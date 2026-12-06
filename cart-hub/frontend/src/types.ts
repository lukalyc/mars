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

export interface ActiveMatchSession {
  mode: "idle" | "provisional" | "active";
  bundle_id: string | null;
  event_code: string;
  season_year: number;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  display_name: string;
  started_at: string | null;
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
  disk_shuttle_free_gb: number | null;
  disk_shuttle_total_gb: number | null;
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
