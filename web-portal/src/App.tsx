import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import {
  Activity,
  AlertCircle,
  Camera,
  Check,
  Columns2,
  Download,
  FileCode2,
  Film,
  Link2,
  LogOut,
  Menu,
  RefreshCw,
} from "lucide-react";
import { StudioEmbedFrame } from "@team581/doglog-studio-embed/react";
import type {
  EmbedEvents,
  EmbedOptions,
  EmbedSource,
  PlaybackState,
  SourceStatus,
  StudioEmbed,
} from "@team581/doglog-studio-embed";
import { MatchMediaTabs } from "./components/MatchMediaTabs";
import { MatchSidebar } from "./components/MatchSidebar";
import { AuthCheckingView, AuthErrorView, PortalLoginForm } from "./components/PortalAuthGate";
import { SplitVideoPane } from "./components/SplitVideoPane";
import { PressableButton } from "./motion/spring";
import type { PortalMatchSummary } from "./types";
import {
  DS_LOG_AUTO_LOAD_MAX_BYTES,
  buildPortalShareUrl,
  encodeLogDownloadPathUrl,
  encodeLogPathUrl,
  findMatchByParam,
  formatBytes,
  formatMatchDisplayLabel,
  getDsWpilogFiles,
  getPlayableMatchVideos,
  getRobotWpilogFiles,
  getWpilogFiles,
  isAbortError,
  isDsWpilogFile,
  parsePortalUrlParams,
  resolveSyncedCamera,
  roundOffsetSec,
  type ActiveTab,
  type PortalUrlParams,
} from "./utils/portalHelpers";

type LoadedLogState = {
  path: string;
  filename: string;
  buffer: ArrayBuffer;
};

const SYNC_COOLDOWN_MS = 200;
const SYNC_TIMEUPDATE_THROTTLE_MS = 300;
const SYNC_SEEK_EPSILON_SEC = 0.12;
const DOGLOG_EMBED_OPTIONS: EmbedOptions = {
  cursorControl: "shared",
  timelineBar: "visible",
  dashboards: "editable",
  dashboardSwitcher: true,
  entryBrowser: true,
  theme: "dark",
  themePreset: "frc-colors",
  teamNumber: 118,
};
const DOGLOG_EMBED_URL = (import.meta.env.VITE_DOGLOG_EMBED_URL ?? "").trim() || undefined;

function safeReplaceUrl(url: string): void {
  try {
    window.history.replaceState(null, "", url);
  } catch {
    // Ignore History API rate-limit or sandbox errors.
  }
}

// Matches Tailwind v4 `--breakpoint-lg: 64rem` used by MatchSidebar (`hidden lg:flex`).
const DESKTOP_SIDEBAR_MQ =
  typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(min-width: 64rem)")
    : null;

function subscribeDesktopSidebar(callback: () => void): () => void {
  if (!DESKTOP_SIDEBAR_MQ) return () => {};
  DESKTOP_SIDEBAR_MQ.addEventListener("change", callback);
  return () => DESKTOP_SIDEBAR_MQ.removeEventListener("change", callback);
}

function getDesktopSidebarSnapshot(): boolean {
  return DESKTOP_SIDEBAR_MQ ? DESKTOP_SIDEBAR_MQ.matches : false;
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
  const isDesktopSidebar = useSyncExternalStore(
    subscribeDesktopSidebar,
    getDesktopSidebarSnapshot,
    () => false
  );
  const [copyStatus, setCopyStatus] = useState<"idle" | "copied" | "failed">("idle");

  const [loadedLog, setLoadedLog] = useState<LoadedLogState | null>(null);
  const [logLoading, setLogLoading] = useState(false);
  const [logError, setLogError] = useState<string | null>(null);
  const [logFetchAttempt, setLogFetchAttempt] = useState(0);

  const [dsLogEnabled, setDsLogEnabled] = useState(false);
  const [loadedDsLog, setLoadedDsLog] = useState<LoadedLogState | null>(null);
  const [dsLogLoading, setDsLogLoading] = useState(false);
  const [dsLogError, setDsLogError] = useState<string | null>(null);
  const [dsLogFetchAttempt, setDsLogFetchAttempt] = useState(0);

  const [sourceStatus, setSourceStatus] = useState<SourceStatus | null>(null);
  const [studioError, setStudioError] = useState<string | null>(null);
  const [studioUpdateAvailable, setStudioUpdateAvailable] = useState(false);
  const [timeRange, setTimeRange] = useState<{ start: number; end: number } | null>(null);

  const [syncEnabled, setSyncEnabled] = useState(true);
  const [syncedCameraPath, setSyncedCameraPath] = useState<string | null>(null);
  const [offsetsByVideo, setOffsetsByVideo] = useState<Record<string, number>>({});
  const [offsetDraft, setOffsetDraft] = useState("0");

  const initialUrlParamsRef = useRef<PortalUrlParams>(
    parsePortalUrlParams(typeof window !== "undefined" ? window.location.search : "")
  );
  const appliedInitialEventRef = useRef(false);
  const appliedInitialMatchRef = useRef(false);
  const pendingSeekTimeRef = useRef<number | null>(initialUrlParamsRef.current.t ?? null);

  const studioRef = useRef<StudioEmbed | undefined>(undefined);
  const syncVideoElRef = useRef<HTMLVideoElement | null>(null);
  const primarySyncVideoRef = useRef<boolean>(false);
  const authAbortRef = useRef<AbortController | null>(null);
  const eventsAbortRef = useRef<AbortController | null>(null);
  const matchesAbortRef = useRef<AbortController | null>(null);
  const logAbortRef = useRef<AbortController | null>(null);
  const dsLogAbortRef = useRef<AbortController | null>(null);
  const activeDsLogPathRef = useRef<string>("");
  const selectedEventRef = useRef<string>("");
  const selectedMatchRef = useRef<PortalMatchSummary | null>(null);
  const selectedLogPathRef = useRef<string>("");
  const splitViewRef = useRef(splitView);
  const activeTabRef = useRef<ActiveTab>(activeTab);
  const pendingRefreshEventRef = useRef<string | null>(null);
  const syncEnabledRef = useRef(true);
  const offsetsByVideoRef = useRef<Record<string, number>>({});
  const videoOffsetRef = useRef(0);
  const timeRangeRef = useRef<{ start: number; end: number } | null>(null);
  const lastStudioPlaybackRef = useRef<PlaybackState | null>(null);
  const pendingStudioSyncVideoTimeRef = useRef<number | null>(null);
  const pendingCameraSyncRef = useRef(false);
  const lastSyncOriginRef = useRef<{ source: "video" | "studio"; at: number } | null>(null);
  const lastVideoPushAtRef = useRef(0);
  const copyTimeoutRef = useRef<number | null>(null);
  const sessionEpochRef = useRef(0);
  const isMountedRef = useRef(true);

  const currentLogs = useMemo(() => getWpilogFiles(selectedMatch), [selectedMatch]);
  const currentRobotLogs = useMemo(() => getRobotWpilogFiles(selectedMatch), [selectedMatch]);
  const currentDsLogs = useMemo(() => getDsWpilogFiles(selectedMatch), [selectedMatch]);
  const primaryDsLog = currentDsLogs[0] ?? null;
  const primaryDsLogPath =
    selectedMatch && primaryDsLog
      ? `${selectedMatch.event_dir}/${selectedMatch.match_dir}/${primaryDsLog.relative_path}`
      : "";
  const selectedLogIsRobot =
    Boolean(selectedMatch) &&
    Boolean(selectedLogPath) &&
    currentRobotLogs.some(
      (l) => `${selectedMatch!.event_dir}/${selectedMatch!.match_dir}/${l.relative_path}` === selectedLogPath
    );
  const canAttachDsLog = Boolean(selectedMatch) && selectedLogIsRobot && Boolean(primaryDsLogPath);
  const currentFieldVideos = useMemo(
    () => selectedMatch?.files.filter((f) => f.category === "field_video") ?? [],
    [selectedMatch]
  );
  const currentLimelights = useMemo(
    () => selectedMatch?.files.filter((f) => f.category === "limelight_video") ?? [],
    [selectedMatch]
  );
  const playableVideos = useMemo(() => getPlayableMatchVideos(selectedMatch), [selectedMatch]);
  const primarySyncVideo = useMemo(
    () => resolveSyncedCamera(selectedMatch, syncedCameraPath),
    [selectedMatch, syncedCameraPath]
  );
  const defaultSyncCamPath = playableVideos.all[0]?.relative_path;

  const syncVideoKey =
    selectedMatch && primarySyncVideo
      ? `${selectedMatch.bundle_id}:${primarySyncVideo.relative_path}`
      : "";
  const defaultVideoOffset = primarySyncVideo?.title_card_seconds ?? 0;
  const videoOffsetSec =
    syncVideoKey && Object.hasOwn(offsetsByVideo, syncVideoKey)
      ? offsetsByVideo[syncVideoKey]
      : defaultVideoOffset;

  useEffect(() => {
    selectedEventRef.current = selectedEvent;
  }, [selectedEvent]);

  useEffect(() => {
    selectedMatchRef.current = selectedMatch;
  }, [selectedMatch]);

  useEffect(() => {
    selectedLogPathRef.current = selectedLogPath;
  }, [selectedLogPath]);

  useEffect(() => {
    splitViewRef.current = splitView;
  }, [splitView]);

  useEffect(() => {
    activeTabRef.current = activeTab;
  }, [activeTab]);

  useEffect(() => {
    syncEnabledRef.current = syncEnabled;
  }, [syncEnabled]);

  useEffect(() => {
    offsetsByVideoRef.current = offsetsByVideo;
  }, [offsetsByVideo]);

  useEffect(() => {
    videoOffsetRef.current = videoOffsetSec;
  }, [videoOffsetSec]);

  useEffect(() => {
    primarySyncVideoRef.current = Boolean(primarySyncVideo);
  }, [primarySyncVideo]);

  useEffect(() => {
    timeRangeRef.current = timeRange;
  }, [timeRange]);

  useEffect(() => {
    activeDsLogPathRef.current = dsLogEnabled && canAttachDsLog ? primaryDsLogPath : "";
  }, [dsLogEnabled, canAttachDsLog, primaryDsLogPath]);

  const applyPendingCameraSync = useCallback((video: HTMLVideoElement | null) => {
    if (!pendingCameraSyncRef.current) return;
    if (!syncEnabledRef.current || !timeRangeRef.current || !lastStudioPlaybackRef.current) {
      pendingCameraSyncRef.current = false;
      return;
    }
    if (!video || video.readyState === 0) return;
    const rawVideoTime =
      lastStudioPlaybackRef.current.time - timeRangeRef.current.start + videoOffsetRef.current;
    const target =
      Number.isFinite(video.duration) && video.duration > 0
        ? Math.min(Math.max(0, rawVideoTime), video.duration)
        : Math.max(0, rawVideoTime);
    video.currentTime = target;
    lastSyncOriginRef.current = { source: "studio", at: performance.now() };
    pendingCameraSyncRef.current = false;
  }, []);

  useEffect(() => {
    const resolved =
      syncVideoKey && Object.hasOwn(offsetsByVideoRef.current, syncVideoKey)
        ? offsetsByVideoRef.current[syncVideoKey]
        : defaultVideoOffset;
    videoOffsetRef.current = resolved;
    setOffsetDraft(String(resolved));
    lastSyncOriginRef.current = null;
    lastVideoPushAtRef.current = 0;
  }, [syncVideoKey, defaultVideoOffset]);

  useEffect(() => {
    if (!syncVideoKey) {
      pendingCameraSyncRef.current = false;
      return;
    }
    applyPendingCameraSync(syncVideoElRef.current);
  }, [syncVideoKey, applyPendingCameraSync]);

  useEffect(() => {
    return () => {
      if (copyTimeoutRef.current !== null) {
        window.clearTimeout(copyTimeoutRef.current);
      }
    };
  }, []);

  const resetDsLogState = useCallback(() => {
    dsLogAbortRef.current?.abort();
    dsLogAbortRef.current = null;
    activeDsLogPathRef.current = "";
    setDsLogEnabled(false);
    setLoadedDsLog(null);
    setDsLogLoading(false);
    setDsLogError(null);
  }, []);

  const clearTelemetryState = useCallback(() => {
    logAbortRef.current?.abort();
    resetDsLogState();
    setLoadedLog(null);
    setLogLoading(false);
    setLogError(null);
    setSourceStatus(null);
    setStudioError(null);
    setStudioUpdateAvailable(false);
    setTimeRange(null);
    timeRangeRef.current = null;
    lastStudioPlaybackRef.current = null;
    pendingStudioSyncVideoTimeRef.current = null;
    pendingCameraSyncRef.current = false;
    lastSyncOriginRef.current = null;
    lastVideoPushAtRef.current = 0;
  }, [resetDsLogState]);

  const redirectToLogin = useCallback(() => {
    eventsAbortRef.current?.abort();
    matchesAbortRef.current?.abort();
    clearTelemetryState();
    setAuthRequired(true);
    setAuthorized(false);
    setAuthChecked(true);
    setLoadingEvents(false);
    setLoadingMatches(false);
  }, [clearTelemetryState]);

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
        let resolvedEvent =
          currentEv && nextEvents.includes(currentEv) ? currentEv : (nextEvents[0] ?? "");

        if (!appliedInitialEventRef.current) {
          appliedInitialEventRef.current = true;
          const requestedEvent = initialUrlParamsRef.current.event;
          if (requestedEvent) {
            if (nextEvents.includes(requestedEvent)) {
              resolvedEvent = requestedEvent;
            } else {
              // Requested event was not found; avoid applying match-level deep-link params to a fallback event.
              appliedInitialMatchRef.current = true;
              pendingSeekTimeRef.current = null;
            }
          }
        }

        if (resolvedEvent !== currentEv) {
          if (options?.refresh && resolvedEvent) {
            pendingRefreshEventRef.current = resolvedEvent;
          }
          selectedEventRef.current = resolvedEvent;
          setSelectedEvent(resolvedEvent);
        }
        if (!resolvedEvent) {
          matchesAbortRef.current?.abort();
          setLoadingMatches(false);
          setMatches([]);
          selectedMatchRef.current = null;
          setSelectedMatch(null);
          selectedLogPathRef.current = "";
          setSelectedLogPath("");
          resetDsLogState();
          setSyncedCameraPath(null);
          primarySyncVideoRef.current = false;
          pendingStudioSyncVideoTimeRef.current = null;
          pendingCameraSyncRef.current = false;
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
    [redirectToLogin, resetDsLogState]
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
          const isInitialMatchLoad = !appliedInitialMatchRef.current;
          const initialParams = initialUrlParamsRef.current;
          const requestedMatch = isInitialMatchLoad ? initialParams.match : undefined;
          const deepLinkedMatch = requestedMatch
            ? findMatchByParam(nextMatches, requestedMatch)
            : null;
          const preserved =
            options?.preserveSelection && prevMatch
              ? (nextMatches.find((m) => m.bundle_id === prevMatch.bundle_id) ?? null)
              : null;
          const nextMatch = deepLinkedMatch ?? preserved ?? nextMatches[0];
          if (!prevMatch || prevMatch.bundle_id !== nextMatch.bundle_id) {
            resetDsLogState();
          }
          selectedMatchRef.current = nextMatch;
          setSelectedMatch(nextMatch);

          if (isInitialMatchLoad) {
            appliedInitialMatchRef.current = true;
            const matchedRequested = !requestedMatch || Boolean(deepLinkedMatch);
            if (matchedRequested) {
              if (initialParams.tab) {
                activeTabRef.current = initialParams.tab;
                setActiveTab(initialParams.tab);
              }
              if (initialParams.split !== undefined) {
                splitViewRef.current = initialParams.split;
                setSplitView(initialParams.split);
              }
              const resolvedCam = resolveSyncedCamera(nextMatch, initialParams.cam);
              const matchedCam =
                Boolean(resolvedCam) &&
                (!initialParams.cam || resolvedCam!.relative_path === initialParams.cam);
              primarySyncVideoRef.current = Boolean(resolvedCam);
              if (
                initialParams.cam &&
                resolvedCam &&
                resolvedCam.relative_path === initialParams.cam
              ) {
                setSyncedCameraPath(resolvedCam.relative_path);
              }
              if (initialParams.offset !== undefined && resolvedCam && matchedCam) {
                const roundedOffset = roundOffsetSec(initialParams.offset);
                const key = `${nextMatch.bundle_id}:${resolvedCam.relative_path}`;
                const nextOffsets = { ...offsetsByVideoRef.current, [key]: roundedOffset };
                offsetsByVideoRef.current = nextOffsets;
                setOffsetsByVideo(nextOffsets);
                videoOffsetRef.current = roundedOffset;
                setOffsetDraft(String(roundedOffset));
              }
            } else {
              pendingSeekTimeRef.current = null;
              pendingStudioSyncVideoTimeRef.current = null;
              primarySyncVideoRef.current = Boolean(resolveSyncedCamera(nextMatch, null));
            }
          }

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
          selectedLogPathRef.current = nextLogPath;
          setSelectedLogPath(nextLogPath);
        } else {
          selectedMatchRef.current = null;
          setSelectedMatch(null);
          selectedLogPathRef.current = "";
          setSelectedLogPath("");
          resetDsLogState();
          setSyncedCameraPath(null);
          primarySyncVideoRef.current = false;
          pendingStudioSyncVideoTimeRef.current = null;
          pendingCameraSyncRef.current = false;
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
    [redirectToLogin, resetDsLogState]
  );

  const checkAuthAndLoad = useCallback(
    async (options?: { signal?: AbortSignal; isCancelled?: () => boolean }) => {
      const epoch = sessionEpochRef.current;
      let localController: AbortController | null = null;
      const signal =
        options?.signal ??
        (() => {
          authAbortRef.current?.abort();
          localController = new AbortController();
          authAbortRef.current = localController;
          return localController.signal;
        })();
      const isStale = () =>
        Boolean(options?.isCancelled?.()) ||
        signal.aborted ||
        !isMountedRef.current ||
        sessionEpochRef.current !== epoch;

      setAuthChecked(false);
      setEventsError(null);
      try {
        const resp = await fetch("/api/auth", { signal });
        if (isStale()) return;
        if (!resp.ok) {
          setAuthRequired(true);
          setAuthorized(false);
          setAuthChecked(true);
          return;
        }
        const data = (await resp.json()) as { authRequired: boolean; authorized: boolean };
        if (isStale()) return;
        setAuthRequired(Boolean(data.authRequired));
        setAuthorized(Boolean(data.authorized));
        setAuthChecked(true);
        if (!data.authorized) return;
      } catch (err) {
        if (isAbortError(err) || isStale()) return;
        setAuthChecked(true);
        setAuthorized(false);
        setEventsError("Unable to reach the Match Portal server.");
        return;
      } finally {
        if (localController && authAbortRef.current === localController) {
          authAbortRef.current = null;
        }
      }

      if (isStale()) return;
      await loadEvents();
    },
    [loadEvents]
  );

  useEffect(() => {
    isMountedRef.current = true;
    let cancelled = false;
    const controller = new AbortController();
    authAbortRef.current = controller;
    void checkAuthAndLoad({
      signal: controller.signal,
      isCancelled: () => cancelled,
    });
    return () => {
      cancelled = true;
      isMountedRef.current = false;
      controller.abort();
      if (authAbortRef.current === controller) {
        authAbortRef.current = null;
      }
      eventsAbortRef.current?.abort();
      matchesAbortRef.current?.abort();
      logAbortRef.current?.abort();
      dsLogAbortRef.current?.abort();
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

  // Fetch the selected log on the same origin (carrying the HttpOnly session cookie) and pass its
  // ArrayBuffer to the embedded DogLog Studio iframe.
  useEffect(() => {
    if (!authorized || !selectedLogPath) {
      logAbortRef.current?.abort();
      setLoadedLog(null);
      setLogLoading(false);
      setLogError(null);
      setSourceStatus(null);
      setTimeRange(null);
      timeRangeRef.current = null;
      return;
    }

    logAbortRef.current?.abort();
    const controller = new AbortController();
    logAbortRef.current = controller;

    const filename = selectedLogPath.split("/").pop() ?? selectedLogPath;
    setLogLoading(true);
    setLogError(null);
    setSourceStatus(null);
    setTimeRange(null);
    timeRangeRef.current = null;

    fetch(encodeLogPathUrl(selectedLogPath), { signal: controller.signal })
      .then(async (resp) => {
        if (controller.signal.aborted) return;
        if (resp.status === 401) {
          redirectToLogin();
          return;
        }
        if (!resp.ok) {
          setLoadedLog(null);
          setLogError(`Failed to load ${filename} (HTTP ${resp.status}).`);
          return;
        }
        const buffer = await resp.arrayBuffer();
        if (controller.signal.aborted) return;
        setLoadedLog({ path: selectedLogPath, filename, buffer });
      })
      .catch((err) => {
        if (isAbortError(err)) return;
        setLoadedLog(null);
        setLogError(`Unable to download ${filename}. Check your connection and try again.`);
      })
      .finally(() => {
        if (logAbortRef.current === controller) {
          setLogLoading(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [authorized, selectedLogPath, logFetchAttempt, redirectToLogin]);

  // Opt-in DS .wpilog attachment: fetched separately so failures never tear down the Robot log.
  useEffect(() => {
    if (!authorized || !dsLogEnabled || !canAttachDsLog || !primaryDsLogPath) {
      resetDsLogState();
      return;
    }

    dsLogAbortRef.current?.abort();
    const controller = new AbortController();
    dsLogAbortRef.current = controller;

    const rawFilename = primaryDsLogPath.split("/").pop() ?? primaryDsLogPath;
    const displayName = `DS · ${rawFilename}`;
    setDsLogLoading(true);
    setDsLogError(null);
    setLoadedDsLog(null);

    fetch(encodeLogPathUrl(primaryDsLogPath), { signal: controller.signal })
      .then(async (resp) => {
        if (controller.signal.aborted) return;
        if (resp.status === 401) {
          redirectToLogin();
          return;
        }
        if (!resp.ok) {
          setLoadedDsLog(null);
          setDsLogError(`Failed to load DS log ${rawFilename} (HTTP ${resp.status}).`);
          return;
        }
        const buffer = await resp.arrayBuffer();
        if (controller.signal.aborted) return;
        setLoadedDsLog({ path: primaryDsLogPath, filename: displayName, buffer });
      })
      .catch((err) => {
        if (controller.signal.aborted || isAbortError(err)) return;
        setLoadedDsLog(null);
        setDsLogError(
          `Unable to download DS log ${rawFilename}. Check your connection and try again.`
        );
      })
      .finally(() => {
        if (!controller.signal.aborted && dsLogAbortRef.current === controller) {
          setDsLogLoading(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [
    authorized,
    dsLogEnabled,
    canAttachDsLog,
    primaryDsLogPath,
    dsLogFetchAttempt,
    redirectToLogin,
    resetDsLogState,
  ]);

  // Keep the browser URL synchronized with current portal state once initial deep linking finishes.
  useEffect(() => {
    if (!authorized || !appliedInitialMatchRef.current) return;
    if (typeof window === "undefined") return;
    const timer = window.setTimeout(() => {
      const hasMatchingSelectedMatch =
        Boolean(selectedMatch) && selectedMatch!.event_dir === selectedEvent;
      const shareCam =
        hasMatchingSelectedMatch &&
        primarySyncVideo &&
        primarySyncVideo.relative_path !== defaultSyncCamPath
          ? primarySyncVideo.relative_path
          : undefined;
      const nextUrl =
        buildPortalShareUrl(
          window.location.pathname,
          {
            event: selectedEvent || undefined,
            match: hasMatchingSelectedMatch ? selectedMatch!.bundle_id : undefined,
            tab: activeTab,
            split: splitView,
            cam: hasMatchingSelectedMatch ? shareCam : undefined,
            t: pendingSeekTimeRef.current ?? undefined,
            offset: hasMatchingSelectedMatch ? videoOffsetSec : undefined,
          },
          hasMatchingSelectedMatch ? defaultVideoOffset : 0
        ) + window.location.hash;
      const currentRelative = `${window.location.pathname}${window.location.search}${window.location.hash}`;
      if (nextUrl !== currentRelative) {
        safeReplaceUrl(nextUrl);
      }
    }, 150);
    return () => {
      window.clearTimeout(timer);
    };
  }, [
    authorized,
    selectedEvent,
    selectedMatch,
    activeTab,
    splitView,
    primarySyncVideo,
    defaultSyncCamPath,
    videoOffsetSec,
    defaultVideoOffset,
  ]);

  const robotSource = useMemo<EmbedSource | null>(() => {
    if (!loadedLog || loadedLog.path !== selectedLogPath) return null;
    return {
      id: loadedLog.path,
      name: loadedLog.filename,
      data: loadedLog.buffer,
    };
  }, [loadedLog, selectedLogPath]);

  const embedSources = useMemo<EmbedSource[]>(() => {
    if (!robotSource) return [];
    if (
      dsLogEnabled &&
      canAttachDsLog &&
      loadedDsLog &&
      loadedDsLog.path === primaryDsLogPath
    ) {
      return [
        robotSource,
        { id: loadedDsLog.path, name: loadedDsLog.filename, data: loadedDsLog.buffer },
      ];
    }
    return [robotSource];
  }, [robotSource, dsLogEnabled, canAttachDsLog, loadedDsLog, primaryDsLogPath]);

  const pushVideoStateToStudio = useCallback(
    (
      video: HTMLVideoElement | null,
      options?: { bypassThrottle?: boolean; bypassCooldown?: boolean }
    ) => {
      if (!video || !syncEnabledRef.current || !timeRangeRef.current || !studioRef.current) return;
      const now = performance.now();
      const lastOrigin = lastSyncOriginRef.current;
      if (
        !options?.bypassCooldown &&
        lastOrigin?.source === "studio" &&
        now - lastOrigin.at < SYNC_COOLDOWN_MS
      ) {
        return;
      }
      if (!options?.bypassThrottle && now - lastVideoPushAtRef.current < SYNC_TIMEUPDATE_THROTTLE_MS) {
        return;
      }
      lastSyncOriginRef.current = { source: "video", at: now };
      lastVideoPushAtRef.current = now;
      const studioTime = timeRangeRef.current.start + (video.currentTime - videoOffsetRef.current);
      void studioRef.current.setPlayback({
        time: studioTime,
        playing: !video.paused && !video.ended,
        rate: video.playbackRate || 1,
      });
    },
    []
  );

  const handleSyncedVideoLoadedMetadata = useCallback(
    (video: HTMLVideoElement) => {
      const pendingT = pendingSeekTimeRef.current;
      if (pendingT !== null) {
        const clamped =
          Number.isFinite(video.duration) && video.duration > 0
            ? Math.min(Math.max(0, pendingT), video.duration)
            : Math.max(0, pendingT);
        video.currentTime = clamped;
        pendingSeekTimeRef.current = null;
        if (splitViewRef.current && syncEnabledRef.current) {
          if (timeRangeRef.current && studioRef.current) {
            pushVideoStateToStudio(video, { bypassThrottle: true, bypassCooldown: true });
          } else {
            pendingStudioSyncVideoTimeRef.current = clamped;
          }
        }
        return;
      }
      if (pendingCameraSyncRef.current) {
        applyPendingCameraSync(video);
      }
    },
    [pushVideoStateToStudio, applyPendingCameraSync]
  );

  const handleSyncedVideoError = useCallback(() => {
    pendingCameraSyncRef.current = false;
    if (pendingSeekTimeRef.current !== null) {
      const pendingT = pendingSeekTimeRef.current;
      pendingSeekTimeRef.current = null;
      if (splitViewRef.current && timeRangeRef.current && studioRef.current) {
        const studioTime = Math.min(
          timeRangeRef.current.end,
          timeRangeRef.current.start + pendingT
        );
        void studioRef.current.setPlayback({ time: studioTime, playing: false, rate: 1 });
      }
    }
  }, []);

  const handleStudioPlaybackChange = useCallback((pb: PlaybackState) => {
    lastStudioPlaybackRef.current = pb;
    if (!syncEnabledRef.current) return;
    const video = syncVideoElRef.current;
    const range = timeRangeRef.current;
    if (!video || !range) return;

    const now = performance.now();
    const lastOrigin = lastSyncOriginRef.current;
    if (lastOrigin?.source === "video" && now - lastOrigin.at < SYNC_COOLDOWN_MS) {
      return;
    }

    const rawVideoTime = pb.time - range.start + videoOffsetRef.current;
    const targetVideoTime =
      Number.isFinite(video.duration) && video.duration > 0
        ? Math.min(Math.max(0, rawVideoTime), video.duration)
        : Math.max(0, rawVideoTime);

    const needsSeek = Math.abs(video.currentTime - targetVideoTime) > SYNC_SEEK_EPSILON_SEC;
    const needsRate = pb.rate > 0 && Math.abs(video.playbackRate - pb.rate) > 0.01;
    const needsPlayState = pb.playing !== !video.paused;
    if (!needsSeek && !needsRate && !needsPlayState) return;

    lastSyncOriginRef.current = { source: "studio", at: now };
    if (needsRate) {
      video.playbackRate = pb.rate;
    }
    if (needsSeek) {
      video.currentTime = targetVideoTime;
    }
    if (pb.playing && video.paused) {
      void video.play().catch(() => {});
    } else if (!pb.playing && !video.paused) {
      video.pause();
    }
  }, []);

  const handleStudioTimeRangeChange = useCallback((range: EmbedEvents["timerange"]) => {
    setTimeRange(range);
    timeRangeRef.current = range;
    if (!range || !studioRef.current) return;
    if (pendingStudioSyncVideoTimeRef.current !== null) {
      const vTime = pendingStudioSyncVideoTimeRef.current;
      pendingStudioSyncVideoTimeRef.current = null;
      if (syncEnabledRef.current) {
        const now = performance.now();
        lastSyncOriginRef.current = { source: "video", at: now };
        lastVideoPushAtRef.current = now;
        const video = syncVideoElRef.current;
        const liveVideoTime =
          video && video.readyState >= 1 && Number.isFinite(video.currentTime)
            ? video.currentTime
            : vTime;
        void studioRef.current.setPlayback({
          time: range.start + (liveVideoTime - videoOffsetRef.current),
          playing: video ? !video.paused && !video.ended : false,
          rate: video?.playbackRate || 1,
        });
      }
      return;
    }
    const pendingT = pendingSeekTimeRef.current;
    if (pendingT !== null) {
      const hasMountedPlayableVideo =
        primarySyncVideoRef.current &&
        (splitViewRef.current ||
          activeTabRef.current === "field_video" ||
          activeTabRef.current === "limelight");
      if (!hasMountedPlayableVideo) {
        pendingSeekTimeRef.current = null;
        const studioTime = Math.min(range.end, range.start + pendingT);
        void studioRef.current.setPlayback({ time: studioTime, playing: false, rate: 1 });
      }
    }
  }, []);

  const handleStudioSourceChange = useCallback((status: SourceStatus) => {
    if (status.id === selectedLogPathRef.current) {
      setSourceStatus(status);
      return;
    }
    if (status.id === activeDsLogPathRef.current) {
      if (status.status === "error") {
        setDsLogError(`DogLog Studio failed to open DS log: ${status.error}`);
      } else if (status.status === "loaded") {
        setDsLogError(null);
      }
    }
  }, []);

  const handleStudioKey = useCallback((key: EmbedEvents["key"]) => {
    if (key.code !== "Space" && key.key !== " ") return;
    if (key.altKey || key.ctrlKey || key.metaKey) return;
    const video = syncVideoElRef.current;
    if (!video || !syncEnabledRef.current) return;
    if (video.paused || video.ended) {
      void video.play().catch(() => {});
    } else {
      video.pause();
    }
  }, []);

  const handleStudioUpdateAvailable = useCallback(() => {
    setStudioUpdateAvailable(true);
  }, []);

  const handleStudioReconnect = useCallback(() => {
    setStudioError(null);
  }, []);

  const handleStudioError = useCallback((err: EmbedEvents["error"]) => {
    setStudioError(err.message);
  }, []);

  const handleSelectSyncCamera = useCallback((relPath: string) => {
    pendingSeekTimeRef.current = null;
    pendingStudioSyncVideoTimeRef.current = null;
    pendingCameraSyncRef.current = true;
    setSyncedCameraPath(relPath);
    lastSyncOriginRef.current = null;
    lastVideoPushAtRef.current = 0;
  }, []);

  const updateVideoOffset = useCallback(
    (nextOffset: number) => {
      if (!syncVideoKey || !Number.isFinite(nextOffset)) return;
      const rounded = roundOffsetSec(nextOffset);
      const nextOffsets = { ...offsetsByVideoRef.current, [syncVideoKey]: rounded };
      offsetsByVideoRef.current = nextOffsets;
      setOffsetsByVideo(nextOffsets);
      videoOffsetRef.current = rounded;
      setOffsetDraft(String(rounded));
      if (syncVideoElRef.current) {
        pushVideoStateToStudio(syncVideoElRef.current, {
          bypassThrottle: true,
          bypassCooldown: true,
        });
      }
    },
    [syncVideoKey, pushVideoStateToStudio]
  );

  const handleOffsetDraftChange = useCallback(
    (next: string) => {
      setOffsetDraft(next);
      if (!syncVideoKey) return;
      const trimmed = next.trim();
      if (!trimmed || trimmed === "-" || trimmed === "." || trimmed === "-.") return;
      const parsed = Number(trimmed);
      if (!Number.isFinite(parsed)) return;
      const rounded = roundOffsetSec(parsed);
      const nextOffsets = { ...offsetsByVideoRef.current, [syncVideoKey]: rounded };
      offsetsByVideoRef.current = nextOffsets;
      setOffsetsByVideo(nextOffsets);
      videoOffsetRef.current = rounded;
      if (syncVideoElRef.current) {
        pushVideoStateToStudio(syncVideoElRef.current, {
          bypassThrottle: true,
          bypassCooldown: true,
        });
      }
    },
    [syncVideoKey, pushVideoStateToStudio]
  );

  const handleOffsetDraftBlur = useCallback(() => {
    setOffsetDraft(String(videoOffsetRef.current));
  }, []);

  const handleRefresh = useCallback(async () => {
    const prevEvent = selectedEventRef.current;
    const resolvedEvent = await loadEvents({ refresh: true });
    if (resolvedEvent && resolvedEvent === prevEvent) {
      await loadMatches(resolvedEvent, { refresh: true, preserveSelection: true });
    }
  }, [loadEvents, loadMatches]);

  const handleSelectEvent = (eventDir: string) => {
    appliedInitialEventRef.current = true;
    appliedInitialMatchRef.current = true;
    pendingSeekTimeRef.current = null;
    pendingStudioSyncVideoTimeRef.current = null;
    pendingCameraSyncRef.current = false;
    resetDsLogState();
    setSearch("");
    setSyncedCameraPath(null);
    selectedEventRef.current = eventDir;
    setSelectedEvent(eventDir);
  };

  const handleSelectMatch = (match: PortalMatchSummary) => {
    appliedInitialMatchRef.current = true;
    pendingSeekTimeRef.current = null;
    pendingStudioSyncVideoTimeRef.current = null;
    pendingCameraSyncRef.current = false;
    lastStudioPlaybackRef.current = null;
    resetDsLogState();
    selectedMatchRef.current = match;
    setSelectedMatch(match);
    setSyncedCameraPath(null);
    setDrawerOpen(false);
    const logs = getWpilogFiles(match);
    const firstLog = logs[0];
    const logRel = firstLog
      ? `${match.event_dir}/${match.match_dir}/${firstLog.relative_path}`
      : "";
    selectedLogPathRef.current = logRel;
    setSelectedLogPath(logRel);
  };

  const handleSelectLogFile = (logPath: string) => {
    lastStudioPlaybackRef.current = null;
    selectedLogPathRef.current = logPath;
    setSelectedLogPath(logPath);
    const match = selectedMatchRef.current;
    const isRobot =
      Boolean(match) &&
      getRobotWpilogFiles(match).some(
        (l) => `${match!.event_dir}/${match!.match_dir}/${l.relative_path}` === logPath
      );
    if (!isRobot) {
      resetDsLogState();
    }
  };

  const handleCopyLink = useCallback(async () => {
    if (!selectedMatch || typeof window === "undefined") return;
    const epoch = sessionEpochRef.current;
    const currentTime =
      syncVideoElRef.current && syncVideoElRef.current.currentTime > 0
        ? Math.round(syncVideoElRef.current.currentTime * 10) / 10
        : undefined;
    const shareCam =
      primarySyncVideo && primarySyncVideo.relative_path !== defaultSyncCamPath
        ? primarySyncVideo.relative_path
        : undefined;
    const url = buildPortalShareUrl(
      `${window.location.origin}${window.location.pathname}`,
      {
        event: selectedEvent || undefined,
        match: selectedMatch.bundle_id,
        tab: activeTab,
        split: splitView,
        cam: shareCam,
        t: currentTime,
        offset: videoOffsetSec,
      },
      defaultVideoOffset
    );

    let copied = false;
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(url);
        copied = true;
      } catch {
        copied = false;
      }
    }
    if (!isMountedRef.current || sessionEpochRef.current !== epoch) return;
    if (!copied && typeof document !== "undefined") {
      const textarea = document.createElement("textarea");
      textarea.value = url;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.top = "-9999px";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      try {
        copied = document.execCommand("copy");
      } catch {
        copied = false;
      } finally {
        document.body.removeChild(textarea);
      }
    }

    if (!isMountedRef.current || sessionEpochRef.current !== epoch) return;
    setCopyStatus(copied ? "copied" : "failed");
    if (copyTimeoutRef.current !== null) {
      window.clearTimeout(copyTimeoutRef.current);
    }
    copyTimeoutRef.current = window.setTimeout(() => {
      setCopyStatus("idle");
      copyTimeoutRef.current = null;
    }, 2000);
  }, [
    selectedMatch,
    selectedEvent,
    activeTab,
    splitView,
    primarySyncVideo,
    defaultSyncCamPath,
    videoOffsetSec,
    defaultVideoOffset,
  ]);

  const submitAccessCode = async (e: React.FormEvent<HTMLFormElement>) => {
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
    sessionEpochRef.current += 1;
    if (copyTimeoutRef.current !== null) {
      window.clearTimeout(copyTimeoutRef.current);
      copyTimeoutRef.current = null;
    }
    authAbortRef.current?.abort();
    eventsAbortRef.current?.abort();
    matchesAbortRef.current?.abort();
    clearTelemetryState();
    try {
      await fetch("/api/auth", { method: "DELETE" });
    } catch {
      // Clear local UI state even if the network request fails.
    }
    authAbortRef.current?.abort();
    eventsAbortRef.current?.abort();
    matchesAbortRef.current?.abort();
    logAbortRef.current?.abort();
    dsLogAbortRef.current?.abort();

    initialUrlParamsRef.current = {};
    appliedInitialEventRef.current = true;
    appliedInitialMatchRef.current = true;
    pendingSeekTimeRef.current = null;
    pendingStudioSyncVideoTimeRef.current = null;
    pendingCameraSyncRef.current = false;
    pendingRefreshEventRef.current = null;
    lastStudioPlaybackRef.current = null;
    primarySyncVideoRef.current = false;
    offsetsByVideoRef.current = {};
    videoOffsetRef.current = 0;
    syncEnabledRef.current = true;
    selectedEventRef.current = "";
    selectedMatchRef.current = null;
    selectedLogPathRef.current = "";
    activeTabRef.current = "telemetry";
    splitViewRef.current = false;

    setCopyStatus("idle");
    setSyncEnabled(true);
    setLoadingEvents(false);
    setLoadingMatches(false);
    setSubmittingAuth(false);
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
    setSearch("");
    setActiveTab("telemetry");
    setSplitView(false);
    setDrawerOpen(false);
    setSyncedCameraPath(null);
    setOffsetsByVideo({});
    setOffsetDraft("0");
    if (typeof window !== "undefined") {
      safeReplaceUrl(window.location.pathname);
    }
  };

  const filteredMatches = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return matches;
    return matches.filter((m) => {
      const formattedLabel = formatMatchDisplayLabel(m).toLowerCase();
      return (
        formattedLabel.includes(q) ||
        m.display_name.toLowerCase().includes(q) ||
        m.bundle_id.toLowerCase().includes(q) ||
        m.files.some((f) => f.original_filename.toLowerCase().includes(q))
      );
    });
  }, [matches, search]);

  // Avoid flashing the authenticated shell before /api/auth completes.
  if (!authChecked) {
    return <AuthCheckingView />;
  }

  if (authRequired && !authorized) {
    return (
      <PortalLoginForm
        accessCode={accessCode}
        onAccessCodeChange={setAccessCode}
        authError={authError}
        submitting={submittingAuth}
        onSubmit={submitAccessCode}
      />
    );
  }

  if (!authorized) {
    return <AuthErrorView message={eventsError} onRetry={() => void checkAuthAndLoad()} />;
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
                ·{" "}
                <span className="font-bold text-hig-ink-primary">
                  {formatMatchDisplayLabel(selectedMatch)}
                </span>
              </p>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <select
            value={selectedEvent}
            onChange={(e) => handleSelectEvent(e.target.value)}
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

          {selectedMatch && (
            <>
              <PressableButton
                onClick={() => void handleCopyLink()}
                aria-label={
                  copyStatus === "copied"
                    ? "Link copied"
                    : copyStatus === "failed"
                      ? "Copy link failed"
                      : "Copy link"
                }
                title={
                  copyStatus === "copied"
                    ? "Copied link to clipboard"
                    : copyStatus === "failed"
                      ? "Failed to copy link"
                      : "Copy shareable link"
                }
                className="inline-flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[14px] font-semibold text-hig-ink-secondary shadow-hig-control hig-hover-surface"
              >
                {copyStatus === "copied" ? (
                  <Check className="h-4 w-4 text-hig-ok-text" />
                ) : copyStatus === "failed" ? (
                  <AlertCircle className="h-4 w-4 text-hig-err-text" />
                ) : (
                  <Link2 className="h-4 w-4" />
                )}
                <span className="hidden sm:inline">
                  {copyStatus === "copied"
                    ? "Copied"
                    : copyStatus === "failed"
                      ? "Copy failed"
                      : "Copy link"}
                </span>
              </PressableButton>
              <span className="sr-only" aria-live="polite">
                {copyStatus === "copied"
                  ? "Link copied to clipboard."
                  : copyStatus === "failed"
                    ? "Failed to copy link to clipboard."
                    : ""}
              </span>
            </>
          )}

          <PressableButton
            onClick={() =>
              setSplitView((v) => {
                const next = !v;
                splitViewRef.current = next;
                return next;
              })
            }
            aria-pressed={splitView}
            className={`${splitView ? "inline-flex" : "hidden lg:inline-flex"} h-11 items-center gap-2 rounded-hig-control border px-4 text-[14px] font-semibold shadow-hig-control ${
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
        <MatchSidebar
          drawerOpen={drawerOpen}
          onCloseDrawer={() => setDrawerOpen(false)}
          search={search}
          onSearchChange={setSearch}
          eventsError={eventsError}
          matchesError={matchesError}
          onRetryEvents={() => void loadEvents({ refresh: true })}
          onRetryMatches={() =>
            selectedEvent &&
            void loadMatches(selectedEvent, { refresh: true, preserveSelection: true })
          }
          matches={filteredMatches}
          selectedMatch={selectedMatch}
          onSelectMatch={handleSelectMatch}
          loadingMatches={loadingMatches}
          selectedEvent={selectedEvent}
        />

        {/* Main Viewer */}
        <main className="flex min-w-0 flex-1 flex-col">
          {/* Segmented View Strip */}
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-hig-sep-hairline bg-hig-topbar/80 px-4 py-2.5">
            <div className="flex gap-1 overflow-x-auto rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1">
              {(
                [
                  ["telemetry", "Telemetry (DogLog)", Activity],
                  ["field_video", `Field Video (${currentFieldVideos.length})`, Film],
                  ["limelight", `Limelight (${currentLimelights.length})`, Camera],
                  ["files", `Files (${selectedMatch?.files.length ?? 0})`, FileCode2],
                ] as const
              ).map(([key, label, Icon]) => (
                <PressableButton
                  key={key}
                  pressedScale={0.975}
                  aria-pressed={activeTab === key && !splitView}
                  onClick={() => {
                    splitViewRef.current = false;
                    setSplitView(false);
                    activeTabRef.current = key;
                    setActiveTab(key);
                  }}
                  className={`inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control px-4 text-[14px] font-semibold hig-tabular ${
                    activeTab === key && !splitView
                      ? "bg-hig-brand text-hig-ink-inverse shadow-hig-control"
                      : "text-hig-ink-secondary hig-hover-row"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  <span>{label}</span>
                </PressableButton>
              ))}
            </div>

            {currentLogs.length > 1 &&
              selectedMatch &&
              (() => {
                const primaryDsLogIsLarge = Boolean(
                  primaryDsLog && primaryDsLog.size_bytes > DS_LOG_AUTO_LOAD_MAX_BYTES
                );
                const dsLogCountSuffix =
                  currentDsLogs.length > 1
                    ? ` (1 of ${currentDsLogs.length} DS logs; switch via dropdown)`
                    : "";
                const dsLogButtonDisabled = Boolean(logError) && !dsLogEnabled;
                const dsLogButtonTitle = dsLogButtonDisabled
                  ? "Load the robot log before attaching a DS log"
                  : dsLogError
                    ? `DS log failed (${primaryDsLog?.original_filename}) — click to remove`
                    : dsLogEnabled
                      ? `Remove DS log (${primaryDsLog?.original_filename})${dsLogCountSuffix}`
                      : primaryDsLogIsLarge && primaryDsLog
                        ? `Attach DS log (${primaryDsLog.original_filename}, ${formatBytes(primaryDsLog.size_bytes)} — large file)${dsLogCountSuffix}`
                        : `Attach DS log (${primaryDsLog?.original_filename}, ${formatBytes(primaryDsLog?.size_bytes ?? 0)})${dsLogCountSuffix}`;

                return (
                  <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
                    <select
                      value={selectedLogPath}
                      onChange={(e) => handleSelectLogFile(e.target.value)}
                      aria-label="Select log file"
                      className="h-11 min-w-0 max-w-full rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active hig-tabular sm:max-w-xs"
                    >
                      {currentLogs.map((l) => {
                        const full = `${selectedMatch.event_dir}/${selectedMatch.match_dir}/${l.relative_path}`;
                        return (
                          <option key={`${selectedMatch.bundle_id}:${l.relative_path}`} value={full}>
                            {isDsWpilogFile(l) ? `DS · ${l.original_filename}` : l.original_filename} (
                            {formatBytes(l.size_bytes)})
                          </option>
                        );
                      })}
                    </select>
                    {canAttachDsLog && (
                      <PressableButton
                        data-testid="toggle-ds-log"
                        disabled={dsLogButtonDisabled}
                        onClick={() => {
                          if (dsLogEnabled) {
                            resetDsLogState();
                          } else {
                            setDsLogError(null);
                            setDsLogEnabled(true);
                          }
                        }}
                        aria-pressed={dsLogEnabled}
                        aria-label={dsLogButtonTitle}
                        title={dsLogButtonTitle}
                        className={`inline-flex h-11 shrink-0 items-center gap-1.5 rounded-hig-control border px-3 font-mono text-[13px] font-semibold shadow-hig-control disabled:cursor-not-allowed disabled:opacity-50 ${
                          dsLogError
                            ? "border-hig-err-border bg-hig-surface-raised text-hig-err-text"
                            : dsLogEnabled
                              ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                              : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-secondary hig-hover-surface"
                        }`}
                      >
                        {dsLogLoading ? (
                          <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                        ) : dsLogError ? (
                          <AlertCircle className="h-3.5 w-3.5" />
                        ) : dsLogEnabled ? (
                          <Check className="h-3.5 w-3.5" />
                        ) : null}
                        <span>
                          {dsLogEnabled || dsLogError ? "DS Log" : "+ DS Log"}
                          {!dsLogEnabled && !dsLogError && primaryDsLogIsLarge && primaryDsLog
                            ? ` · ${formatBytes(primaryDsLog.size_bytes)}`
                            : ""}
                        </span>
                      </PressableButton>
                    )}
                  </div>
                );
              })()}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            <div
              className={
                selectedMatch && splitView
                  ? "grid h-full grid-cols-1 lg:grid-cols-2"
                  : "h-full"
              }
            >
              {/* Persistent DogLog Studio pane: stable JSX position so tab and splitView switches
                  never unmount or discard user dashboards. */}
              <div
                className={
                  showTelemetryPane
                    ? splitView
                      ? "relative flex h-full min-h-[420px] flex-col border-b border-hig-sep-hairline lg:border-b-0 lg:border-r"
                      : "relative flex h-full min-h-[480px] flex-col"
                    : "hidden"
                }
              >
                {studioUpdateAvailable && (
                  <div className="flex shrink-0 items-center justify-between gap-3 border-b border-hig-active-border bg-hig-active-surface px-4 py-2 text-[13px] text-hig-active-text">
                    <span className="font-semibold">A newer version of DogLog Studio is ready.</span>
                    <PressableButton
                      onClick={() => {
                        setStudioUpdateAvailable(false);
                        void studioRef.current?.applyUpdate();
                      }}
                      className="inline-flex h-8 items-center rounded-hig-sm bg-hig-brand px-3 text-[12px] font-bold text-hig-ink-inverse"
                    >
                      Apply update
                    </PressableButton>
                  </div>
                )}

                <div className="relative min-h-0 flex-1">
                  <StudioEmbedFrame
                    ref={studioRef}
                    url={DOGLOG_EMBED_URL}
                    options={DOGLOG_EMBED_OPTIONS}
                    sources={embedSources}
                    onPlaybackChange={handleStudioPlaybackChange}
                    onTimeRangeChange={handleStudioTimeRangeChange}
                    onSourceChange={handleStudioSourceChange}
                    onKey={handleStudioKey}
                    onUpdateAvailable={handleStudioUpdateAvailable}
                    onReconnect={handleStudioReconnect}
                    onError={handleStudioError}
                    className="h-full w-full border-0 bg-hig-canvas"
                  />

                  {(logLoading || dsLogLoading || sourceStatus?.status === "loading") && (
                    <div className="pointer-events-none absolute top-3 right-3 z-10 inline-flex items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface/95 px-3 py-2 font-mono text-[12px] font-semibold text-hig-ink-primary shadow-hig-card">
                      <RefreshCw className="h-3.5 w-3.5 animate-spin text-hig-active-text" />
                      <span>
                        {logLoading
                          ? "Downloading log…"
                          : dsLogLoading
                            ? "Downloading DS log…"
                            : sourceStatus?.status === "loading" &&
                                typeof sourceStatus.progress === "number"
                              ? `Parsing log (${Math.round(sourceStatus.progress * 100)}%)…`
                              : "Parsing log…"}
                      </span>
                    </div>
                  )}

                  {(logError || dsLogError || studioError || sourceStatus?.status === "error") && (
                    <div
                      role="alert"
                      className="absolute inset-x-4 bottom-4 z-10 mx-auto max-w-lg rounded-hig-card border border-hig-err-border bg-hig-surface/95 p-4 shadow-hig-overlay"
                    >
                      <div className="flex items-start gap-2.5">
                        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-hig-err-text" />
                        <div className="min-w-0 flex-1">
                          <p className="text-[13px] font-semibold text-hig-err-text">
                            {logError ||
                              studioError ||
                              (sourceStatus?.status === "error"
                                ? `DogLog Studio failed to open log: ${sourceStatus.error}`
                                : (dsLogError ?? ""))}
                          </p>
                          {dsLogError &&
                            Boolean(logError || studioError || sourceStatus?.status === "error") && (
                              <p className="mt-1 text-[12px] font-semibold text-hig-err-text">
                                {dsLogError}
                              </p>
                            )}
                          <div className="mt-3 flex flex-wrap gap-2">
                            {logError && (
                              <PressableButton
                                onClick={() => setLogFetchAttempt((n) => n + 1)}
                                className="inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-err-border bg-hig-surface-raised px-3 text-[12px] font-semibold text-hig-ink-primary"
                              >
                                <RefreshCw className="h-3.5 w-3.5" />
                                <span>Retry</span>
                              </PressableButton>
                            )}
                            {dsLogError && (
                              <>
                                <PressableButton
                                  onClick={() => setDsLogFetchAttempt((n) => n + 1)}
                                  className="inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-err-border bg-hig-surface-raised px-3 text-[12px] font-semibold text-hig-ink-primary"
                                >
                                  <RefreshCw className="h-3.5 w-3.5" />
                                  <span>
                                    {logError || studioError || sourceStatus?.status === "error"
                                      ? "Retry DS log"
                                      : "Retry"}
                                  </span>
                                </PressableButton>
                                <PressableButton
                                  onClick={resetDsLogState}
                                  className="inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[12px] font-semibold text-hig-ink-secondary"
                                >
                                  <span>Dismiss</span>
                                </PressableButton>
                              </>
                            )}
                            {selectedMatch &&
                              currentLogs.map((l) => (
                                <a
                                  key={`${selectedMatch.bundle_id}:${l.relative_path}`}
                                  href={encodeLogDownloadPathUrl(selectedMatch, l.relative_path)}
                                  download={l.original_filename}
                                  className="hig-pressable inline-flex h-9 items-center gap-1.5 rounded-hig-sm bg-hig-brand px-3 font-mono text-[12px] font-bold text-hig-ink-inverse"
                                >
                                  <Download className="h-3.5 w-3.5" />
                                  <span className="max-w-[200px] truncate">{l.original_filename}</span>
                                </a>
                              ))}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}

                  {selectedMatch && currentLogs.length === 0 && !logLoading && (
                    <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-6 text-center">
                      <div className="pointer-events-auto max-w-md rounded-hig-card border border-hig-sep-hairline bg-hig-surface/95 p-5 shadow-hig-card">
                        <p className="text-[14px] text-hig-ink-secondary">
                          No `.wpilog` or `.wpilogxz` robot log uploaded for{" "}
                          {formatMatchDisplayLabel(selectedMatch)} yet.
                        </p>
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {!selectedMatch ? (
                <div className="flex h-full items-center justify-center p-8 text-center text-[15px] text-hig-ink-tertiary">
                  {matchesError || eventsError ? (
                    <div
                      role={!isDesktopSidebar && !drawerOpen ? "alert" : undefined}
                      className="max-w-md rounded-hig-card border border-hig-err-border bg-hig-surface p-6 text-hig-ink-secondary shadow-hig-card"
                    >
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
                    "Select an event and match to inspect `.wpilog` / `.wpilogxz` telemetry and match video."
                  )}
                </div>
              ) : splitView ? (
                <SplitVideoPane
                  selectedMatch={selectedMatch}
                  selectedLogPath={selectedLogPath}
                  fieldVideos={currentFieldVideos}
                  limelightVideos={currentLimelights}
                  playableVideos={playableVideos.all}
                  primarySyncVideo={primarySyncVideo}
                  syncEnabled={syncEnabled}
                  onToggleSync={() =>
                    setSyncEnabled((v) => {
                      const next = !v;
                      syncEnabledRef.current = next;
                      return next;
                    })
                  }
                  onSelectSyncCamera={handleSelectSyncCamera}
                  offsetDraft={offsetDraft}
                  onOffsetDraftChange={handleOffsetDraftChange}
                  onOffsetDraftBlur={handleOffsetDraftBlur}
                  videoOffsetSec={videoOffsetSec}
                  defaultVideoOffset={defaultVideoOffset}
                  onNudgeOffset={(delta) => updateVideoOffset(videoOffsetSec + delta)}
                  onResetOffset={() => updateVideoOffset(defaultVideoOffset)}
                  syncVideoElRef={syncVideoElRef}
                  onPushVideoState={pushVideoStateToStudio}
                  onSyncedVideoLoadedMetadata={handleSyncedVideoLoadedMetadata}
                  onSyncedVideoError={handleSyncedVideoError}
                />
              ) : (
                <MatchMediaTabs
                  activeTab={activeTab}
                  selectedMatch={selectedMatch}
                  fieldVideos={currentFieldVideos}
                  limelightVideos={currentLimelights}
                  primarySyncVideo={primarySyncVideo}
                  syncVideoElRef={syncVideoElRef}
                  onSyncedVideoLoadedMetadata={handleSyncedVideoLoadedMetadata}
                  onSyncedVideoError={handleSyncedVideoError}
                />
              )}
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}

export default App;
