import type { MatchManifest, PitLiveStatus } from "./types";

const MB = 1024 * 1024;

function makeLocalTimeIso(hour: number, minute: number): string {
  return new Date(2026, 2, 14, hour, minute, 0).toISOString();
}

export const DEMO_PIT_STATUS: PitLiveStatus = {
  team_number: 118,
  cart_connected: true,
  cart_url: "http://10.1.18.250:8080",
  cart_syncing: false,
  cart_detail: "Connected to Cart Hub at 10.1.18.250 · Last synced 2:34 PM (+6 verified files)",
  shuttle_connected: true,
  shuttle_mount: "E:\\FRC_SHUTTLE",
  shuttle_syncing: false,
  shuttle_safe_to_remove: true,
  shuttle_detail: "All sneakernet match bundles verified on Pit NVMe. Return USB drive to robot cart.",
  ffmpeg_available: true,
  ffmpeg_active_file: "Q42_back.avi",
  ffmpeg_pending_count: 1,
  rclone_available: true,
  upload_active_file: "P15_field.mp4",
  upload_pending_count: 1,
  upload_failed_count: 0,
  upload_last_error: null,
  matches_total: 14,
  archive_root: "C:\\FRC_MatchData",
};

export const DEMO_PIT_MATCHES: MatchManifest[] = [
  {
    bundle_id: "2026_TXMAN_Q42",
    event_code: "TXMAN",
    season_year: 2026,
    display_name: "Q42",
    event_dir: "2026_TXMAN",
    updated_at: makeLocalTimeIso(14, 34),
    sync_state: { cart_nvme: "complete", shuttle_ssd: "complete", pit_pc: "complete", google_drive: "complete" },
    files: [
      { relative_path: "robot/Q42.wpilog", category: "robot_log", original_filename: "Q42.wpilog", size_bytes: Math.round(44.2 * MB) },
      { relative_path: "robot/Q42.hoot", category: "hoot_log", original_filename: "Q42.hoot", size_bytes: Math.round(28.4 * MB) },
      { relative_path: "ds/Q42.dslog", category: "ds_log", original_filename: "Q42.dslog", size_bytes: Math.round(2.1 * MB) },
      { relative_path: "ds/Q42.dsevents", category: "ds_log", original_filename: "Q42.dsevents", size_bytes: Math.round(2.1 * MB) },
      { relative_path: "ll/front.mp4", category: "limelight_video", source_device: "Limelight Front", original_filename: "front.mp4", size_bytes: 142 * MB },
      { relative_path: "ll/back.mp4", category: "limelight_video", source_device: "Limelight Back", original_filename: "back.mp4", size_bytes: 144 * MB },
      { relative_path: "video/Q42_field.mp4", category: "field_video", original_filename: "Q42_field.mp4", size_bytes: 412 * MB },
    ],
  },
  {
    bundle_id: "2026_TXMAN_Q38",
    event_code: "TXMAN",
    season_year: 2026,
    display_name: "Q38",
    event_dir: "2026_TXMAN",
    updated_at: makeLocalTimeIso(13, 48),
    sync_state: { cart_nvme: "complete", shuttle_ssd: "complete", pit_pc: "complete", google_drive: "complete" },
    files: [
      { relative_path: "robot/Q38.wpilog", category: "robot_log", original_filename: "Q38.wpilog", size_bytes: Math.round(41.5 * MB) },
      { relative_path: "robot/Q38.hoot", category: "hoot_log", original_filename: "Q38.hoot", size_bytes: Math.round(26.1 * MB) },
      { relative_path: "ll/front.mp4", category: "limelight_video", source_device: "Limelight Front", original_filename: "front.mp4", size_bytes: 138 * MB },
      { relative_path: "ll/back.mp4", category: "limelight_video", source_device: "Limelight Back", original_filename: "back.mp4", size_bytes: 135 * MB },
      { relative_path: "video/Q38_field.mp4", category: "field_video", original_filename: "Q38_field.mp4", size_bytes: 386 * MB },
    ],
  },
  {
    bundle_id: "2026_TXMAN_Q31",
    event_code: "TXMAN",
    season_year: 2026,
    display_name: "Q31",
    event_dir: "2026_TXMAN",
    updated_at: makeLocalTimeIso(12, 52),
    sync_state: { cart_nvme: "complete", shuttle_ssd: "complete", pit_pc: "complete", google_drive: "complete" },
    files: [
      { relative_path: "robot/Q31.wpilog", category: "robot_log", original_filename: "Q31.wpilog", size_bytes: Math.round(42.0 * MB) },
      { relative_path: "robot/Q31.hoot", category: "hoot_log", original_filename: "Q31.hoot", size_bytes: Math.round(25.8 * MB) },
      { relative_path: "ll/front.mp4", category: "limelight_video", source_device: "Limelight Front", original_filename: "front.mp4", size_bytes: 140 * MB },
      { relative_path: "ll/back.mp4", category: "limelight_video", source_device: "Limelight Back", original_filename: "back.mp4", size_bytes: 141 * MB },
      { relative_path: "video/Q31_field.mp4", category: "field_video", original_filename: "Q31_field.mp4", size_bytes: 401 * MB },
    ],
  },
  {
    bundle_id: "2026_TXMAN_Q24",
    event_code: "TXMAN",
    season_year: 2026,
    display_name: "Q24",
    event_dir: "2026_TXMAN",
    updated_at: makeLocalTimeIso(11, 20),
    sync_state: { cart_nvme: "complete", shuttle_ssd: "complete", pit_pc: "complete", google_drive: "complete" },
    files: [
      { relative_path: "robot/Q24a.wpilog", category: "robot_log", original_filename: "Q24a.wpilog", size_bytes: Math.round(21.0 * MB) },
      { relative_path: "robot/Q24b.wpilog", category: "robot_log", original_filename: "Q24b.wpilog", size_bytes: Math.round(19.2 * MB) },
      { relative_path: "robot/Q24.hoot", category: "hoot_log", original_filename: "Q24.hoot", size_bytes: Math.round(24.0 * MB) },
      { relative_path: "ll/front.mp4", category: "limelight_video", source_device: "Limelight Front", original_filename: "front.mp4", size_bytes: 139 * MB },
      { relative_path: "video/Q24_field.mp4", category: "field_video", original_filename: "Q24_field.mp4", size_bytes: 365 * MB },
    ],
  },
  {
    bundle_id: "2026_TXMAN_Q12",
    event_code: "TXMAN",
    season_year: 2026,
    display_name: "Q12",
    event_dir: "2026_TXMAN",
    updated_at: makeLocalTimeIso(10, 5),
    sync_state: { cart_nvme: "complete", shuttle_ssd: "complete", pit_pc: "complete", google_drive: "complete" },
    files: [
      { relative_path: "robot/Q12.wpilog", category: "robot_log", original_filename: "Q12.wpilog", size_bytes: Math.round(39.4 * MB) },
      { relative_path: "ll/front.mp4", category: "limelight_video", source_device: "Limelight Front", original_filename: "front.mp4", size_bytes: 132 * MB },
      { relative_path: "ll/back.mp4", category: "limelight_video", source_device: "Limelight Back", original_filename: "back.mp4", size_bytes: 136 * MB },
      { relative_path: "video/Q12_field.mp4", category: "field_video", original_filename: "Q12_field.mp4", size_bytes: 390 * MB },
    ],
  },
  {
    bundle_id: "2026_TXMAN_P15",
    event_code: "TXMAN",
    season_year: 2026,
    display_name: "P15",
    event_dir: "2026_TXMAN",
    updated_at: makeLocalTimeIso(9, 14),
    sync_state: { cart_nvme: "complete", shuttle_ssd: "complete", pit_pc: "complete", google_drive: "pending" },
    files: [
      { relative_path: "video/P15_field.mp4", category: "field_video", original_filename: "P15_field.mp4", size_bytes: 285 * MB },
    ],
  },
];
