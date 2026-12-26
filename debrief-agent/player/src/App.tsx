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
  const [dismissedSyncError, setDismissedSyncError] = useState<string | null>(null);

  const selectedEventRef = useRef<string | null>(selectedEvent);
  selectedEventRef.current = selectedEvent;
  const matchSortRef = useRef<"newest" | "match">(matchSort);
  matchSortRef.current = matchSort;

  const startupRetryRef = useRef<number | null>(null);
  const startupAttemptRef = useRef(0);
  const healthSeqRef = useRef(0);

  const refreshAll = useCallback(async (quiet = false): Promise<boolean> => {
    if (!quiet) setLoading(true);
    const seq = ++healthSeqRef.current;
    try {
      const [hRes, evRes] = await Promise.all([getHealth(), getEvents()]);
      if (seq === healthSeqRef.current) {
        setHealth(hRes);
      }
      setEvents(evRes.events);
      setActiveEventDir(evRes.active_event_dir);

      const curEvent = selectedEventRef.current;
      if (curEvent) {
        const mRes = await getEventMatches(curEvent, matchSortRef.current);
        setMatches(mRes.matches);
      }
      setError(null);
      startupAttemptRef.current = 0;
      if (startupRetryRef.current !== null) {
        window.clearTimeout(startupRetryRef.current);
        startupRetryRef.current = null;
      }
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load local matches");
      return false;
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
    let cancelled = false;
    const bootLoad = async () => {
      const ok = await refreshAll(startupAttemptRef.current > 0);
      if (cancelled || ok) return;
      const attempt = startupAttemptRef.current;
      if (attempt >= 5) return;
      startupAttemptRef.current = attempt + 1;
      const delayMs = Math.min(2000, 500 * 2 ** attempt);
      startupRetryRef.current = window.setTimeout(() => {
        if (!cancelled) void bootLoad();
      }, delayMs);
    };
    void bootLoad();
    return () => {
      cancelled = true;
      if (startupRetryRef.current !== null) {
        window.clearTimeout(startupRetryRef.current);
        startupRetryRef.current = null;
      }
    };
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
    const onReady = () => {
      void refreshAll(true);
    };
    const onUpdate = () => {
      void refreshAll(true);
    };
    const fetchHealthLatest = () => {
      const seq = ++healthSeqRef.current;
      void getHealth()
        .then((h) => {
          if (seq === healthSeqRef.current) {
            setHealth(h);
          }
        })
        .catch(() => {});
    };
    const onStatus = (ev: Event) => {
      ++healthSeqRef.current;
      try {
        const raw = (ev as MessageEvent<string>).data;
        if (raw) {
          const parsed = JSON.parse(raw) as {
            link_state?: DebriefHealth["link_state"];
            last_error?: string | null;
          };
          if (parsed.link_state) {
            setHealth((prev) =>
              prev
                ? {
                    ...prev,
                    link_state: parsed.link_state ?? prev.link_state,
                    last_error:
                      parsed.last_error !== undefined ? parsed.last_error : prev.last_error,
                  }
                : prev
            );
          }
        }
      } catch {
        // Fall through to full health fetch
      }
      fetchHealthLatest();
    };
    es.addEventListener("ready", onReady);
    es.addEventListener("catalog_updated", onUpdate);
    es.addEventListener("status_updated", onStatus);

    const onVisibility = () => {
      if (!document.hidden) void refreshAll(true);
    };
    document.addEventListener("visibilitychange", onVisibility);

    // Lightweight fallback poll so link status stays accurate even if SSE stalls.
    const pollId = window.setInterval(() => {
      if (!document.hidden) {
        fetchHealthLatest();
      }
    }, 3000);

    return () => {
      es.removeEventListener("ready", onReady);
      es.removeEventListener("catalog_updated", onUpdate);
      es.removeEventListener("status_updated", onStatus);
      es.close();
      document.removeEventListener("visibilitychange", onVisibility);
      window.clearInterval(pollId);
    };
  }, [refreshAll]);

  const lastSyncError = health?.last_error || null;
  useEffect(() => {
    if (!lastSyncError) {
      setDismissedSyncError(null);
    } else if (dismissedSyncError !== null && dismissedSyncError !== lastSyncError) {
      setDismissedSyncError(null);
    }
  }, [lastSyncError, dismissedSyncError]);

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
      dismissedSyncError={dismissedSyncError}
      onDismissError={() => setError(null)}
      onDismissSyncError={(message) => setDismissedSyncError(message)}
      onSelectEvent={(evDir) => {
        setSelectedMatchId(null);
        setSelectedEvent(evDir);
      }}
      onSelectMatch={(match) => {
        setSelectedMatchId(match ? match.bundle_id : null);
      }}
      onToggleSort={() => setMatchSort((s) => (s === "newest" ? "match" : "newest"))}
      onSyncNow={() => void handleSyncNow()}
      onPlayVideo={(match, source) => {
        if (selectedEvent) {
          setActivePlayback({ eventDir: selectedEvent, match, source });
        }
      }}
    />
  );
}
