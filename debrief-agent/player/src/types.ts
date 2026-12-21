export interface DebriefHealth {
  status: string;
  service: string;
  version: string;
  device_id: string;
  label: string;
  unit_number: number;
  link_state: string;
  cart_active_event: string | null;
  archive_root: string;
  disk_free_bytes: number | null;
  disk_total_bytes: number | null;
  evicted_count: number;
  last_error: string | null;
}

export interface DebriefEventItem {
  event_dir: string;
  event_code: string;
  season_year: number;
  match_count: number;
  video_count: number;
  total_bytes: number;
  latest_match_at: string;
}

export interface DebriefEventsResponse {
  archive_root: string;
  active_event_dir: string | null;
  events: DebriefEventItem[];
}

export interface VideoSourceEntry {
  relative_path: string;
  filename: string;
  source_group: "field" | "limelight" | "other";
  source_label: string;
  size_bytes: number;
  playable: boolean;
  is_avi_only: boolean;
  url: string;
  camera_view?: string | null;
  title_card_seconds?: number | null;
  duration_seconds?: number | null;
}

export interface DebriefMatchItem {
  bundle_id: string;
  event_dir: string;
  event_code: string;
  season_year: number;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  display_name: string;
  created_at: string;
  updated_at: string;
  has_robot_logs: boolean;
  video_count: number;
  videos: VideoSourceEntry[];
}

export interface DebriefMatchesResponse {
  event_dir: string;
  sort: "newest" | "match";
  matches: DebriefMatchItem[];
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
