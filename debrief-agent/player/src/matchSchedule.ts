/**
 * Match phases by season, read from `public/match-schedule.json`:
 *
 *   { "2027": [{ "name": "Auto", "seconds": 15 }, ...] }
 *
 * Phases run back to back from the match start, so any pause between them (such as the one between
 * auto and teleop) needs its own entry. A season that is missing or empty shows no phases.
 */
import { useEffect, useState } from "react";

interface SchedulePhase {
  name: string;
  seconds: number;
}

export interface MatchPhase {
  name: string;
  /** Seconds into this video. */
  start: number;
  end: number;
}

/** Seeks can land a hair before the requested time. */
const EDGE_SECONDS = 0.02;
const NO_PHASES: SchedulePhase[] = [];

function isPhaseList(value: unknown): value is SchedulePhase[] {
  return (
    Array.isArray(value) &&
    value.every((p) => typeof p?.name === "string" && Number.isFinite(p.seconds) && p.seconds > 0)
  );
}

export function useSeasonPhases(seasonYear: number): SchedulePhase[] {
  const [phases, setPhases] = useState(NO_PHASES);
  useEffect(() => {
    let current = true;
    fetch("/match-schedule.json", { cache: "no-cache" })
      .then((resp) => resp.json())
      .then((seasons) => {
        const season: unknown = seasons?.[seasonYear] ?? [];
        if (!isPhaseList(season)) throw new Error(`Season ${seasonYear} is not a list of phases`);
        if (current) setPhases(season);
      })
      .catch((err) => {
        console.warn("Match phases are unavailable:", err);
        if (current) setPhases(NO_PHASES);
      });
    return () => {
      current = false;
    };
  }, [seasonYear]);
  return phases;
}

export function placePhases(season: SchedulePhase[], matchStart: number | undefined): MatchPhase[] {
  if (matchStart === undefined) return [];
  let start = matchStart;
  return season.map(({ name, seconds }) => {
    const phase = { name, start, end: start + seconds };
    start = phase.end;
    return phase;
  });
}

/** Index of the phase at `time`: -1 before the match, `phases.length` after it. */
export function phaseIndexAt(phases: MatchPhase[], time: number): number {
  if (phases.length === 0 || time + EDGE_SECONDS < phases[0].start) return -1;
  const index = phases.findIndex((p) => time + EDGE_SECONDS < p.end);
  return index === -1 ? phases.length : index;
}
