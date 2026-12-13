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
  app_version?: string;
  latest_version?: string | null;
  pit_update_available?: boolean;
  cart_version?: string | null;
  cart_update_available?: boolean;
  update_state?: UpdateWorkflowState;
  update_detail?: string;
  update_error?: string | null;
  update_dismissed?: boolean;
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
}

export interface BundleFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
  source_device?: string;
}

export interface MatchManifest {
  bundle_id: string;
  event_code: string;
  season_year: number;
  display_name: string;
  event_dir: string;
  updated_at: string;
  files: BundleFileEntry[];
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
