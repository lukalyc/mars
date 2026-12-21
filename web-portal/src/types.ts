export interface PortalFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
  title_card_seconds?: number;
}

export interface PortalMatchSummary {
  bundle_id: string;
  event_code: string;
  event_dir: string;
  match_dir: string;
  display_name: string;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  updated_at: string;
  files: PortalFileEntry[];
}
