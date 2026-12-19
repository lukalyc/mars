import type {
  DebriefEventsResponse,
  DebriefHealth,
  DebriefMatchesResponse,
} from "./types";

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // ignore non-json body
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export function getHealth(): Promise<DebriefHealth> {
  return fetchJson<DebriefHealth>("/api/health");
}

export function getEvents(): Promise<DebriefEventsResponse> {
  return fetchJson<DebriefEventsResponse>("/api/events");
}

export function getEventMatches(
  eventDir: string,
  sort: "newest" | "match" = "newest"
): Promise<DebriefMatchesResponse> {
  return fetchJson<DebriefMatchesResponse>(
    `/api/events/${encodeURIComponent(eventDir)}/matches?sort=${encodeURIComponent(sort)}`
  );
}

export function triggerSync(): Promise<{
  pulled: number;
  link_state: string;
  last_error: string | null;
}> {
  return fetchJson("/api/sync", { method: "POST" });
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 MB";
  const gb = bytes / (1024 * 1024 * 1024);
  if (gb >= 1) return `${gb.toFixed(1)} GB`;
  const mb = Math.max(0.1, bytes / (1024 * 1024));
  return `${mb.toFixed(mb >= 10 ? 0 : 1)} MB`;
}

export function formatTimeTenths(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00.0";
  const clamped = Math.max(0, seconds);
  const mins = Math.floor(clamped / 60);
  const secs = Math.floor(clamped % 60);
  const tenths = Math.floor((clamped - Math.floor(clamped)) * 10 + 1e-6);
  const secStr = secs < 10 ? `0${secs}` : `${secs}`;
  return `${mins}:${secStr}.${Math.min(9, Math.max(0, tenths))}`;
}

export function formatTimeWhole(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const whole = Math.round(Math.max(0, seconds));
  const mins = Math.floor(whole / 60);
  const secs = whole % 60;
  return `${mins}:${secs < 10 ? "0" : ""}${secs}`;
}
