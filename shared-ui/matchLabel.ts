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
