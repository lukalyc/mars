export type SortConfidence = "verified" | "auto" | "needs_review";
export type BundleKind = "match" | "test" | "pending" | "staged" | "unsorted";
export type DriveApprovalState = "auto" | "pending_review" | "approved" | "local_only";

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

export interface PitPublicConfig {
  team_number: number;
  archive_root: string;
  tba_enabled: boolean;
  tba_configured: boolean;
  active_event_code: string | null;
  active_event_year: number | null;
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

export interface PitLiveStatus {
  team_number: number;
  cart_connected: boolean;
  cart_url: string | null;
  cart_syncing: boolean;
  cart_detail: string;
  shuttle_connected: boolean;
  shuttle_mount: string | null;
  shuttle_syncing: boolean;
  shuttle_safe_to_remove: boolean;
  shuttle_detail: string;
  rclone_available: boolean;
  rclone_enabled?: boolean;
  rclone_path?: string | null;
  advantagescope_available?: boolean;
  doglog_studio_available?: boolean;
  upload_active_file: string | null;
  upload_active_pct?: number | null;
  upload_pending_count: number;
  upload_completed_count?: number;
  upload_failed_count: number;
  upload_last_error: string | null;
  // The Pit Agent still ships an opt-in FFmpeg fallback (config `ffmpeg_enabled`,
  // default off; Cart Hub owns transcoding). It has no dashboard UI, so these
  // fields are only here to mirror the /api/status payload.
  ffmpeg_enabled?: boolean;
  ffmpeg_available?: boolean;
  ffmpeg_active_file?: string | null;
  ffmpeg_pending_count?: number;
  matches_total: number;
  archive_root: string;
  disk_pit_free_gb?: number;
  disk_pit_total_gb?: number;
  disk_pit_low?: boolean;
  active_event_code?: string;
  active_event_name?: string | null;
  tba_configured?: boolean;
  tba_fetched_at?: string | null;
  tba_match_count?: number;
  tba_last_error?: string | null;
  needs_review_count?: number;
  local_only_count?: number;
  unsorted_file_count?: number;
  app_version?: string;
  latest_version?: string | null;
  pit_update_available?: boolean;
  cart_version?: string | null;
  cart_update_available?: boolean;
  update_state?: UpdateWorkflowState;
  update_detail?: string;
  update_error?: string | null;
  update_dismissed?: boolean;
  update_progress_pct?: number | null;
}

export interface CartConfigFieldSpec {
  key: string;
  label: string;
  description: string;
  type: "string" | "boolean" | "integer" | "number";
  default: unknown;
  since_version?: string;
  required_if_missing?: boolean;
}

export interface PitUpdateSnapshot {
  pit_version: string;
  pit_install_managed: boolean;
  latest_version: string | null;
  latest_tag: string | null;
  latest_published_at: string | null;
  latest_release_notes: string;
  latest_asset_name: string | null;
  latest_asset_size_mb: number | null;
  latest_sha256: string | null;
  pit_update_available: boolean;
  cart_connected: boolean;
  cart_url: string | null;
  cart_version: string | null;
  cart_install_managed: boolean;
  cart_update_available: boolean;
  cart_update_state: UpdateWorkflowState;
  state: UpdateWorkflowState;
  detail: string;
  error: string | null;
  last_checked_at: string | null;
  dismissed_version: string | null;
  has_github_token: boolean;
  progress_pct?: number | null;
  log_tail?: string[];
  cart_config?: Record<string, unknown>;
  cart_config_schema?: CartConfigFieldSpec[];
  cart_config_overrides?: Record<string, unknown>;
  cart_config_missing_keys?: string[];
}

export interface BundleFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
  source_device?: string;
  captured_at?: string | null;
  sort_confidence?: SortConfidence;
  sort_reason?: string | null;
  suggested_match_label?: string | null;
  suggested_event_code?: string | null;
}

export interface MatchManifest {
  bundle_id: string;
  event_code: string;
  season_year: number;
  match_type?: "P" | "Q" | "E" | null;
  match_number?: number | null;
  display_name: string;
  event_dir: string;
  match_dir?: string;
  updated_at: string;
  files: BundleFileEntry[];
  bundle_kind?: BundleKind;
  drive_approval?: DriveApprovalState;
  custom_label?: string | null;
  sync_state: {
    cart_nvme: string;
    shuttle_ssd: string;
    pit_pc: string;
    google_drive: string;
  };
}

export function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let val = bytes;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val >= 100 || i === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[i]}`;
}

export function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  } catch {
    return iso;
  }
}

export function extractSeasonYear(
  eventDir?: string | null,
  seasonYear?: number | null
): number | null {
  if (typeof seasonYear === "number" && Number.isFinite(seasonYear) && seasonYear > 0) {
    return seasonYear;
  }
  if (eventDir) {
    const m = /^(\d{4})_/.exec(eventDir);
    if (m) return Number(m[1]);
  }
  return null;
}

export function formatMatchDisplayLabel(
  displayName: string,
  seasonYear?: number | null,
  matchType?: string | null,
  matchNumber?: number | null
): string {
  if (seasonYear !== null && seasonYear !== undefined && seasonYear < 2023) {
    return displayName;
  }
  if (matchType === "E" && matchNumber !== null && matchNumber !== undefined) {
    if (matchNumber >= 14 && matchNumber <= 16) return `F${matchNumber - 13}`;
  }
  const m = /^E(1[4-6])$/i.exec(displayName.trim());
  if (m) return `F${Number(m[1]) - 13}`;
  return displayName;
}
