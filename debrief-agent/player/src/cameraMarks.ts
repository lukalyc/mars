/**
 * Where the match starts in each camera's video, in seconds, keyed by relative path.
 *
 * Cameras start recording at different times and share no clock, so the crew marks the start of auto
 * once per camera. Marks are saved in this laptop's browser profile.
 */
export type StartMarks = Record<string, number>;

const STORAGE_KEY = "mars.debrief.start-marks";

function loadAll(): Record<string, StartMarks> {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}");
    return parsed && typeof parsed === "object" ? (parsed as Record<string, StartMarks>) : {};
  } catch {
    return {};
  }
}

export function loadStartMarks(bundleId: string): StartMarks {
  return loadAll()[bundleId] ?? {};
}

export function saveStartMarks(bundleId: string, marks: StartMarks): void {
  const all = loadAll();
  if (Object.keys(marks).length > 0) all[bundleId] = marks;
  else delete all[bundleId];
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(all));
  } catch {
    // Storage is full or blocked: marks still work until the player closes.
  }
}

/** The same moment in another camera, or the same timestamp until both cameras are marked. */
export function matchingTime(marks: StartMarks, from: string, to: string, seconds: number): number {
  const fromStart = marks[from];
  const toStart = marks[to];
  if (fromStart === undefined || toStart === undefined) return seconds;
  return Math.max(0, seconds - fromStart + toStart);
}
