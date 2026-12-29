import type { PortalFileEntry, PortalMatchSummary } from "../types";

export type ActiveTab = "telemetry" | "field_video" | "limelight" | "files";

export const PLAYABLE_VIDEO_EXTENSIONS = [".mp4", ".mov", ".webm", ".m4v"] as const;
export const DS_LOG_AUTO_LOAD_MAX_BYTES = 40 * 1024 * 1024;

const VALID_TABS: ReadonlySet<string> = new Set<ActiveTab>([
  "telemetry",
  "field_video",
  "limelight",
  "files",
]);

const DECIMAL_RE = /^[+-]?(?:\d+\.?\d*|\.\d+)$/;

export interface PortalUrlParams {
  event?: string;
  match?: string;
  tab?: ActiveTab;
  split?: boolean;
  cam?: string;
  t?: number;
  offset?: number;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let v = bytes;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`;
}

export function isWpilogPath(path: string): boolean {
  const lower = path.toLowerCase();
  return lower.endsWith(".wpilog") || lower.endsWith(".wpilogxz");
}

export function isDsWpilogFile(file: PortalFileEntry): boolean {
  if (!isWpilogPath(file.relative_path)) return false;
  if (file.category === "ds_log") return true;
  const relLower = file.relative_path.toLowerCase();
  return relLower.startsWith("ds/") || relLower.startsWith("driverstation/");
}

export function getRobotWpilogFiles(match: PortalMatchSummary | null): PortalFileEntry[] {
  if (!match) return [];
  return match.files.filter((f) => isWpilogPath(f.relative_path) && !isDsWpilogFile(f));
}

export function getDsWpilogFiles(match: PortalMatchSummary | null): PortalFileEntry[] {
  if (!match) return [];
  return match.files
    .filter((f) => isDsWpilogFile(f))
    .sort((a, b) => {
      const sa = Number.isFinite(a.size_bytes) && a.size_bytes > 0 ? a.size_bytes : 0;
      const sb = Number.isFinite(b.size_bytes) && b.size_bytes > 0 ? b.size_bytes : 0;
      if (sa !== sb) return sb - sa;
      const aXz = a.relative_path.toLowerCase().endsWith(".wpilogxz") ? 1 : 0;
      const bXz = b.relative_path.toLowerCase().endsWith(".wpilogxz") ? 1 : 0;
      if (aXz !== bXz) return aXz - bXz;
      return a.relative_path < b.relative_path ? -1 : a.relative_path > b.relative_path ? 1 : 0;
    });
}

export function getWpilogFiles(match: PortalMatchSummary | null): PortalFileEntry[] {
  if (!match) return [];
  return [...getRobotWpilogFiles(match), ...getDsWpilogFiles(match)];
}

export function isPlayableVideoFile(file: PortalFileEntry): boolean {
  const lower = file.original_filename.toLowerCase();
  return PLAYABLE_VIDEO_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

export function extractSeasonYear(eventDir?: string | null): number | null {
  if (eventDir) {
    const m = /^(\d{4})_/.exec(eventDir);
    if (m) return Number(m[1]);
  }
  return null;
}

export function formatMatchDisplayLabel(match: PortalMatchSummary): string {
  const seasonYear = extractSeasonYear(match.event_dir);
  if (seasonYear !== null && seasonYear < 2023) {
    return match.display_name;
  }
  if (
    match.match_type === "E" &&
    match.match_number !== null &&
    match.match_number !== undefined
  ) {
    if (match.match_number >= 14 && match.match_number <= 16) {
      return `F${match.match_number - 13}`;
    }
  }
  const m = /^E(1[4-6])$/i.exec(match.display_name.trim());
  if (m) return `F${Number(m[1]) - 13}`;
  return match.display_name;
}

export function encodeLogPathUrl(fullPath: string): string {
  return `/api/logs/${fullPath.split("/").map(encodeURIComponent).join("/")}`;
}

export function encodeMediaPathUrl(match: PortalMatchSummary | null, relPath: string): string {
  if (!match) return "";
  return `/api/media/${[match.event_dir, match.match_dir, ...relPath.split("/")]
    .map(encodeURIComponent)
    .join("/")}`;
}

export function encodeLogDownloadPathUrl(
  match: PortalMatchSummary | null,
  relPath: string
): string {
  if (!match) return "";
  return `/api/logs/${[match.event_dir, match.match_dir, ...relPath.split("/")]
    .map(encodeURIComponent)
    .join("/")}`;
}

export function roundOffsetSec(value: number): number {
  const rounded = Math.round(value * 100) / 100;
  return Object.is(rounded, -0) ? 0 : rounded;
}

export function isAbortError(err: unknown): boolean {
  return (
    (typeof DOMException !== "undefined" &&
      err instanceof DOMException &&
      err.name === "AbortError") ||
    (err instanceof Error && err.name === "AbortError")
  );
}

export function getPlayableMatchVideos(match: PortalMatchSummary | null): {
  field: PortalFileEntry[];
  limelight: PortalFileEntry[];
  all: PortalFileEntry[];
} {
  if (!match) {
    return { field: [], limelight: [], all: [] };
  }
  const field = match.files.filter(
    (f) => f.category === "field_video" && isPlayableVideoFile(f)
  );
  const limelight = match.files.filter(
    (f) => f.category === "limelight_video" && isPlayableVideoFile(f)
  );
  return { field, limelight, all: [...field, ...limelight] };
}

export function resolveSyncedCamera(
  match: PortalMatchSummary | null,
  preferredPath?: string | null
): PortalFileEntry | null {
  const { field, limelight, all } = getPlayableMatchVideos(match);
  if (preferredPath) {
    const matched = all.find((v) => v.relative_path === preferredPath);
    if (matched) return matched;
  }
  return field[0] ?? limelight[0] ?? null;
}

export function parsePortalUrlParams(search: string): PortalUrlParams {
  const sp = new URLSearchParams(search);
  const out: PortalUrlParams = {};

  const event = sp.get("event")?.trim();
  if (event) out.event = event;

  const match = sp.get("match")?.trim();
  if (match) out.match = match;

  const tab = sp.get("tab")?.trim().toLowerCase();
  if (tab && VALID_TABS.has(tab)) {
    out.tab = tab as ActiveTab;
  }

  const splitRaw = sp.get("split")?.trim().toLowerCase();
  if (splitRaw === "1" || splitRaw === "true") {
    out.split = true;
  } else if (splitRaw === "0" || splitRaw === "false") {
    out.split = false;
  }

  const cam = sp.get("cam")?.trim();
  if (cam) out.cam = cam;

  const tRaw = sp.get("t")?.trim();
  if (tRaw && DECIMAL_RE.test(tRaw)) {
    const tVal = Number(tRaw);
    if (Number.isFinite(tVal) && tVal >= 0) {
      out.t = Object.is(tVal, -0) ? 0 : tVal;
    }
  }

  const offsetRaw = sp.get("offset")?.trim();
  if (offsetRaw && DECIMAL_RE.test(offsetRaw)) {
    const offsetVal = Number(offsetRaw);
    if (Number.isFinite(offsetVal)) {
      out.offset = Object.is(offsetVal, -0) ? 0 : offsetVal;
    }
  }

  return out;
}

export function buildPortalShareUrl(
  originAndPath: string,
  params: PortalUrlParams,
  defaultOffset = 0
): string {
  const sp = new URLSearchParams();

  const event = params.event?.trim();
  if (event) sp.set("event", event);

  const match = params.match?.trim();
  if (match) sp.set("match", match);

  if (params.tab && params.tab !== "telemetry") {
    sp.set("tab", params.tab);
  }

  if (params.split === true) {
    sp.set("split", "1");
  }

  const cam = params.cam?.trim();
  if (cam) sp.set("cam", cam);

  if (typeof params.t === "number" && Number.isFinite(params.t)) {
    const tRounded = Math.round(params.t * 10) / 10;
    if (tRounded > 0) {
      sp.set("t", String(tRounded));
    }
  }

  if (params.offset !== undefined && Number.isFinite(params.offset)) {
    const offsetRounded = roundOffsetSec(params.offset);
    const defaultRounded = Number.isFinite(defaultOffset) ? roundOffsetSec(defaultOffset) : 0;
    if (offsetRounded !== defaultRounded) {
      sp.set("offset", String(offsetRounded));
    }
  }

  const qs = sp.toString();
  return qs ? `${originAndPath}?${qs}` : originAndPath;
}

export function findMatchByParam(
  matches: PortalMatchSummary[],
  matchParam: string
): PortalMatchSummary | null {
  const target = matchParam.trim().toLowerCase();
  if (!target) return null;

  return (
    matches.find((m) => m.bundle_id.toLowerCase() === target) ??
    matches.find((m) => m.match_dir.toLowerCase() === target) ??
    matches.find((m) => m.display_name.toLowerCase() === target) ??
    matches.find((m) => formatMatchDisplayLabel(m).toLowerCase() === target) ??
    null
  );
}
