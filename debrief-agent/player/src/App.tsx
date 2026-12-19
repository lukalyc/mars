import { useCallback, useEffect, useRef, useState } from "react";
import { getEventMatches, getEvents, getHealth, triggerSync } from "./api";
import { FolderBrowser } from "./components/FolderBrowser";
import { VideoPlayer } from "./components/VideoPlayer";
import type {
  DebriefEventItem,
  DebriefHealth,
  DebriefMatchItem,
  VideoSourceEntry,
} from "./types";

export function App() {
  const [health, setHealth] = useState<DebriefHealth | null>(null);
  const [events, setEvents] = useState<DebriefEventItem[]>([]);
  const [activeEventDir, setActiveEventDir] = useState<string | null>(null);

  const [selectedEvent, setSelectedEvent] = useState<string | null>(null);
  const [matches, setMatches] = useState<DebriefMatchItem[]>([]);
  const [selectedMatchId, setSelectedMatchId] = useState<string | null>(null);
  const [matchSort, setMatchSort] = useState<"newest" | "match">("newest");

  // Always opens on the folder browser — never auto-loads any match or video.
  const [activePlayback, setActivePlayback] = useState<{
    eventDir: string;
    match: DebriefMatchItem;
    source: VideoSourceEntry;
  } | null>(null);

  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedEventRef = useRef<string | null>(selectedEvent);
  selectedEventRef.current = selectedEvent;
  const matchSortRef = useRef<"newest" | "match">(matchSort);
  matchSortRef.current = matchSort;

  const refreshAll = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const [hRes, evRes] = await Promise.all([getHealth(), getEvents()]);
      setHealth(hRes);
      setEvents(evRes.events);
      setActiveEventDir(evRes.active_event_dir);

      const curEvent = selectedEventRef.current;
      if (curEvent) {
        const mRes = await getEventMatches(curEvent, matchSortRef.current);
        setMatches(mRes.matches);
      }
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load local matches");
    } finally {
      if (!quiet) setLoading(false);
    }
  }, []);

  const handleSyncNow = useCallback(async () => {
    if (syncing) return;
    setSyncing(true);
    try {
      await triggerSync();
      await refreshAll(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sync request failed");
    } finally {
      setSyncing(false);
    }
  }, [refreshAll, syncing]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  // Reload match list whenever user navigates into an event folder or changes sort.
  useEffect(() => {
    if (!selectedEvent) {
      setMatches([]);
      setSelectedMatchId(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    void getEventMatches(selectedEvent, matchSort)
      .then((res) => {
        if (!cancelled) {
          setMatches(res.matches);
          setError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load matches");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedEvent, matchSort]);

  // Background SSE listener updates event/match lists and link state live without stealing focus.
  useEffect(() => {
    const es = new EventSource("/api/stream");
    const onUpdate = () => {
      void refreshAll(true);
    };
    const onStatus = () => {
      void getHealth()
        .then((h) => setHealth(h))
        .catch(() => {});
    };
    es.addEventListener("catalog_updated", onUpdate);
    es.addEventListener("status_updated", onStatus);
    return () => {
      es.removeEventListener("catalog_updated", onUpdate);
      es.removeEventListener("status_updated", onStatus);
      es.close();
    };
  }, [refreshAll]);

  const selectedMatch =
    selectedMatchId !== null ? matches.find((m) => m.bundle_id === selectedMatchId) ?? null : null;

  if (activePlayback) {
    const liveMatch =
      matches.find((m) => m.bundle_id === activePlayback.match.bundle_id) ?? activePlayback.match;
    return (
      <VideoPlayer
        eventDir={activePlayback.eventDir}
        match={liveMatch}
        source={activePlayback.source}
        onSelectSource={(nextSource) =>
          setActivePlayback({
            eventDir: activePlayback.eventDir,
            match: liveMatch,
            source: nextSource,
          })
        }
        onBack={() => setActivePlayback(null)}
      />
    );
  }

  return (
    <FolderBrowser
      health={health}
      events={events}
      activeEventDir={activeEventDir}
      selectedEvent={selectedEvent}
      matches={matches}
      selectedMatch={selectedMatch}
      matchSort={matchSort}
      loading={loading}
      syncing={syncing}
      error={error}
      onSelectEvent={(evDir) => {
        setSelectedMatchId(null);
        setSelectedEvent(evDir);
      }}
      onSelectMatch={(match) => {
        setSelectedMatchId(match ? match.bundle_id : null);
      }}
      onToggleSort={() => setMatchSort((s) => (s === "newest" ? "match" : "newest"))}
      onRefresh={() => void refreshAll()}
      onSyncNow={() => void handleSyncNow()}
      onPlayVideo={(match, source) => {
        if (selectedEvent) {
          setActivePlayback({ eventDir: selectedEvent, match, source });
        }
      }}
    />
  );
}
