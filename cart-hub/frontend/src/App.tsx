import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, Check, X } from "lucide-react";
import { ArchiveView } from "./components/ArchiveView";
import { BrowseLogsModal } from "./components/BrowseLogsModal";
import { DriverStationView } from "./components/DriverStationView";
import { EventPickerModal } from "./components/EventPickerModal";
import { IconStatesPreview } from "./components/IconStatesPreview";
import { LiveView } from "./components/LiveView";
import { MatchKeypadModal } from "./components/MatchKeypadModal";
import { PickMediaModal } from "./components/PickMediaModal";
import { PressableButton } from "./components/PressableButton";
import { StagedTriageModal } from "./components/StagedTriageModal";
import { SystemView } from "./components/SystemView";
import {
  DsFeedbackOverlay,
  PitFeedbackOverlay,
  UsbFeedbackOverlay,
  type DsVisualState,
  type PitVisualState,
  type UsbVisualState,
} from "./components/TopBarControls";
import { TopNavBar, type CartViewTab } from "./components/TopNavBar";
import { UnsortedVaultModal } from "./components/UnsortedVaultModal";
import { DEMO_BUNDLES, DEMO_CONFIG, DEMO_DIAG, DEMO_STATUS } from "./demoData";
import { apiDelete, apiPost, apiPut } from "./api";
import type {
  CartConfig,
  CartLiveStatus,
  DiagnosticsSnapshot,
  MatchManifest,
  RecentArrival,
} from "./types";
import {
  formatBytes,
  formatMatchDisplayLabel,
  formatTime,
  limelightMp4Sibling,
  playCompletionChime,
} from "./utils";

function mapShuttleVisualState(status: CartLiveStatus | null): UsbVisualState {
  if (!status) return "missing";
  switch (status.shuttle_state) {
    case "synced":
      return "ready";
    case "syncing":
    case "ejecting":
      return "syncing";
    case "safe_to_pull":
      return "ejected";
    case "error":
      return "error";
    case "disconnected":
    default:
      return "missing";
  }
}

function mapPitVisualState(status: CartLiveStatus | null, pendingCount: number): PitVisualState {
  if (!status) return "offline";
  if (!status.pit_connected) return "offline";
  if (pendingCount > 0) return "pending";
  return "online";
}

function mapDsVisualState(status: CartLiveStatus | null): DsVisualState {
  if (!status?.ds_connected) return "none";
  if (status.ds_status === "error") return "error";
  if (
    status.ds_status === "syncing" ||
    status.ds_batch_in_progress ||
    (status.ds_pending_files ?? 0) > 0
  ) {
    return "syncing";
  }
  if (status.ds_status === "ready") return "ready";
  return "connected";
}

export function App() {
  const params = new URLSearchParams(window.location.search);
  const isDemo = params.get("demo") === "1";
  const initialTabParam = params.get("tab");
  const initialTab: CartViewTab =
    initialTabParam === "archive" || initialTabParam === "system"
      ? initialTabParam
      : "live";

  if (window.location.pathname.startsWith("/ds")) {
    return <DriverStationView />;
  }

  if (window.location.pathname.startsWith("/states") || params.get("view") === "states") {
    return <IconStatesPreview />;
  }

  const [tab, setTab] = useState<CartViewTab>(initialTab);
  const [status, setStatus] = useState<CartLiveStatus | null>(isDemo ? DEMO_STATUS : null);
  const [bundles, setBundles] = useState<MatchManifest[]>(isDemo ? DEMO_BUNDLES : []);
  const [selectedBundleId, setSelectedBundleId] = useState<string | null>(
    isDemo ? DEMO_BUNDLES[0].bundle_id : null
  );
  const [config, setConfig] = useState<CartConfig | null>(isDemo ? DEMO_CONFIG : null);
  const [diag, setDiag] = useState<DiagnosticsSnapshot | null>(isDemo ? DEMO_DIAG : null);
  const [refreshingBundles, setRefreshingBundles] = useState(false);
  const [checkingDiag, setCheckingDiag] = useState(false);

  const [usbPopoverOpen, setUsbPopoverOpen] = useState(false);
  const [pitPopoverOpen, setPitPopoverOpen] = useState(false);
  const [dsPopoverOpen, setDsPopoverOpen] = useState(false);
  const [recheckingPit, setRecheckingPit] = useState(false);
  const [showMatchKeypad, setShowMatchKeypad] = useState(false);
  const [reassignBundle, setReassignBundle] = useState<MatchManifest | null>(null);
  const [showBrowseLogs, setShowBrowseLogs] = useState(false);
  const [copyError, setCopyError] = useState<string | null>(null);
  const [showPickMedia, setShowPickMedia] = useState(false);
  const [selectedBundleDetail, setSelectedBundleDetail] = useState<MatchManifest | null>(null);
  const [selectedDetailPaths, setSelectedDetailPaths] = useState<Set<string>>(new Set());
  const [convertingPath, setConvertingPath] = useState<string | null>(null);
  const [convertError, setConvertError] = useState<string | null>(null);
  const [showEventPicker, setShowEventPicker] = useState(false);
  const [showStagedTriage, setShowStagedTriage] = useState(false);
  const [showUnsortedVault, setShowUnsortedVault] = useState(false);
  const [stagedCustomAssign, setStagedCustomAssign] = useState<{
    relativePaths: string[];
    initialLabel: string;
  } | null>(null);
  const [moveFileTarget, setMoveFileTarget] = useState<{
    bundleId: string;
    relativePaths: string[];
    eventCode: string;
    displayName: string;
    suggestedMatchLabel?: string | null;
  } | null>(null);
  const [toast, setToast] = useState<{ message: string; isError?: boolean } | null>(null);
  const [wsReconnecting, setWsReconnecting] = useState(false);
  const seenStagedIdsRef = useRef<Set<string>>(new Set());
  const toastTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  const showToast = useCallback((message: string, isError = false) => {
    setToast({ message, isError });
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      toastTimerRef.current = null;
      setToast(null);
    }, 4000);
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = null;
      }
    };
  }, []);

  const prevSafeRobotRef = useRef(false);
  const prevSafeMediaRef = useRef(false);
  const prevDebriefReadyRef = useRef(false);
  const prevShuttleStateRef = useRef<string | null>(null);

  const lastBundlesRawRef = useRef<string>("");
  const lastStatusKeyRef = useRef<string>("");
  const wsStatusSeqRef = useRef<number>(0);

  const handleNewStatus = useCallback((next: CartLiveStatus) => {
    if (!mountedRef.current) return;
    if (next.audio_chimes) {
      if (!prevSafeMediaRef.current && next.media_safe_to_unplug) {
        playCompletionChime("media");
      }
      if (!prevSafeRobotRef.current && next.robot_safe_to_power_off) {
        playCompletionChime("robot");
      }
      if (!prevDebriefReadyRef.current && next.debrief_any_ready) {
        playCompletionChime("debrief");
      }
    }
    // Surface confirmation toast automatically when shuttle finishes ejecting
    if (
      prevShuttleStateRef.current !== "safe_to_pull" &&
      next.shuttle_state === "safe_to_pull"
    ) {
      setUsbPopoverOpen(true);
    }
    prevShuttleStateRef.current = next.shuttle_state;
    prevSafeRobotRef.current = next.robot_safe_to_power_off;
    prevSafeMediaRef.current = next.media_safe_to_unplug;
    prevDebriefReadyRef.current = Boolean(next.debrief_any_ready);
    const comparableKey = JSON.stringify({ ...next, updated_at: "" });
    if (comparableKey !== lastStatusKeyRef.current) {
      lastStatusKeyRef.current = comparableKey;
      setStatus(next);
    }
    const currentStagedIds = new Set((next.staged_runs ?? []).map((r) => r.group_id));
    if (currentStagedIds.size === 0) {
      seenStagedIdsRef.current = new Set();
      setShowStagedTriage(false);
    } else if (
      next.robot_card_status === "transferring" ||
      next.ds_status === "syncing" ||
      Boolean(next.ds_batch_in_progress)
    ) {
      // Keep only still-present seen IDs; leave newly arrived staged runs unseen so
      // triage auto-opens cleanly as soon as robot and DS transfers finish.
      seenStagedIdsRef.current = new Set(
        Array.from(seenStagedIdsRef.current).filter((gid) => currentStagedIds.has(gid))
      );
    } else {
      let hasNewStaged = false;
      for (const gid of currentStagedIds) {
        if (!seenStagedIdsRef.current.has(gid)) {
          hasNewStaged = true;
          break;
        }
      }
      seenStagedIdsRef.current = currentStagedIds;
      if (hasNewStaged) {
        setShowStagedTriage(true);
      }
    }
  }, []);

  const refreshBundles = useCallback(async (manual = false) => {
    if (isDemo) return;
    if (manual) setRefreshingBundles(true);
    try {
      const resp = await fetch("/api/bundles");
      if (resp.ok) {
        const text = await resp.text();
        if (text === lastBundlesRawRef.current) return;
        lastBundlesRawRef.current = text;
        const list: MatchManifest[] = JSON.parse(text);
        setBundles(list);
        setSelectedBundleId((prev) =>
          prev && list.some((b) => b.bundle_id === prev) ? prev : list[0]?.bundle_id ?? null
        );
        setSelectedBundleDetail((prev) =>
          prev ? list.find((b) => b.bundle_id === prev.bundle_id) ?? null : null
        );
      }
    } catch {
      // ignore transient network errors
    } finally {
      if (manual) setRefreshingBundles(false);
    }
  }, [isDemo]);

  const refreshConfigAndDiag = useCallback(async () => {
    if (isDemo) return;
    setCheckingDiag(true);
    const seqAtStart = wsStatusSeqRef.current;
    try {
      const cfgPromise = fetch("/api/config")
        .then(async (resp) => {
          if (resp.ok && mountedRef.current) setConfig(await resp.json());
        })
        .catch(() => {});
      const diagPromise = fetch("/api/diagnostics")
        .then(async (resp) => {
          if (resp.ok && mountedRef.current) setDiag(await resp.json());
        })
        .catch(() => {});
      const statusPromise = fetch("/api/status")
        .then(async (resp) => {
          if (resp.ok && mountedRef.current && wsStatusSeqRef.current === seqAtStart) {
            handleNewStatus(await resp.json());
          }
        })
        .catch(() => {});
      await Promise.all([cfgPromise, diagPromise, statusPromise]);
    } catch {
      // ignore transient network errors
    } finally {
      if (mountedRef.current) setCheckingDiag(false);
    }
  }, [isDemo, handleNewStatus]);

  const handleRecheckPit = async () => {
    if (isDemo) return;
    setRecheckingPit(true);
    try {
      const next = await apiPost<CartLiveStatus>(
        "/api/pit/recheck",
        undefined,
        "Could not recheck Pit PC link."
      );
      handleNewStatus(next);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not recheck Pit PC link.", true);
    } finally {
      setRecheckingPit(false);
    }
  };

  useEffect(() => {
    if (isDemo) return;
    let active = true;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;
    let heartbeatTimer: number | null = null;
    let watchdogTimer: number | null = null;
    let lastMessageAt = Date.now();

    const clearSocketTimers = () => {
      if (heartbeatTimer !== null) {
        window.clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
      if (watchdogTimer !== null) {
        window.clearInterval(watchdogTimer);
        watchdogTimer = null;
      }
    };

    const connectWs = () => {
      if (!active) return;
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/status`);
      ws.onopen = () => {
        if (!active) return;
        lastMessageAt = Date.now();
        setWsReconnecting(false);
        clearSocketTimers();
        heartbeatTimer = window.setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            try {
              ws.send("ping");
            } catch {
              ws.close();
            }
          }
        }, 10_000);
        watchdogTimer = window.setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN && Date.now() - lastMessageAt > 24_000) {
            ws.close();
          }
        }, 5_000);
      };
      ws.onmessage = (ev) => {
        if (!active) return;
        lastMessageAt = Date.now();
        if (ev.data === "pong") return;
        try {
          const next = JSON.parse(ev.data);
          wsStatusSeqRef.current += 1;
          handleNewStatus(next);
        } catch {
          // ignore malformed payload
        }
      };
      ws.onclose = () => {
        clearSocketTimers();
        if (active) {
          setWsReconnecting(true);
          reconnectTimer = window.setTimeout(connectWs, 2000);
        }
      };
    };

    const initSeq = wsStatusSeqRef.current;
    fetch("/api/status")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && active && wsStatusSeqRef.current === initSeq) handleNewStatus(d);
      })
      .catch(() => {});

    connectWs();
    void refreshBundles();
    void refreshConfigAndDiag();
    const onVisibility = () => {
      if (!document.hidden) void refreshBundles();
    };
    const archiveTimer = window.setInterval(() => {
      if (!document.hidden) void refreshBundles();
    }, 5000);
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      active = false;
      clearSocketTimers();
      ws?.close();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      window.clearInterval(archiveTimer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [isDemo, handleNewStatus, refreshBundles, refreshConfigAndDiag]);

  useEffect(() => {
    if (!usbPopoverOpen && !pitPopoverOpen && !dsPopoverOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setUsbPopoverOpen(false);
        setPitPopoverOpen(false);
        setDsPopoverOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [usbPopoverOpen, pitPopoverOpen, dsPopoverOpen]);

  const handleSetMatch = async (matchLabel: string, eventCode: string) => {
    if (isDemo) {
      setStatus((prev) =>
        prev
          ? {
              ...prev,
              event_code: eventCode,
              session: { ...prev.session, display_name: matchLabel, event_code: eventCode },
            }
          : prev
      );
      return;
    }
    try {
      await apiPost(
        "/api/session/match",
        { match_label: matchLabel, event_code: eventCode },
        "Could not set active match."
      );
      await refreshBundles();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not set active match.", true);
      throw err;
    }
  };

  const handleReassignBundle = async (matchLabel: string, eventCode: string) => {
    if (!reassignBundle) return;
    if (!isDemo) {
      try {
        await apiPost(
          `/api/bundles/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`,
          { match_label: matchLabel, event_code: eventCode },
          "Could not reassign bundle."
        );
      } catch (err) {
        showToast(err instanceof Error ? err.message : "Could not reassign bundle.", true);
        throw err;
      }
    }
    setReassignBundle(null);
    setSelectedBundleDetail(null);
    await refreshBundles();
  };

  const handleConvertAvi = async (relativePath: string) => {
    if (!selectedBundleDetail || convertingPath) return;
    if (isDemo) {
      const target = selectedBundleDetail.files.find(
        (f) => f.relative_path === relativePath
      );
      showToast(
        target?.category === "limelight_video"
          ? "Queued Limelight .avi → .mp4 conversion (demo)"
          : "Queued video conversion to H.264 .mp4 (demo)"
      );
      setSelectedBundleDetail(null);
      return;
    }
    setConvertingPath(relativePath);
    setConvertError(null);
    try {
      const data = await apiPost<{
        queued?: boolean;
        already_converted?: boolean;
        already_queued?: boolean;
      }>(
        `/api/bundles/${encodeURIComponent(selectedBundleDetail.bundle_id)}/transcode`,
        { relative_path: relativePath },
        "Could not start the conversion."
      );
      if (data?.already_converted) {
        showToast("Already playable H.264 .mp4 — no conversion needed.");
      } else if (data?.already_queued) {
        showToast("Conversion is already queued.");
      } else {
        showToast("Queued video conversion to H.264 .mp4.");
      }
      // `already_converted` / `already_queued` are no-op successes, so every OK response
      // closes the dialog and refreshes the archive.
      setSelectedBundleDetail(null);
      await refreshBundles();
    } catch (err) {
      setConvertError(
        err instanceof Error ? err.message : "Could not start the conversion."
      );
    } finally {
      setConvertingPath(null);
    }
  };

  const handleEjectShuttle = async () => {
    if (isDemo) {
      setStatus((prev) => (prev ? { ...prev, shuttle_state: "safe_to_pull" } : prev));
      return;
    }
    try {
      await apiPost("/api/shuttle/eject", undefined, "Could not eject USB shuttle.");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not eject USB shuttle.", true);
    }
  };

  const handleSelectEvent = async (eventCode: string, seasonYear?: number) => {
    if (isDemo) return;
    try {
      await apiPost(
        "/api/session/event",
        { event_code: eventCode, season_year: seasonYear },
        "Could not switch active event."
      );
      await refreshConfigAndDiag();
      await refreshBundles();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not switch active event.", true);
      throw err;
    }
  };

  const handleDismissArrival = async (arrivalId: string) => {
    if (isDemo) return;
    try {
      await apiPost(
        `/api/arrivals/${encodeURIComponent(arrivalId)}/dismiss`,
        undefined,
        "Could not dismiss arrival notice."
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not dismiss arrival notice.", true);
    }
  };

  const handleAssignStagedPaths = async (
    relativePaths: string[],
    targetMode: "active" | "match" | "test" | "unsorted",
    options?: {
      matchLabel?: string;
      eventCode?: string;
      switchActiveMatch?: boolean;
      alsoMoveRecentFromBundleId?: string;
      alsoMoveRecentPaths?: string[];
    }
  ) => {
    if (isDemo) return;
    try {
      await apiPost(
        "/api/staging/assign",
        {
          relative_paths: relativePaths,
          target_mode: targetMode,
          match_label: options?.matchLabel ?? null,
          event_code: options?.eventCode ?? null,
          switch_active_match: Boolean(options?.switchActiveMatch),
          also_move_recent_from_bundle_id: options?.alsoMoveRecentFromBundleId ?? null,
          also_move_recent_paths: options?.alsoMoveRecentPaths ?? null,
        },
        "Could not assign staged files."
      );
      await refreshBundles();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not assign staged files.", true);
      throw err;
    }
  };

  const handleParkRemainingStaged = async () => {
    if (isDemo) return;
    try {
      await apiPost(
        "/api/staging/park-remaining",
        undefined,
        "Could not park remaining staged files."
      );
      await refreshBundles();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not park remaining staged files.",
        true
      );
      throw err;
    }
  };

  const handleMoveFile = async (matchLabel: string, eventCode: string) => {
    if (!moveFileTarget || isDemo) return;
    const paths = moveFileTarget.relativePaths;
    try {
      if (paths.length === 1) {
        await apiPost(
          `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-file`,
          {
            relative_path: paths[0],
            match_label: matchLabel,
            event_code: eventCode,
          },
          "Could not move file."
        );
      } else {
        await apiPost(
          `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-files`,
          {
            relative_paths: paths,
            match_label: matchLabel,
            event_code: eventCode,
          },
          "Could not move files."
        );
      }
      setMoveFileTarget(null);
      setSelectedDetailPaths(new Set());
      await refreshBundles();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not move file(s).", true);
      throw err;
    }
  };

  const handleMoveFileToTestRun = async () => {
    if (!moveFileTarget || isDemo) return;
    const paths = moveFileTarget.relativePaths;
    try {
      if (paths.length === 1) {
        await apiPost(
          `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-file`,
          {
            relative_path: paths[0],
            bundle_kind: "test",
          },
          "Could not move file to Test Run."
        );
      } else {
        await apiPost(
          `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-files`,
          {
            relative_paths: paths,
            bundle_kind: "test",
          },
          "Could not move files to Test Run."
        );
      }
      setMoveFileTarget(null);
      setSelectedDetailPaths(new Set());
      await refreshBundles();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not move file(s) to Test Run.",
        true
      );
      throw err;
    }
  };

  const handleQuickAssignArrival = async (arrival: RecentArrival) => {
    if (!arrival.suggested_match_label || isDemo) return;
    try {
      await apiPost(
        `/api/bundles/${encodeURIComponent(arrival.bundle_id)}/move-file`,
        {
          relative_path: arrival.relative_path,
          match_label: arrival.suggested_match_label,
          event_code: status?.event_code ?? config?.default_event_code ?? "",
        },
        "Could not move arrival file."
      );
      await handleDismissArrival(arrival.id);
      await refreshBundles();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not move arrival file.", true);
    }
  };

  const handleConfirmBundle = async (bundleId: string) => {
    if (isDemo) return;
    try {
      await apiPost(
        `/api/bundles/${encodeURIComponent(bundleId)}/confirm`,
        {},
        "Could not confirm match bundle."
      );
      setSelectedBundleDetail(null);
      await refreshBundles();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not confirm match bundle.", true);
    }
  };

  const handleReassignToTestRun = async () => {
    if (!reassignBundle || isDemo) return;
    try {
      await apiPost(
        `/api/bundles/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`,
        { bundle_kind: "test" },
        "Could not reassign bundle to Test Run."
      );
      setReassignBundle(null);
      setSelectedBundleDetail(null);
      await refreshBundles();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not reassign bundle to Test Run.",
        true
      );
      throw err;
    }
  };

  const handleToggleSetting = async (field: keyof CartConfig, val: boolean) => {
    if (!config) return;
    const prevConfigVal = config[field];
    const prevStatusAudioChimes = status?.audio_chimes;
    // Optimistic update for zero-latency touchscreen switch response
    setConfig((prev) => (prev ? { ...prev, [field]: val } : prev));
    if (field === "audio_chimes") {
      setStatus((prev) => (prev ? { ...prev, audio_chimes: val } : prev));
    }
    if (isDemo) return;
    try {
      const updated = await apiPut<CartConfig>(
        "/api/config",
        { [field]: val },
        "Could not save Cart Hub setting."
      );
      setConfig(updated);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not save Cart Hub setting.", true);
      // Revert optimistic update immediately and bypass handleNewStatus dedup on refresh
      setConfig((prev) => (prev ? { ...prev, [field]: prevConfigVal } : prev));
      if (field === "audio_chimes") {
        lastStatusKeyRef.current = "";
        if (prevStatusAudioChimes !== undefined) {
          setStatus((prev) => (prev ? { ...prev, audio_chimes: prevStatusAudioChimes } : prev));
        }
      }
      void refreshConfigAndDiag();
    }
  };

  const saveTeamEventConfig = async (
    teamNumber: number,
    defaultEventCode: string,
    roborioHost: string
  ) => {
    setConfig((prev) =>
      prev
        ? {
            ...prev,
            team_number: teamNumber,
            default_event_code: defaultEventCode.toUpperCase(),
            roborio_host: roborioHost,
          }
        : prev
    );
    if (isDemo) return;
    try {
      const updated = await apiPut<CartConfig>(
        "/api/config",
        {
          team_number: teamNumber,
          default_event_code: defaultEventCode.toUpperCase(),
          roborio_host: roborioHost,
        },
        "Could not save Cart identity settings."
      );
      setConfig(updated);
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not save Cart identity settings.",
        true
      );
      void refreshConfigAndDiag();
    }
  };

  const handleRequestUpdate = async () => {
    if (isDemo) {
      setStatus((prev) =>
        prev
          ? {
              ...prev,
              update_state: "requested",
              update_detail: `Requesting v${prev.update_available_version} from Pit PC…`,
            }
          : prev
      );
      return;
    }
    try {
      await apiPost("/api/update/request", undefined, "Could not request Cart update.");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not request Cart update.", true);
    }
  };

  const handleDismissUpdate = async () => {
    if (isDemo) {
      setStatus((prev) => (prev ? { ...prev, update_dismissed: true } : prev));
      return;
    }
    try {
      await apiPost("/api/update/dismiss", undefined, "Could not dismiss update notice.");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not dismiss update notice.", true);
    }
  };

  const pendingPitCount =
    status?.unsynced_pit_bundles ??
    bundles.filter((b) => b.sync_state.pit_pc !== "complete").length;
  // On Archive in demo mode, surface 1 pending Pit sync badge for preview consistency
  const effectivePendingPit =
    isDemo && tab === "archive" ? 1 : pendingPitCount;

  const usbVisualState = mapShuttleVisualState(status);
  const pitVisualState = mapPitVisualState(status, effectivePendingPit);
  const dsVisualState = mapDsVisualState(status);
  const usbRemainingFiles = Math.max(
    0,
    (status?.match_count ?? 0) - (status?.shuttle_mirrored_matches ?? 0)
  );
  const usbProgressPct = status?.shuttle_device?.progress_pct ?? 0;
  const matchCount = status?.match_count ?? bundles.length;
  const fallbackEventCode = status?.event_code ?? config?.default_event_code ?? "";

  const handleSelectTab = (next: CartViewTab) => {
    setUsbPopoverOpen(false);
    setPitPopoverOpen(false);
    setDsPopoverOpen(false);
    setTab(next);
    if (next === "archive") void refreshBundles();
    if (next === "system") void refreshConfigAndDiag();
  };

  return (
    <div className="stars flex h-screen w-screen flex-col overflow-hidden text-hig-ink-primary">
      <TopNavBar
        activeTab={tab}
        onSelectTab={handleSelectTab}
        teamNumber={status?.team_number ?? config?.team_number ?? 118}
        eventCode={fallbackEventCode || "—"}
        onEventClick={() => setShowEventPicker(true)}
        matchCount={matchCount}
        usbState={usbVisualState}
        usbRemainingFiles={usbRemainingFiles}
        usbProgressPct={usbProgressPct}
        usbErrorDetail={status?.shuttle_device?.detail}
        usbPopoverOpen={usbPopoverOpen}
        onUsbClick={() => {
          setPitPopoverOpen(false);
          setDsPopoverOpen(false);
          setUsbPopoverOpen((v) => !v);
        }}
        pitState={pitVisualState}
        pitPendingCount={effectivePendingPit}
        onPitClick={() => {
          setUsbPopoverOpen(false);
          setDsPopoverOpen(false);
          setPitPopoverOpen((v) => !v);
        }}
        dsState={dsVisualState}
        dsCount={status?.ds_logs_ingested ?? 0}
        dsPendingFiles={status?.ds_pending_files ?? 0}
        dsPopoverOpen={dsPopoverOpen}
        onDsClick={() => {
          setUsbPopoverOpen(false);
          setPitPopoverOpen(false);
          setDsPopoverOpen((v) => !v);
        }}
        chimesEnabled={Boolean(status?.audio_chimes ?? config?.audio_chimes ?? true)}
        onChimesToggle={() => {
          const curr = Boolean(config?.audio_chimes ?? status?.audio_chimes ?? true);
          void handleToggleSetting("audio_chimes", !curr);
        }}
        hasUpdate={Boolean(
          status?.pit_connected &&
            status?.update_available_version &&
            !status?.update_dismissed
        )}
        onSystemToggle={() =>
          handleSelectTab(tab === "system" ? "live" : "system")
        }
      />

      {!isDemo && wsReconnecting && (
        <div
          role="alert"
          data-testid="ws-reconnecting-banner"
          className="flex shrink-0 items-center justify-center gap-2 border-b border-hig-warn-border bg-hig-warn-surface px-4 py-2 text-[13px] font-semibold text-hig-warn-text"
        >
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>Connection to Cart Hub lost — reconnecting automatically…</span>
        </div>
      )}

      {/* Contextual USB Shuttle Top-Right Popover (zero permanent clutter) */}
      {usbPopoverOpen && (
        <>
          <div
            aria-hidden="true"
            className="fixed inset-0 z-20"
            onPointerDown={() => setUsbPopoverOpen(false)}
          />
          <div className="fixed top-[88px] right-6 z-30">
            <UsbFeedbackOverlay
              state={usbVisualState}
              matchCount={matchCount}
              remainingFiles={usbRemainingFiles}
              progressPct={usbProgressPct}
              errorDetail={status?.shuttle_device?.detail}
              etaText={
                status?.shuttle_device?.eta_seconds != null
                  ? `~${Math.max(1, Math.round(status.shuttle_device.eta_seconds))}s left`
                  : ""
              }
              onEject={handleEjectShuttle}
              onRescan={() => {
                void refreshConfigAndDiag();
                setUsbPopoverOpen(false);
              }}
              onDismiss={() => setUsbPopoverOpen(false)}
            />
          </div>
        </>
      )}

      {/* Contextual Pit PC Top-Right Popover */}
      {pitPopoverOpen && (
        <>
          <div
            aria-hidden="true"
            className="fixed inset-0 z-20"
            onPointerDown={() => setPitPopoverOpen(false)}
          />
          <div className="fixed top-[88px] right-6 z-30">
            <PitFeedbackOverlay
              connected={Boolean(status?.pit_connected)}
              statusText={status?.pit_status_text ?? "Plug into Pit Ethernet"}
              pendingCount={effectivePendingPit}
              lastSyncAt={status?.pit_last_sync_at}
              rechecking={recheckingPit}
              onRecheck={handleRecheckPit}
              onDismiss={() => setPitPopoverOpen(false)}
            />
          </div>
        </>
      )}

      {/* Contextual Driver Station Top-Right Popover */}
      {dsPopoverOpen && (
        <>
          <div
            aria-hidden="true"
            className="fixed inset-0 z-20"
            onPointerDown={() => setDsPopoverOpen(false)}
          />
          <div className="fixed top-[88px] right-6 z-30">
            <DsFeedbackOverlay
              state={dsVisualState}
              connected={Boolean(status?.ds_connected)}
              logsIngested={status?.ds_logs_ingested ?? 0}
              pendingFiles={status?.ds_pending_files ?? 0}
              batchInProgress={Boolean(status?.ds_batch_in_progress)}
              latestFmsMatch={status?.ds_latest_fms_match ?? null}
              onOpenSystem={() => handleSelectTab("system")}
              onDismiss={() => setDsPopoverOpen(false)}
            />
          </div>
        </>
      )}

      {/* Persistent copy failure banner (the log browser closes before the copy finishes) */}
      {copyError && (
        <div
          role="alert"
          className="hig-popover-top-right fixed top-[88px] right-6 z-40 flex w-[460px] max-w-[calc(100vw-32px)] items-center justify-between gap-4 rounded-hig-tile border border-hig-err-border bg-hig-err-surface px-4 py-3"
        >
          <div className="flex min-w-0 items-center gap-3.5">
            <AlertTriangle className="h-5 w-5 shrink-0 text-hig-err-text" />
            <div className="min-w-0">
              <div className="text-[14px] font-semibold text-hig-err-text">
                Could not copy robot logs
              </div>
              <div className="text-[13px] text-hig-ink-secondary">{copyError}</div>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <PressableButton
              onClick={() => {
                setCopyError(null);
                setShowBrowseLogs(true);
              }}
              className="flex h-12 min-h-[48px] shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
            >
              Browse logs
            </PressableButton>
            <PressableButton
              onClick={() => setCopyError(null)}
              className="flex h-12 min-h-[48px] shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
            >
              Dismiss
            </PressableButton>
          </div>
        </div>
      )}

      {/* Main Workspace */}
      <main
        className={`min-h-0 flex-1 overflow-x-hidden ${
          tab === "archive" ? "overflow-hidden" : "overflow-y-auto"
        }`}
      >
        {tab === "live" && (
          <LiveView
            status={status}
            onOpenMatchKeypad={() => setShowMatchKeypad(true)}
            onOpenBrowseLogs={() => {
              setCopyError(null);
              setShowBrowseLogs(true);
            }}
            onOpenPickMedia={() => setShowPickMedia(true)}
            onOpenStagedTriage={() => setShowStagedTriage(true)}
            onMoveArrival={(arr) =>
              setMoveFileTarget({
                bundleId: arr.bundle_id,
                relativePaths: [arr.relative_path],
                eventCode:
                  arr.event_code === "UNMATCHED"
                    ? fallbackEventCode
                    : arr.event_code,
                displayName: arr.bundle_display_name,
                suggestedMatchLabel: arr.suggested_match_label,
              })
            }
            onQuickAssignArrival={handleQuickAssignArrival}
            onDismissArrival={handleDismissArrival}
          />
        )}

        {tab === "archive" && (
          <ArchiveView
            bundles={bundles}
            selectedBundleId={selectedBundleId}
            onSelectBundle={(b) => setSelectedBundleId(b.bundle_id)}
            onOpenBundleDetail={(b) => {
              setConvertError(null);
              setConvertingPath(null);
              setSelectedDetailPaths(new Set());
              setSelectedBundleDetail(b);
            }}
            onRefresh={() => void refreshBundles(true)}
            freeGb={status?.disk_cart_free_gb ?? null}
            pendingPitCount={effectivePendingPit}
            refreshing={refreshingBundles}
          />
        )}

        {tab === "system" && (
          <SystemView
            isDemo={isDemo}
            status={status}
            config={config}
            diag={diag}
            onRunDiagnostics={() => void refreshConfigAndDiag()}
            onRecheckPit={handleRecheckPit}
            recheckingPit={recheckingPit}
            onBackToLive={() => handleSelectTab("live")}
            onToggleSetting={handleToggleSetting}
            onSaveIdentity={saveTeamEventConfig}
            onRequestUpdate={handleRequestUpdate}
            onDismissUpdate={handleDismissUpdate}
            onOpenEventPicker={() => setShowEventPicker(true)}
            onOpenUnsortedVault={() => setShowUnsortedVault(true)}
            onRestartCartHub={async () => {
              if (isDemo) {
                showToast("Cart Hub is restarting…");
                return;
              }
              try {
                await apiPost("/api/system/restart", undefined, "Could not restart Cart Hub.");
                showToast("Cart Hub is restarting…");
              } catch (err) {
                showToast(
                  err instanceof Error ? err.message : "Could not restart Cart Hub.",
                  true
                );
              }
            }}
            checking={checkingDiag}
          />
        )}
      </main>

      {/* Modals */}
      {showEventPicker && (
        <EventPickerModal
          activeEventCode={fallbackEventCode}
          seasonYear={status?.session.season_year ?? new Date().getFullYear()}
          localEventCodes={Array.from(new Set(bundles.map((b) => b.event_code)))}
          onClose={() => setShowEventPicker(false)}
          onSelectEvent={handleSelectEvent}
        />
      )}

      {showMatchKeypad && (
        <MatchKeypadModal
          title="Switch active match"
          initialEventCode={fallbackEventCode}
          initialMatchLabel={
            status?.session.mode === "active" ? status.session.display_name : "Q1"
          }
          onClose={() => setShowMatchKeypad(false)}
          onSubmit={handleSetMatch}
        />
      )}

      {showStagedTriage && (status?.staged_runs?.length ?? 0) > 0 && (
        <StagedTriageModal
          runs={status?.staged_runs ?? []}
          robotSafeToPowerOff={Boolean(status?.robot_safe_to_power_off)}
          activeMatchLabel={
            status?.session.mode === "active" ? status.session.display_name : null
          }
          activeEventCode={fallbackEventCode}
          onAssignPaths={handleAssignStagedPaths}
          onOpenCustomAssign={(relativePaths, initialLabel) =>
            setStagedCustomAssign({ relativePaths, initialLabel })
          }
          onParkRemaining={handleParkRemainingStaged}
          onClose={() => setShowStagedTriage(false)}
        />
      )}

      {stagedCustomAssign && (
        <MatchKeypadModal
          title={`Assign ${stagedCustomAssign.relativePaths.length} staged file(s)`}
          initialEventCode={fallbackEventCode}
          initialMatchLabel={stagedCustomAssign.initialLabel}
          showTestRunOption
          onSelectTestRun={async () => {
            await handleAssignStagedPaths(stagedCustomAssign.relativePaths, "test");
            setStagedCustomAssign(null);
          }}
          onClose={() => setStagedCustomAssign(null)}
          onSubmit={async (matchLabel, eventCode) => {
            await handleAssignStagedPaths(stagedCustomAssign.relativePaths, "match", {
              matchLabel,
              eventCode,
              switchActiveMatch: status?.session.mode !== "active",
            });
            setStagedCustomAssign(null);
          }}
        />
      )}

      {showUnsortedVault && (
        <UnsortedVaultModal
          isDemo={isDemo}
          onClose={() => setShowUnsortedVault(false)}
          onMoveFiles={(bundleId, relativePaths, suggestedLabel) => {
            setShowUnsortedVault(false);
            setMoveFileTarget({
              bundleId,
              relativePaths,
              eventCode: fallbackEventCode,
              displayName: suggestedLabel || "Q1",
              suggestedMatchLabel: suggestedLabel,
            });
          }}
          onDeleteBundle={async (bundleId) => {
            if (isDemo) {
              showToast("Deleted unsorted bundle (demo)");
              return;
            }
            try {
              await apiDelete(
                `/api/bundles/${encodeURIComponent(bundleId)}`,
                "Could not delete bundle."
              );
              await refreshBundles();
            } catch (err) {
              showToast(
                err instanceof Error ? err.message : "Could not delete bundle.",
                true
              );
              throw err;
            }
          }}
        />
      )}

      {reassignBundle && (
        <MatchKeypadModal
          title={`Reassign bundle (${formatMatchDisplayLabel(reassignBundle.display_name, reassignBundle.season_year, reassignBundle.match_type, reassignBundle.match_number)})`}
          initialEventCode={
            reassignBundle.event_code === "UNMATCHED"
              ? fallbackEventCode
              : reassignBundle.event_code
          }
          initialMatchLabel={reassignBundle.display_name}
          showTestRunOption
          onSelectTestRun={handleReassignToTestRun}
          onClose={() => setReassignBundle(null)}
          onSubmit={handleReassignBundle}
        />
      )}

      {moveFileTarget && (
        <MatchKeypadModal
          title={
            moveFileTarget.relativePaths.length > 1
              ? `Move ${moveFileTarget.relativePaths.length} files`
              : `Move file (${moveFileTarget.relativePaths[0]?.split("/").pop() ?? "file"})`
          }
          initialEventCode={moveFileTarget.eventCode}
          initialMatchLabel={
            moveFileTarget.suggestedMatchLabel || moveFileTarget.displayName
          }
          showTestRunOption
          onSelectTestRun={handleMoveFileToTestRun}
          onClose={() => setMoveFileTarget(null)}
          onSubmit={handleMoveFile}
        />
      )}

      {showBrowseLogs && (
        <BrowseLogsModal
          isDemo={isDemo}
          onClose={() => setShowBrowseLogs(false)}
          onDownloadComplete={(error) => {
            void refreshBundles();
            if (error) setCopyError(error);
          }}
        />
      )}

      {showPickMedia && (
        <PickMediaModal
          isDemo={isDemo}
          onClose={() => setShowPickMedia(false)}
          onDone={() => void refreshBundles()}
        />
      )}

      {selectedBundleDetail && (
        <div
          className="hig-modal-backdrop fixed inset-0 z-40 flex items-center justify-center p-6"
          onPointerDown={(e) => {
            if (e.target === e.currentTarget) setSelectedBundleDetail(null);
          }}
        >
          <div className="hig-modal-sheet flex max-h-[88vh] w-full max-w-2xl flex-col rounded-hig-card border border-hig-sep-subtle hig-glass p-6 text-left">
            <div className="mb-4 flex items-center justify-between gap-3">
              <div>
                <h3 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary hig-tabular">
                  {formatMatchDisplayLabel(selectedBundleDetail.display_name, selectedBundleDetail.season_year, selectedBundleDetail.match_type, selectedBundleDetail.match_number)} ·{" "}
                  {selectedBundleDetail.event_code === "UNMATCHED"
                    ? "No FMS log"
                    : selectedBundleDetail.event_code}
                </h3>
                <div className="font-mono text-[13px] text-hig-ink-tertiary">
                  {selectedBundleDetail.bundle_id}
                </div>
              </div>
              <div className="flex items-center gap-2">
                {selectedBundleDetail.files.length > 1 && (
                  <PressableButton
                    onClick={() => {
                      const all = selectedBundleDetail.files.map((f) => f.relative_path);
                      const allSelected = all.every((p) => selectedDetailPaths.has(p));
                      setSelectedDetailPaths(allSelected ? new Set() : new Set(all));
                    }}
                    className="h-12 min-h-[48px] rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[13px] font-semibold text-hig-ink-secondary hig-hover-surface"
                  >
                    {selectedBundleDetail.files.every((f) =>
                      selectedDetailPaths.has(f.relative_path)
                    )
                      ? "Clear"
                      : "Select all"}
                  </PressableButton>
                )}
                {selectedDetailPaths.size > 0 && (
                  <PressableButton
                    onClick={() =>
                      setMoveFileTarget({
                        bundleId: selectedBundleDetail.bundle_id,
                        relativePaths: Array.from(selectedDetailPaths),
                        eventCode:
                          selectedBundleDetail.event_code === "UNMATCHED"
                            ? fallbackEventCode
                            : selectedBundleDetail.event_code,
                        displayName: selectedBundleDetail.display_name,
                      })
                    }
                    className="hig-btn-primary h-12 min-h-[48px] rounded-hig-control px-4 text-[14px]"
                  >
                    Move selected ({selectedDetailPaths.size})
                  </PressableButton>
                )}
                <PressableButton
                  onClick={() => setSelectedBundleDetail(null)}
                  aria-label="Close bundle details"
                  data-tip="Close bundle details."
                  className="hig-tip flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                >
                  <X className="h-5 w-5" />
                </PressableButton>
              </div>
            </div>

            <div className="flex-1 space-y-2 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
              {selectedBundleDetail.event_code === "UNMATCHED" && (
                <div className="rounded-hig-control border border-hig-warn-border bg-hig-warn-surface px-4 py-3">
                  <div className="text-[14px] font-semibold text-hig-warn-text">
                    Not matched to a session
                  </div>
                  <div className="text-[13px] text-hig-ink-secondary">
                    This bundle came from a test/practice log or from a clip pulled before a
                    match was selected.
                  </div>
                </div>
              )}
              {selectedBundleDetail.files.map((f) => {
                // Mirror the backend rule: Limelight `.avi` (missing `.mp4` sibling) or
                // unconverted `field_video` clips (including HDR/HEVC `.mp4`) can be converted on demand.
                const mp4Path = limelightMp4Sibling(f.relative_path);
                const lowerName = f.original_filename.toLowerCase();
                const isLimelightAvi =
                  f.category === "limelight_video" &&
                  lowerName.endsWith(".avi") &&
                  mp4Path !== null &&
                  !selectedBundleDetail.files.some(
                    (other) => other.relative_path === mp4Path
                  );
                const isConvertibleFieldVideo =
                  f.category === "field_video" &&
                  !f.source_device.endsWith(":ffmpeg") &&
                  [".mov", ".m4v", ".mkv", ".avi", ".webm", ".mp4"].some((ext) =>
                    lowerName.endsWith(ext)
                  );
                const showConvert = isLimelightAvi || isConvertibleFieldVideo;
                const isChecked = selectedDetailPaths.has(f.relative_path);
                const toggleDetailPath = () => {
                  setSelectedDetailPaths((prev) => {
                    const next = new Set(prev);
                    if (next.has(f.relative_path)) next.delete(f.relative_path);
                    else next.add(f.relative_path);
                    return next;
                  });
                };
                return (
                  <div
                    key={f.relative_path}
                    onClick={toggleDetailPath}
                    className={`flex min-h-[60px] cursor-pointer items-center justify-between gap-3 rounded-hig-sm border px-3 py-2.5 transition-colors ${
                      isChecked
                        ? "border-hig-active-border bg-hig-active-surface"
                        : "border-hig-sep-hairline hig-glass hig-hover-row"
                    }`}
                  >
                    <div className="flex min-w-0 items-center gap-2">
                      <PressableButton
                        onClick={(e) => {
                          e.stopPropagation();
                          toggleDetailPath();
                        }}
                        aria-label={`Select ${f.original_filename}`}
                        aria-pressed={isChecked}
                        className="flex h-11 w-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-hig-control"
                      >
                        <span
                          className={`flex h-6 w-6 items-center justify-center rounded border ${
                            isChecked
                              ? "border-hig-active bg-hig-active text-hig-ink-inverse"
                              : "border-hig-sep-strong bg-hig-inset"
                          }`}
                        >
                          {isChecked && <Check className="h-3.5 w-3.5" strokeWidth={3} />}
                        </span>
                      </PressableButton>
                      <div className="min-w-0">
                        <div className="truncate font-mono text-[14px] font-medium text-hig-ink-primary">
                          {f.relative_path}
                        </div>
                        <div className="text-[12px] text-hig-ink-tertiary">
                          {f.category} · {f.source_device}
                          {f.captured_at ? ` · Filmed ${formatTime(f.captured_at)}` : ""}
                          {f.sort_confidence ? ` · ${f.sort_confidence.replace("_", " ")}` : ""}
                        </div>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-2.5">
                      <div className="font-mono text-[14px] font-semibold text-hig-ink-secondary hig-tabular">
                        {formatBytes(f.size_bytes)}
                      </div>
                      <PressableButton
                        onClick={(e) => {
                          e.stopPropagation();
                          setMoveFileTarget({
                            bundleId: selectedBundleDetail.bundle_id,
                            relativePaths: [f.relative_path],
                            eventCode:
                              selectedBundleDetail.event_code === "UNMATCHED"
                                ? fallbackEventCode
                                : selectedBundleDetail.event_code,
                            displayName: selectedBundleDetail.display_name,
                            suggestedMatchLabel: f.suggested_match_label,
                          });
                        }}
                        className="flex h-12 min-h-[48px] items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                      >
                        Move
                      </PressableButton>
                      {showConvert && (
                        <PressableButton
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleConvertAvi(f.relative_path);
                          }}
                          disabled={convertingPath !== null}
                          className="flex h-12 min-h-[48px] items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                        >
                          {convertingPath === f.relative_path
                            ? "Converting…"
                            : isLimelightAvi
                              ? "Convert .avi to .mp4"
                              : "Convert to H.264 .mp4"}
                        </PressableButton>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            {convertError && (
              <p className="mt-3 text-[12px] text-hig-err-text">{convertError}</p>
            )}

            <div className="mt-5 flex justify-end gap-3">
              {(selectedBundleDetail.drive_approval === "pending_review" ||
                selectedBundleDetail.files.some(
                  (f) => f.sort_confidence === "needs_review"
                )) &&
                selectedBundleDetail.event_code !== "UNMATCHED" && (
                  <PressableButton
                    onClick={() => handleConfirmBundle(selectedBundleDetail.bundle_id)}
                    className="flex h-[52px] items-center justify-center rounded-hig-control hig-btn-secondary px-5 text-[15px]"
                  >
                    Confirm Match
                  </PressableButton>
                )}
              <PressableButton
                onClick={() => setReassignBundle(selectedBundleDetail)}
                className="flex h-[52px] items-center justify-center rounded-hig-control hig-btn-tertiary px-5 text-[15px] hig-hover-surface"
              >
                {selectedBundleDetail.event_code === "UNMATCHED"
                  ? "Assign to match"
                  : "Change match label"}
              </PressableButton>
              <PressableButton
                onClick={() => setSelectedBundleDetail(null)}
                className="flex h-[52px] items-center justify-center rounded-hig-control hig-btn-primary px-6 text-[15px]"
              >
                Done
              </PressableButton>
            </div>
          </div>
        </div>
      )}
      {toast && (
        <div
          role={toast.isError ? "alert" : "status"}
          aria-live="polite"
          className={`hig-popover-top-right fixed right-6 bottom-6 z-50 rounded-hig-control border px-4 py-3 text-[14px] font-semibold ${
            toast.isError
              ? "border-hig-err-border bg-hig-err-surface text-hig-err-text"
              : "border-hig-active-border bg-hig-active-surface text-hig-active-text"
          }`}
        >
          {toast.message}
        </div>
      )}
    </div>
  );
}

export default App;
