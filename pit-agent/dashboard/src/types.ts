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
  ffmpeg_available: boolean;
  ffmpeg_active_file: string | null;
  ffmpeg_pending_count: number;
  rclone_available: boolean;
  upload_active_file: string | null;
  upload_pending_count: number;
  upload_failed_count: number;
  upload_last_error: string | null;
  matches_total: number;
  archive_root: string;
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
