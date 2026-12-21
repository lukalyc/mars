import type { BundleFileEntry } from "./types";

export function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

export function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return iso;
  }
}

export async function readErrorDetail(resp: Response): Promise<string | null> {
  try {
    const body: unknown = await resp.json();
    if (typeof body !== "object" || body === null) return null;
    const detail = (body as { detail?: unknown }).detail;
    return typeof detail === "string" && detail.trim() ? detail.trim() : null;
  } catch {
    return null;
  }
}

let sharedAudioCtx: AudioContext | null = null;

export function playCompletionChime(kind: "media" | "robot" | "debrief"): void {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    if (!sharedAudioCtx || sharedAudioCtx.state === "closed") {
      sharedAudioCtx = new AudioCtx();
    }
    const ctx = sharedAudioCtx;
    if (ctx.state === "suspended") {
      void ctx.resume();
    }
    const notes =
      kind === "media"
        ? [587.33, 880.0]
        : kind === "debrief"
          ? [659.25, 783.99, 1046.5]
          : [523.25, 659.25, 1046.5];
    notes.forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      const start = ctx.currentTime + i * 0.11;
      gain.gain.setValueAtTime(0.001, start);
      gain.gain.exponentialRampToValueAtTime(0.14, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, start + 0.24);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(start);
      osc.stop(start + 0.26);
    });
  } catch {
    // Ignore audio context autoplay blocks
  }
}

/** Sibling `.mp4` path a convertible Limelight `.avi` clip would transcode into. */
export function limelightMp4Sibling(relativePath: string): string | null {
  return /\.avi$/i.test(relativePath) ? relativePath.replace(/\.avi$/i, ".mp4") : null;
}

/** Mirrors the backend convert rule: a Limelight `.avi` clip whose `.mp4` sibling is missing. */
export function needsLimelightConversion(files: BundleFileEntry[]): boolean {
  return files.some((f) => {
    if (f.category !== "limelight_video") return false;
    if (!f.original_filename.toLowerCase().endsWith(".avi")) return false;
    const mp4Path = limelightMp4Sibling(f.relative_path);
    if (mp4Path === null) return false;
    return !files.some((other) => other.relative_path === mp4Path);
  });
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
