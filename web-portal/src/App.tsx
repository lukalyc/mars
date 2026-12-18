import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  Camera,
  ChevronRight,
  Columns2,
  Download,
  FileCode2,
  Film,
  Lock,
  LogOut,
  Menu,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { PressableButton } from "./motion/spring";
import type { PortalFileEntry, PortalMatchSummary } from "./types";

type ActiveTab = "telemetry" | "field_video" | "limelight" | "files";

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let v = bytes;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`;
}

function getWpilogFiles(match: PortalMatchSummary | null): PortalFileEntry[] {
  if (!match) return [];
  return match.files.filter((f) => f.relative_path.toLowerCase().endsWith(".wpilog"));
}

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (err instanceof Error && err.name === "AbortError")
  );
}

export function App() {
  const [authChecked, setAuthChecked] = useState(false);
  const [authRequired, setAuthRequired] = useState(false);
  const [authorized, setAuthorized] = useState(false);
  const [accessCode, setAccessCode] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [submittingAuth, setSubmittingAuth] = useState(false);

  const [events, setEvents] = useState<string[]>([]);
  const [selectedEvent, setSelectedEvent] = useState<string>("");
  const [matches, setMatches] = useState<PortalMatchSummary[]>([]);
  const [selectedMatch, setSelectedMatch] = useState<PortalMatchSummary | null>(null);
  const [selectedLogPath, setSelectedLogPath] = useState<string>("");

  const [eventsError, setEventsError] = useState<string | null>(null);
  const [matchesError, setMatchesError] = useState<string | null>(null);
  const [loadingEvents, setLoadingEvents] = useState(false);
  const [loadingMatches, setLoadingMatches] = useState(false);

  const [search, setSearch] = useState("");
  const [activeTab, setActiveTab] = useState<ActiveTab>("telemetry");
  const [splitView, setSplitView] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [ascopeReady, setAscopeReady] = useState<boolean | null>(null);
  const [iframeLoaded, setIframeLoaded] = useState(false);

  const iframeRef = useRef<HTMLIFrameElement>(null);
  const eventsAbortRef = useRef<AbortController | null>(null);
  const matchesAbortRef = useRef<AbortController | null>(null);
  const selectedEventRef = useRef<string>("");
  const selectedMatchRef = useRef<PortalMatchSummary | null>(null);
  const selectedLogPathRef = useRef<string>("");
  const pendingRefreshEventRef = useRef<string | null>(null);
  const ascopeHandshakeRef = useRef(false);
  const lastDeliveredLogRef = useRef<string | null>(null);

  useEffect(() => {
    selectedEventRef.current = selectedEvent;
  }, [selectedEvent]);

  useEffect(() => {
    selectedMatchRef.current = selectedMatch;
  }, [selectedMatch]);

  useEffect(() => {
    selectedLogPathRef.current = selectedLogPath;
  }, [selectedLogPath]);

  const redirectToLogin = useCallback(() => {
    eventsAbortRef.current?.abort();
    matchesAbortRef.current?.abort();
    ascopeHandshakeRef.current = false;
    lastDeliveredLogRef.current = null;
    setAuthRequired(true);
    setAuthorized(false);
    setAuthChecked(true);
    setLoadingEvents(false);
    setLoadingMatches(false);
    setIframeLoaded(false);
  }, []);

  const postOpenLogToIframe = useCallback((logPath: string, force = false) => {
    if (!logPath || !iframeRef.current?.contentWindow) return;
    if (!force && lastDeliveredLogRef.current === logPath) return;
    lastDeliveredLogRef.current = logPath;
    iframeRef.current.contentWindow.postMessage(
      { type: "open-log", file: logPath },
      window.location.origin
    );
  }, []);

  const loadEvents = useCallback(
    async (options?: { refresh?: boolean }): Promise<string | null> => {
      eventsAbortRef.current?.abort();
      const controller = new AbortController();
      eventsAbortRef.current = controller;

      setLoadingEvents(true);
      setEventsError(null);
      try {
        const url = options?.refresh ? "/api/events?refresh=1" : "/api/events";
        const evResp = await fetch(url, { signal: controller.signal });
        if (controller.signal.aborted) return null;
        if (evResp.status === 401) {
          redirectToLogin();
          return null;
        }
        if (!evResp.ok) {
          setEventsError(`Failed to load events (HTTP ${evResp.status}).`);
          return null;
        }
        const data = (await evResp.json()) as { events?: string[] };
        if (controller.signal.aborted) return null;
        const nextEvents = Array.isArray(data.events) ? data.events : [];
        setEvents(nextEvents);

        const currentEv = selectedEventRef.current;
        const resolvedEvent =
          currentEv && nextEvents.includes(currentEv) ? currentEv : (nextEvents[0] ?? "");
        if (resolvedEvent !== currentEv) {
          if (options?.refresh && resolvedEvent) {
            pendingRefreshEventRef.current = resolvedEvent;
          }
          setSelectedEvent(resolvedEvent);
        }
        if (!resolvedEvent) {
          matchesAbortRef.current?.abort();
          setLoadingMatches(false);
          setMatches([]);
          setSelectedMatch(null);
          setSelectedLogPath("");
        }
        return resolvedEvent;
      } catch (err) {
        if (isAbortError(err)) return null;
        setEventsError("Unable to load events. Check your connection and try again.");
        return null;
      } finally {
        if (eventsAbortRef.current === controller) {
          setLoadingEvents(false);
        }
      }
    },
    [redirectToLogin]
  );

  const loadMatches = useCallback(
    async (eventDir: string, options?: { refresh?: boolean; preserveSelection?: boolean }) => {
      if (!eventDir) return;
      matchesAbortRef.current?.abort();
      const controller = new AbortController();
      matchesAbortRef.current = controller;

      setLoadingMatches(true);
      setMatchesError(null);
      try {
        const url = `/api/matches?event=${encodeURIComponent(eventDir)}${
          options?.refresh ? "&refresh=1" : ""
        }`;
        const resp = await fetch(url, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (resp.status === 401) {
          redirectToLogin();
          return;
        }
        if (!resp.ok) {
          setMatchesError(`Failed to load matches for ${eventDir} (HTTP ${resp.status}).`);
          return;
        }
        const data = (await resp.json()) as { matches?: PortalMatchSummary[] };
        if (controller.signal.aborted) return;
        const nextMatches = Array.isArray(data.matches) ? data.matches : [];
        setMatches(nextMatches);

        if (nextMatches.length > 0) {
          const prevMatch = selectedMatchRef.current;
          const prevLogPath = selectedLogPathRef.current;
          const preserved =
            options?.preserveSelection && prevMatch
              ? (nextMatches.find((m) => m.bundle_id === prevMatch.bundle_id) ?? null)
              : null;
          const nextMatch = preserved ?? nextMatches[0];
          setSelectedMatch(nextMatch);

          const logs = getWpilogFiles(nextMatch);
          const prevLogStillExists =
            Boolean(preserved) &&
            Boolean(prevLogPath) &&
            logs.some(
              (l) => `${nextMatch.event_dir}/${nextMatch.match_dir}/${l.relative_path}` === prevLogPath
            );
          const nextLogPath = prevLogStillExists
            ? prevLogPath
            : logs[0]
              ? `${nextMatch.event_dir}/${nextMatch.match_dir}/${logs[0].relative_path}`
              : "";
          setSelectedLogPath(nextLogPath);
        } else {
          setSelectedMatch(null);
          setSelectedLogPath("");
        }
      } catch (err) {
        if (isAbortError(err)) return;
        setMatchesError(`Unable to load matches for ${eventDir}. Check your connection and try again.`);
      } finally {
        if (matchesAbortRef.current === controller) {
          setLoadingMatches(false);
        }
      }
    },
    [redirectToLogin]
  );

  const checkAuthAndLoad = useCallback(async () => {
    setAuthChecked(false);
    setEventsError(null);
    try {
      const resp = await fetch("/api/auth");
      if (!resp.ok) {
        setAuthRequired(true);
        setAuthorized(false);
        setAuthChecked(true);
        return;
      }
      const data = (await resp.json()) as { authRequired: boolean; authorized: boolean };
      setAuthRequired(Boolean(data.authRequired));
      setAuthorized(Boolean(data.authorized));
      setAuthChecked(true);
      if (!data.authorized) return;
    } catch {
      setAuthChecked(true);
      setAuthorized(false);
      setEventsError("Unable to reach the Match Portal server.");
      return;
    }

    await loadEvents();
  }, [loadEvents]);

  useEffect(() => {
    void checkAuthAndLoad();

    const ascopeController = new AbortController();
    fetch("/ascope/portal-manifest.json", { signal: ascopeController.signal })
      .then(async (r) => {
        if (!r.ok) {
          setAscopeReady(false);
          return;
        }
        const contentType = r.headers.get("content-type") ?? "";
        if (!contentType.toLowerCase().includes("application/json")) {
          setAscopeReady(false);
          return;
        }
        const manifest = (await r.json()) as { ascope?: unknown };
        setAscopeReady(manifest?.ascope === true);
      })
      .catch((err) => {
        if (isAbortError(err)) return;
        setAscopeReady(false);
      });

    return () => {
      ascopeController.abort();
      eventsAbortRef.current?.abort();
      matchesAbortRef.current?.abort();
      ascopeHandshakeRef.current = false;
      lastDeliveredLogRef.current = null;
    };
  }, [checkAuthAndLoad]);

  useEffect(() => {
    if (!authorized || !selectedEvent) return;
    const isPendingRefresh = pendingRefreshEventRef.current === selectedEvent;
    if (isPendingRefresh) {
      pendingRefreshEventRef.current = null;
    }
    void loadMatches(selectedEvent, {
      refresh: isPendingRefresh,
      preserveSelection: isPendingRefresh,
    });
  }, [authorized, selectedEvent, loadMatches]);

  // Listen for AdvantageScope Lite iframe readiness signal and keep log selection synced via postMessage.
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      if (event.source !== iframeRef.current?.contentWindow) return;
      if (event.data && event.data.type === "ascope-ready") {
        const firstHandshake = !ascopeHandshakeRef.current;
        ascopeHandshakeRef.current = true;
        setIframeLoaded(true);
        if (selectedLogPathRef.current) {
          postOpenLogToIframe(selectedLogPathRef.current, firstHandshake);
        }
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [postOpenLogToIframe]);

  useEffect(() => {
    if (ascopeReady && iframeLoaded && selectedLogPath) {
      postOpenLogToIframe(selectedLogPath);
    }
  }, [ascopeReady, iframeLoaded, selectedLogPath, postOpenLogToIframe]);

  const handleIframeLoad = useCallback(() => {
    setIframeLoaded(true);
    if (!ascopeHandshakeRef.current && selectedLogPathRef.current) {
      postOpenLogToIframe(selectedLogPathRef.current);
    }
  }, [postOpenLogToIframe]);

  const handleRefresh = useCallback(async () => {
    const prevEvent = selectedEventRef.current;
    const resolvedEvent = await loadEvents({ refresh: true });
    if (resolvedEvent && resolvedEvent === prevEvent) {
      await loadMatches(resolvedEvent, { refresh: true, preserveSelection: true });
    }
  }, [loadEvents, loadMatches]);

  const handleSelectMatch = (match: PortalMatchSummary) => {
    setSelectedMatch(match);
    setDrawerOpen(false);
    const logs = getWpilogFiles(match);
    const firstLog = logs[0];
    const logRel = firstLog
      ? `${match.event_dir}/${match.match_dir}/${firstLog.relative_path}`
      : "";
    setSelectedLogPath(logRel);
  };

  const handleSelectLogFile = (logPath: string) => {
    setSelectedLogPath(logPath);
  };

  const submitAccessCode = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    setSubmittingAuth(true);
    try {
      const resp = await fetch("/api/auth", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: accessCode }),
      });
      if (!resp.ok) {
        const errBody = (await resp.json().catch(() => ({}))) as { error?: string };
        setAuthError(errBody.error || "Invalid team access code");
        return;
      }
      setAccessCode("");
      setAuthorized(true);
      await loadEvents();
    } catch {
      setAuthError("Unable to verify access code. Check your connection and try again.");
    } finally {
      setSubmittingAuth(false);
    }
  };

  const handleLogout = async () => {
    eventsAbortRef.current?.abort();
    matchesAbortRef.current?.abort();
    ascopeHandshakeRef.current = false;
    lastDeliveredLogRef.current = null;
    try {
      await fetch("/api/auth", { method: "DELETE" });
    } catch {
      // Clear local UI state even if the network request fails.
    }
    setAuthorized(false);
    setAuthRequired(true);
    setAccessCode("");
    setAuthError(null);
    setEvents([]);
    setSelectedEvent("");
    setMatches([]);
    setSelectedMatch(null);
    setSelectedLogPath("");
    setEventsError(null);
    setMatchesError(null);
    setIframeLoaded(false);
  };

  const filteredMatches = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return matches;
    return matches.filter(
      (m) =>
        m.display_name.toLowerCase().includes(q) ||
        m.bundle_id.toLowerCase().includes(q) ||
        m.files.some((f) => f.original_filename.toLowerCase().includes(q))
    );
  }, [matches, search]);

  const currentLogs = useMemo(() => getWpilogFiles(selectedMatch), [selectedMatch]);
  const currentFieldVideos = useMemo(
    () => selectedMatch?.files.filter((f) => f.category === "field_video") ?? [],
    [selectedMatch]
  );
  const currentLimelights = useMemo(
    () => selectedMatch?.files.filter((f) => f.category === "limelight_video") ?? [],
    [selectedMatch]
  );

  const encodedMediaUrl = (relPath: string) => {
    if (!selectedMatch) return "";
    return `/api/media/${[selectedMatch.event_dir, selectedMatch.match_dir, ...relPath.split("/")]
      .map(encodeURIComponent)
      .join("/")}`;
  };

  const encodedLogDownloadUrl = (relPath: string) => {
    if (!selectedMatch) return "";
    return `/api/logs/${[selectedMatch.event_dir, selectedMatch.match_dir, ...relPath.split("/")]
      .map(encodeURIComponent)
      .join("/")}`;
  };

  // Avoid flashing the authenticated shell before /api/auth completes.
  if (!authChecked) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-hig-canvas p-6 text-hig-ink-secondary">
        <div className="flex items-center gap-3 rounded-hig-card border border-hig-sep-subtle bg-hig-surface px-5 py-4 shadow-hig-card">
          <RefreshCw className="h-4 w-4 animate-spin text-hig-active-text" />
          <span className="text-[14px] font-semibold text-hig-ink-primary">
            Checking portal session…
          </span>
        </div>
      </div>
    );
  }

  if (authRequired && !authorized) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-hig-canvas p-6">
        <form
          onSubmit={submitAccessCode}
          className="w-full max-w-sm rounded-hig-card border border-hig-sep-subtle bg-hig-surface p-6 shadow-hig-overlay"
        >
          <div className="mb-5 flex items-center gap-3.5">
            <div className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-brand text-hig-ink-inverse shadow-hig-control">
              <Lock className="h-5 w-5" />
            </div>
            <div>
              <div className="font-mono text-[12px] font-bold uppercase tracking-[0.08em] text-hig-ink-tertiary">
                Team 118 Robonauts
              </div>
              <h1 className="text-[20px] font-bold tracking-[-0.02em] text-hig-ink-primary">
                MARS Match Portal
              </h1>
            </div>
          </div>
          <label className="block text-[13px] font-semibold text-hig-ink-secondary">
            Team access code
          </label>
          <input
            type="password"
            value={accessCode}
            onChange={(e) => setAccessCode(e.target.value)}
            placeholder="Enter code"
            autoComplete="current-password"
            className="mt-2 h-12 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-4 text-[16px] text-hig-ink-primary outline-none focus:border-hig-active"
          />
          {authError && (
            <p className="mt-2 text-[13px] font-semibold text-hig-err-text">{authError}</p>
          )}
          <PressableButton
            type="submit"
            disabled={submittingAuth}
            className="mt-5 flex h-12 w-full items-center justify-center rounded-hig-control bg-hig-brand text-[16px] font-bold text-hig-ink-inverse shadow-hig-control disabled:opacity-60"
          >
            {submittingAuth ? "Verifying…" : "Unlock portal"}
          </PressableButton>
        </form>
      </div>
    );
  }

  if (!authorized) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-hig-canvas p-6">
        <div className="w-full max-w-sm rounded-hig-card border border-hig-err-border bg-hig-surface p-6 text-center shadow-hig-overlay">
          <AlertCircle className="mx-auto mb-3 h-7 w-7 text-hig-err-text" />
          <h1 className="text-[18px] font-bold text-hig-ink-primary">Connection error</h1>
          <p className="mt-2 text-[14px] text-hig-ink-secondary">
            {eventsError || "Unable to verify portal access."}
          </p>
          <PressableButton
            onClick={() => void checkAuthAndLoad()}
            className="mt-5 inline-flex h-11 items-center justify-center gap-2 rounded-hig-control bg-hig-brand px-5 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
          >
            <RefreshCw className="h-4 w-4" />
            <span>Retry</span>
          </PressableButton>
        </div>
      </div>
    );
  }

  const showTelemetryPane = Boolean(selectedMatch) && (splitView || activeTab === "telemetry");

  return (
    <div className="flex h-dvh w-screen flex-col bg-hig-canvas text-hig-ink-primary">
      {/* Top Bar (80px desktop / responsive) */}
      <header className="flex min-h-[76px] shrink-0 flex-wrap items-center justify-between gap-3 border-b border-hig-sep-hairline bg-hig-topbar px-6 py-3">
        <div className="flex items-center gap-4">
          <PressableButton
            onClick={() => setDrawerOpen(true)}
            aria-label="Open match list"
            className="flex h-11 w-11 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary shadow-hig-control lg:hidden"
          >
            <Menu className="h-5 w-5" />
          </PressableButton>

          <span className="flex h-11 w-[60px] items-center justify-center rounded-hig-control bg-hig-brand text-[18px] font-extrabold tracking-[-0.02em] text-hig-ink-inverse shadow-hig-control hig-tabular">
            118
          </span>

          <div>
            <h1 className="text-[18px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              MARS Match Portal
            </h1>
            {selectedMatch && (
              <p className="font-mono text-[13px] text-hig-ink-secondary hig-tabular">
                <span className="font-semibold text-hig-active-text">
                  {selectedMatch.event_dir}
                </span>{" "}
                · <span className="font-bold text-hig-ink-primary">{selectedMatch.display_name}</span>
              </p>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <select
            value={selectedEvent}
            onChange={(e) => setSelectedEvent(e.target.value)}
            aria-label="Select FRC event"
            className="h-11 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 font-mono text-[14px] font-bold text-hig-ink-primary outline-none focus:border-hig-active"
          >
            {events.length === 0 && <option value="">No Events Found</option>}
            {events.map((ev) => (
              <option key={ev} value={ev}>
                {ev.replace(/_/g, " ")}
              </option>
            ))}
          </select>

          <PressableButton
            onClick={() => void handleRefresh()}
            aria-label="Refresh events and matches"
            title="Refresh events and matches"
            className="flex h-11 w-11 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary shadow-hig-control hig-hover-surface"
          >
            <RefreshCw
              className={`h-4 w-4 ${loadingEvents || loadingMatches ? "animate-spin" : ""}`}
            />
          </PressableButton>

          <PressableButton
            onClick={() => setSplitView((v) => !v)}
            aria-pressed={splitView}
            className={`hidden h-11 items-center gap-2 rounded-hig-control border px-4 text-[14px] font-semibold shadow-hig-control lg:inline-flex ${
              splitView
                ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-secondary hig-hover-surface"
            }`}
          >
            <Columns2 className="h-4 w-4" />
            <span>Split view</span>
          </PressableButton>

          {authRequired && (
            <PressableButton
              onClick={() => void handleLogout()}
              aria-label="Sign out"
              title="Sign out"
              className="inline-flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[14px] font-semibold text-hig-ink-secondary shadow-hig-control hig-hover-surface"
            >
              <LogOut className="h-4 w-4" />
              <span className="hidden sm:inline">Sign out</span>
            </PressableButton>
          )}
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        {/* Match Sidebar (Desktop permanent, Mobile spring drawer) */}
        <aside
          className={`${
            drawerOpen
              ? "fixed inset-0 z-50 flex bg-hig-scrim lg:static lg:bg-transparent"
              : "hidden lg:flex"
          } w-full shrink-0 lg:w-[340px]`}
        >
          <div className="hig-drawer-panel flex h-full w-[340px] flex-col border-r border-hig-sep-hairline bg-hig-surface p-4">
            <div className="mb-3 flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute top-3.5 left-3.5 h-4 w-4 text-hig-ink-tertiary" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Filter matches (Q42, E11…)"
                  className="h-11 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-inset pr-3 pl-10 text-[14px] text-hig-ink-primary outline-none focus:border-hig-active"
                />
              </div>
              <PressableButton
                onClick={() => setDrawerOpen(false)}
                aria-label="Close match drawer"
                className="flex h-11 w-11 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary lg:hidden"
              >
                <X className="h-4 w-4" />
              </PressableButton>
            </div>

            {eventsError && (
              <div
                role="alert"
                className="mb-3 rounded-hig-tile border border-hig-err-border bg-hig-err-surface p-3 text-[13px] text-hig-err-text"
              >
                <div className="flex items-start gap-2">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                  <div className="min-w-0 flex-1">
                    <p className="font-semibold">{eventsError}</p>
                    <PressableButton
                      onClick={() => void loadEvents({ refresh: true })}
                      className="mt-2 inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-err-border bg-hig-surface px-3 text-[12px] font-semibold text-hig-ink-primary"
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      <span>Retry</span>
                    </PressableButton>
                  </div>
                </div>
              </div>
            )}

            {matchesError && (
              <div
                role="alert"
                className="mb-3 rounded-hig-tile border border-hig-err-border bg-hig-err-surface p-3 text-[13px] text-hig-err-text"
              >
                <div className="flex items-start gap-2">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                  <div className="min-w-0 flex-1">
                    <p className="font-semibold">{matchesError}</p>
                    <PressableButton
                      onClick={() =>
                        selectedEvent &&
                        void loadMatches(selectedEvent, { refresh: true, preserveSelection: true })
                      }
                      className="mt-2 inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-err-border bg-hig-surface px-3 text-[12px] font-semibold text-hig-ink-primary"
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      <span>Retry</span>
                    </PressableButton>
                  </div>
                </div>
              </div>
            )}

            <div className="flex-1 space-y-2 overflow-y-auto pr-1">
              {filteredMatches.map((m) => {
                const isSelected = selectedMatch?.bundle_id === m.bundle_id;
                const logCount = m.files.filter((f) => f.category === "robot_log").length;
                const hootCount = m.files.filter((f) => f.category === "hoot_log").length;
                const dsCount = m.files.filter((f) => f.category === "ds_log").length;
                const videoCount = m.files.filter((f) => f.category === "field_video").length;
                const llCount = m.files.filter((f) => f.category === "limelight_video").length;
                return (
                  <PressableButton
                    key={m.bundle_id}
                    pressedScale={0.985}
                    onClick={() => handleSelectMatch(m)}
                    className={`flex w-full items-center gap-3 rounded-hig-tile border p-3.5 text-left ${
                      isSelected
                        ? "border-hig-sep-strong bg-hig-surface-raised shadow-hig-control"
                        : "border-hig-sep-hairline bg-hig-inset/70 hig-hover-row"
                    }`}
                  >
                    {isSelected && (
                      <span
                        aria-hidden="true"
                        className="h-10 w-1 shrink-0 rounded-full bg-hig-brand"
                      />
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[16px] font-extrabold text-hig-ink-primary hig-tabular">
                          {m.display_name}
                        </span>
                        <span className="font-mono text-[12px] font-semibold text-hig-ink-tertiary hig-tabular">
                          {m.event_code}
                        </span>
                      </div>
                      <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px] font-semibold hig-tabular">
                        {logCount > 0 && (
                          <span className="rounded-full border border-hig-ok-border bg-hig-ok-surface px-2 py-0.5 text-hig-ok-text">
                            {logCount} wpilog
                          </span>
                        )}
                        {hootCount > 0 && (
                          <span className="rounded-full border border-hig-warn-border bg-hig-warn-surface px-2 py-0.5 text-hig-warn-text">
                            {hootCount} hoot
                          </span>
                        )}
                        {dsCount > 0 && (
                          <span className="rounded-full border border-hig-sep-subtle bg-hig-control px-2 py-0.5 text-hig-ink-secondary">
                            {dsCount} DS
                          </span>
                        )}
                        {videoCount > 0 && (
                          <span className="rounded-full border border-hig-active-border bg-hig-active-surface px-2 py-0.5 text-hig-active-text">
                            Field video
                          </span>
                        )}
                        {llCount > 0 && (
                          <span className="rounded-full border border-hig-sep-subtle bg-hig-surface-raised px-2 py-0.5 text-hig-ink-primary">
                            {llCount} LL
                          </span>
                        )}
                      </div>
                    </div>
                    <ChevronRight
                      className={`h-4 w-4 shrink-0 ${
                        isSelected ? "text-hig-brand" : "text-hig-ink-tertiary"
                      }`}
                    />
                  </PressableButton>
                );
              })}
              {filteredMatches.length === 0 && !loadingMatches && !matchesError && (
                <div className="py-10 text-center text-[14px] text-hig-ink-tertiary">
                  No matches found in {selectedEvent || "archive"}.
                </div>
              )}
            </div>
          </div>
          <div className="flex-1 lg:hidden" onClick={() => setDrawerOpen(false)} />
        </aside>

        {/* Main Viewer */}
        <main className="flex min-w-0 flex-1 flex-col">
          {/* Segmented View Strip */}
          <div className="flex shrink-0 items-center justify-between gap-3 border-b border-hig-sep-hairline bg-hig-topbar/80 px-4 py-2.5">
            <div className="flex gap-1 overflow-x-auto rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1">
              {(
                [
                  ["telemetry", "Telemetry (AS Lite)", Activity],
                  ["field_video", `Field Video (${currentFieldVideos.length})`, Film],
                  ["limelight", `Limelight (${currentLimelights.length})`, Camera],
                  ["files", `Files (${selectedMatch?.files.length ?? 0})`, FileCode2],
                ] as const
              ).map(([key, label, Icon]) => (
                <PressableButton
                  key={key}
                  pressedScale={0.975}
                  onClick={() => setActiveTab(key)}
                  className={`inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control px-4 text-[14px] font-semibold hig-tabular ${
                    activeTab === key
                      ? "bg-hig-brand text-hig-ink-inverse shadow-hig-control"
                      : "text-hig-ink-secondary hig-hover-row"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  <span>{label}</span>
                </PressableButton>
              ))}
            </div>

            {currentLogs.length > 1 && selectedMatch && (
              <select
                value={selectedLogPath}
                onChange={(e) => handleSelectLogFile(e.target.value)}
                aria-label="Select robot log file"
                className="h-11 max-w-xs rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active hig-tabular"
              >
                {currentLogs.map((l) => {
                  const full = `${selectedMatch.event_dir}/${selectedMatch.match_dir}/${l.relative_path}`;
                  return (
                    <option key={`${selectedMatch.bundle_id}:${l.relative_path}`} value={full}>
                      {l.original_filename} ({formatBytes(l.size_bytes)})
                    </option>
                  );
                })}
              </select>
            )}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            <div
              className={
                selectedMatch && splitView
                  ? "grid h-full grid-cols-1 lg:grid-cols-2"
                  : "h-full"
              }
            >
              {/* Persistent AdvantageScope Lite pane: immutable src and stable JSX position so
                  tab and splitView switches never unmount or reload the WASM viewer. */}
              <div
                className={
                  showTelemetryPane
                    ? splitView
                      ? "h-full min-h-[420px] border-r border-hig-sep-hairline"
                      : "h-full min-h-[480px]"
                    : "hidden"
                }
              >
                {ascopeReady ? (
                  <iframe
                    ref={iframeRef}
                    title="AdvantageScope Lite"
                    src="/ascope/index.html"
                    onLoad={handleIframeLoad}
                    className="h-full w-full border-0 bg-hig-canvas"
                  />
                ) : (
                  <div className="flex h-full flex-col items-center justify-center gap-4 p-6 text-center">
                    <div className="max-w-lg rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-6 shadow-hig-card">
                      <h2 className="text-[20px] font-bold tracking-[-0.02em] text-hig-ink-primary">
                        AdvantageScope Lite bundle not built yet
                      </h2>
                      <p className="mt-2 text-[14px] leading-relaxed text-hig-ink-secondary">
                        Run{" "}
                        <code className="rounded-hig-sm bg-hig-inset px-2 py-0.5 font-mono text-hig-active-text">
                          npm run build:ascope
                        </code>{" "}
                        inside{" "}
                        <code className="rounded-hig-sm bg-hig-inset px-2 py-0.5 font-mono text-hig-ink-primary">
                          web-portal/
                        </code>{" "}
                        to compile and embed the browser AdvantageScope Lite viewer.
                      </p>
                      {selectedMatch && currentLogs.length > 0 && (
                        <div className="mt-4 space-y-2">
                          {currentLogs.map((l) => (
                            <a
                              key={`${selectedMatch.bundle_id}:${l.relative_path}`}
                              href={encodedLogDownloadUrl(l.relative_path)}
                              download={l.original_filename}
                              className="hig-pressable flex h-12 items-center justify-between rounded-hig-control bg-hig-brand px-4 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
                            >
                              <span className="truncate font-mono">{l.original_filename}</span>
                              <span className="ml-3 shrink-0 font-mono hig-tabular">
                                {formatBytes(l.size_bytes)}
                              </span>
                            </a>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>

              {!selectedMatch ? (
                <div className="flex h-full items-center justify-center p-8 text-center text-[15px] text-hig-ink-tertiary">
                  {matchesError || eventsError ? (
                    <div className="max-w-md rounded-hig-card border border-hig-err-border bg-hig-surface p-6 text-hig-ink-secondary shadow-hig-card">
                      <AlertCircle className="mx-auto mb-3 h-6 w-6 text-hig-err-text" />
                      <p className="font-semibold text-hig-err-text">
                        {matchesError || eventsError}
                      </p>
                      <PressableButton
                        onClick={() => void handleRefresh()}
                        className="mt-4 inline-flex h-11 items-center gap-2 rounded-hig-control bg-hig-brand px-5 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
                      >
                        <RefreshCw className="h-4 w-4" />
                        <span>Retry</span>
                      </PressableButton>
                    </div>
                  ) : (
                    "Select an event and match to inspect `.wpilog` telemetry and match video."
                  )}
                </div>
              ) : splitView ? (
                <div className="space-y-4 overflow-y-auto p-6">
                  <h3 className="font-mono text-[12px] font-bold uppercase tracking-[0.08em] text-hig-ink-tertiary">
                    Field &amp; Limelight Video
                  </h3>
                  {currentFieldVideos.map((v) => {
                    const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
                    return (
                      <div
                        key={videoKey}
                        className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                      >
                        <div className="mb-2 px-2 font-mono text-[13px] font-semibold text-hig-ink-secondary">
                          {v.original_filename}
                        </div>
                        <video
                          key={videoKey}
                          controls
                          playsInline
                          preload="metadata"
                          src={encodedMediaUrl(v.relative_path)}
                          className="w-full rounded-hig-tile bg-black"
                        />
                      </div>
                    );
                  })}
                  {currentLimelights
                    .filter((f) => f.original_filename.toLowerCase().endsWith(".mp4"))
                    .map((v) => {
                      const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
                      return (
                        <div
                          key={videoKey}
                          className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                        >
                          <div className="mb-2 px-2 font-mono text-[13px] font-semibold text-hig-active-text">
                            {v.relative_path}
                          </div>
                          <video
                            key={videoKey}
                            controls
                            playsInline
                            preload="metadata"
                            src={encodedMediaUrl(v.relative_path)}
                            className="w-full rounded-hig-tile bg-black"
                          />
                        </div>
                      );
                    })}
                </div>
              ) : (
                <>
                  {activeTab === "field_video" && (
                    <div className="space-y-5 p-6">
                      {currentFieldVideos.length === 0 ? (
                        <div className="mx-auto max-w-2xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-8 text-center text-[15px] text-hig-ink-tertiary">
                          No field-side video uploaded for {selectedMatch.display_name} yet.
                        </div>
                      ) : (
                        currentFieldVideos.map((v) => {
                          const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
                          return (
                            <div
                              key={videoKey}
                              className="mx-auto max-w-4xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                            >
                              <div className="mb-3 flex items-center justify-between px-3 pt-1">
                                <span className="font-mono text-[14px] font-semibold text-hig-ink-primary">
                                  {v.original_filename}
                                </span>
                                <a
                                  href={encodedMediaUrl(v.relative_path)}
                                  download={v.original_filename}
                                  className="hig-pressable hig-hover-surface inline-flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 font-mono text-[13px] font-semibold text-hig-ink-primary hig-tabular"
                                >
                                  <Download className="h-4 w-4 text-hig-ink-secondary" />
                                  {formatBytes(v.size_bytes)}
                                </a>
                              </div>
                              <video
                                key={videoKey}
                                controls
                                playsInline
                                preload="metadata"
                                src={encodedMediaUrl(v.relative_path)}
                                className="w-full rounded-hig-tile bg-black"
                              />
                            </div>
                          );
                        })
                      )}
                    </div>
                  )}

                  {activeTab === "limelight" && (
                    <div className="space-y-5 p-6">
                      {currentLimelights.length === 0 ? (
                        <div className="mx-auto max-w-2xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-8 text-center text-[15px] text-hig-ink-tertiary">
                          No Limelight clips uploaded for {selectedMatch.display_name} yet.
                        </div>
                      ) : (
                        currentLimelights.map((v) => {
                          const isMp4 = v.original_filename.toLowerCase().endsWith(".mp4");
                          const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
                          return (
                            <div
                              key={videoKey}
                              className="mx-auto max-w-4xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                            >
                              <div className="mb-3 flex items-center justify-between px-3 pt-1">
                                <span className="font-mono text-[14px] font-semibold text-hig-active-text">
                                  {v.relative_path}
                                </span>
                                <a
                                  href={encodedMediaUrl(v.relative_path)}
                                  download={v.original_filename}
                                  className="hig-pressable hig-hover-surface inline-flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 font-mono text-[13px] font-semibold text-hig-ink-primary hig-tabular"
                                >
                                  <Download className="h-4 w-4 text-hig-ink-secondary" />
                                  Download ({formatBytes(v.size_bytes)})
                                </a>
                              </div>
                              {isMp4 ? (
                                <video
                                  key={videoKey}
                                  controls
                                  playsInline
                                  preload="metadata"
                                  src={encodedMediaUrl(v.relative_path)}
                                  className="w-full rounded-hig-tile bg-black"
                                />
                              ) : (
                                <div className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4 text-[14px] text-hig-ink-secondary">
                                  Raw MJPEG `.avi` clip — download to view locally, or wait for Cart Hub FFmpeg `.mp4` transcode.
                                </div>
                              )}
                            </div>
                          );
                        })
                      )}
                    </div>
                  )}

                  {activeTab === "files" && (
                    <div className="mx-auto max-w-4xl p-6">
                      <div className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card">
                        {selectedMatch.files.map((f, idx) => {
                          const href =
                            f.category === "robot_log" ||
                            f.category === "hoot_log" ||
                            f.category === "ds_log"
                              ? encodedLogDownloadUrl(f.relative_path)
                              : encodedMediaUrl(f.relative_path);
                          return (
                            <div
                              key={`${selectedMatch.bundle_id}:${f.relative_path}`}
                              className={`flex items-center justify-between gap-4 px-4 py-3.5 ${
                                idx < selectedMatch.files.length - 1
                                  ? "border-b border-hig-sep-hairline"
                                  : ""
                              }`}
                            >
                              <div className="min-w-0">
                                <div className="truncate font-mono text-[15px] font-semibold text-hig-ink-primary">
                                  {f.relative_path}
                                </div>
                                <div className="font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                                  {f.category} · {formatBytes(f.size_bytes)}
                                </div>
                              </div>
                              <a
                                href={href}
                                download={f.original_filename}
                                className="hig-pressable inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control bg-hig-brand px-4 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
                              >
                                <Download className="h-4 w-4" />
                                Download
                              </a>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}

export default App;
