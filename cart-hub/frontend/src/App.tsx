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
  PitFeedbackOverlay,
  UsbFeedbackOverlay,
  type DsVisualState,
  type PitVisualState,
  type UsbVisualState,
} from "./components/TopBarControls";
import { TopNavBar, type CartViewTab } from "./components/TopNavBar";
import { UnsortedVaultModal } from "./components/UnsortedVaultModal";
import { DEMO_BUNDLES, DEMO_CONFIG, DEMO_DIAG, DEMO_STATUS } from "./demoData";
import type {
  CartConfig,
  CartLiveStatus,
  DiagnosticsSnapshot,
  MatchManifest,
  RecentArrival,
} from "./types";
import {
  formatBytes,
  formatTime,
  limelightMp4Sibling,
  playCompletionChime,
  readErrorDetail,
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
  if (status?.ds_connected) return "connected";
  return "none";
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
  const seenStagedIdsRef = useRef<Set<string>>(new Set());

  const showToast = (message: string, isError = false) => {
    setToast({ message, isError });
    window.setTimeout(() => setToast(null), 4000);
  };

  const prevSafeRobotRef = useRef(false);
  const prevSafeMediaRef = useRef(false);
  const prevDebriefReadyRef = useRef(false);
  const prevShuttleStateRef = useRef<string | null>(null);

  const lastBundlesRawRef = useRef<string>("");
  const lastStatusKeyRef = useRef<string>("");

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

  const refreshConfigAndDiag = async () => {
    if (isDemo) return;
    setCheckingDiag(true);
    try {
      const [cfgResp, diagResp, pitResp] = await Promise.all([
        fetch("/api/config"),
        fetch("/api/diagnostics"),
        fetch("/api/pit/recheck", { method: "POST" }),
      ]);
      if (cfgResp.ok) setConfig(await cfgResp.json());
      if (diagResp.ok) setDiag(await diagResp.json());
      if (pitResp.ok) setStatus(await pitResp.json());
    } catch {
      // ignore
    } finally {
      setCheckingDiag(false);
    }
  };

  const handleRecheckPit = async () => {
    if (isDemo) return;
    setRecheckingPit(true);
    try {
      const resp = await fetch("/api/pit/recheck", { method: "POST" });
      if (resp.ok) {
        const next: CartLiveStatus = await resp.json();
        setStatus(next);
      }
    } catch {
      // ignore
    } finally {
      setRecheckingPit(false);
    }
  };

  useEffect(() => {
    if (isDemo) return;
    let active = true;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    const handleNewStatus = (next: CartLiveStatus) => {
      if (!active) return;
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
      } else if (next.robot_card_status === "transferring") {
        // Keep only still-present seen IDs; leave newly arrived staged runs unseen so
        // triage auto-opens cleanly as soon as robot transfers finish.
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
    };

    const connectWs = () => {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/status`);
      ws.onmessage = (ev) => {
        try {
          handleNewStatus(JSON.parse(ev.data));
        } catch {
          // ignore malformed payload
        }
      };
      ws.onclose = () => {
        if (active) {
          reconnectTimer = window.setTimeout(connectWs, 2000);
        }
      };
    };

    fetch("/api/status")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d) handleNewStatus(d);
      })
      .catch(() => {});

    connectWs();
    refreshBundles();
    refreshConfigAndDiag();
    const onVisibility = () => {
      if (!document.hidden) void refreshBundles();
    };
    const archiveTimer = window.setInterval(() => {
      if (!document.hidden) void refreshBundles();
    }, 5000);
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      active = false;
      ws?.close();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      window.clearInterval(archiveTimer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [isDemo]);

  useEffect(() => {
    if (!usbPopoverOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setUsbPopoverOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [usbPopoverOpen]);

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
    await fetch("/api/session/match", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ match_label: matchLabel, event_code: eventCode }),
    });
    await refreshBundles();
  };

  const handleReassignBundle = async (matchLabel: string, eventCode: string) => {
    if (!reassignBundle) return;
    if (!isDemo) {
      await fetch(`/api/bundles/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ match_label: matchLabel, event_code: eventCode }),
      });
    }
    setReassignBundle(null);
    setSelectedBundleDetail(null);
    await refreshBundles();
  };

  const handleConvertAvi = async (relativePath: string) => {
    if (!selectedBundleDetail || convertingPath) return;
    setConvertingPath(relativePath);
    setConvertError(null);
    try {
      const resp = await fetch(
        `/api/bundles/${encodeURIComponent(selectedBundleDetail.bundle_id)}/transcode`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ relative_path: relativePath }),
        }
      );
      if (!resp.ok) {
        setConvertError((await readErrorDetail(resp)) ?? "Could not start the conversion.");
        return;
      }
      // `already_converted` / `already_queued` are no-op successes, so every OK response
      // closes the dialog and refreshes the archive.
      setSelectedBundleDetail(null);
      await refreshBundles();
    } catch {
      setConvertError("Could not reach the cart backend.");
    } finally {
      setConvertingPath(null);
    }
  };

  const handleEjectShuttle = async () => {
    if (isDemo) {
      setStatus((prev) => (prev ? { ...prev, shuttle_state: "safe_to_pull" } : prev));
      return;
    }
    await fetch("/api/shuttle/eject", { method: "POST" });
  };

  const handleSelectEvent = async (eventCode: string, seasonYear?: number) => {
    if (isDemo) return;
    await fetch("/api/session/event", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event_code: eventCode, season_year: seasonYear }),
    });
    await refreshConfigAndDiag();
    await refreshBundles();
  };

  const handleDismissArrival = async (arrivalId: string) => {
    if (isDemo) return;
    await fetch(`/api/arrivals/${encodeURIComponent(arrivalId)}/dismiss`, {
      method: "POST",
    });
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
    await fetch("/api/staging/assign", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        relative_paths: relativePaths,
        target_mode: targetMode,
        match_label: options?.matchLabel ?? null,
        event_code: options?.eventCode ?? null,
        switch_active_match: Boolean(options?.switchActiveMatch),
        also_move_recent_from_bundle_id: options?.alsoMoveRecentFromBundleId ?? null,
        also_move_recent_paths: options?.alsoMoveRecentPaths ?? null,
      }),
    });
    await refreshBundles();
  };

  const handleParkRemainingStaged = async () => {
    if (isDemo) return;
    await fetch("/api/staging/park-remaining", { method: "POST" });
    await refreshBundles();
  };

  const handleMoveFile = async (matchLabel: string, eventCode: string) => {
    if (!moveFileTarget || isDemo) return;
    const paths = moveFileTarget.relativePaths;
    if (paths.length === 1) {
      await fetch(
        `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-file`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            relative_path: paths[0],
            match_label: matchLabel,
            event_code: eventCode,
          }),
        }
      );
    } else {
      await fetch(
        `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-files`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            relative_paths: paths,
            match_label: matchLabel,
            event_code: eventCode,
          }),
        }
      );
    }
    setMoveFileTarget(null);
    setSelectedDetailPaths(new Set());
    await refreshBundles();
  };

  const handleMoveFileToTestRun = async () => {
    if (!moveFileTarget || isDemo) return;
    const paths = moveFileTarget.relativePaths;
    if (paths.length === 1) {
      await fetch(
        `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-file`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            relative_path: paths[0],
            bundle_kind: "test",
          }),
        }
      );
    } else {
      await fetch(
        `/api/bundles/${encodeURIComponent(moveFileTarget.bundleId)}/move-files`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            relative_paths: paths,
            bundle_kind: "test",
          }),
        }
      );
    }
    setMoveFileTarget(null);
    setSelectedDetailPaths(new Set());
    await refreshBundles();
  };

  const handleQuickAssignArrival = async (arrival: RecentArrival) => {
    if (!arrival.suggested_match_label || isDemo) return;
    await fetch(
      `/api/bundles/${encodeURIComponent(arrival.bundle_id)}/move-file`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          relative_path: arrival.relative_path,
          match_label: arrival.suggested_match_label,
          event_code: status?.event_code ?? config?.default_event_code ?? "TXMAN",
        }),
      }
    );
    await handleDismissArrival(arrival.id);
    await refreshBundles();
  };

  const handleConfirmBundle = async (bundleId: string) => {
    if (isDemo) return;
    await fetch(`/api/bundles/${encodeURIComponent(bundleId)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    setSelectedBundleDetail(null);
    await refreshBundles();
  };

  const handleReassignToTestRun = async () => {
    if (!reassignBundle || isDemo) return;
    await fetch(
      `/api/bundles/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bundle_kind: "test" }),
      }
    );
    setReassignBundle(null);
    setSelectedBundleDetail(null);
    await refreshBundles();
  };

  const handleToggleSetting = async (field: keyof CartConfig, val: boolean) => {
    if (!config) return;
    // Optimistic update for zero-latency touchscreen switch response
    setConfig((prev) => (prev ? { ...prev, [field]: val } : prev));
    if (field === "audio_chimes") {
      setStatus((prev) => (prev ? { ...prev, audio_chimes: val } : prev));
    }
    if (isDemo) return;
    try {
      const resp = await fetch("/api/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ [field]: val }),
      });
      if (resp.ok) setConfig(await resp.json());
    } catch {
      // revert on failure via refresh
      refreshConfigAndDiag();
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
    const resp = await fetch("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        team_number: teamNumber,
        default_event_code: defaultEventCode.toUpperCase(),
        roborio_host: roborioHost,
      }),
    });
    if (resp.ok) setConfig(await resp.json());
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
    await fetch("/api/update/request", { method: "POST" });
  };

  const handleDismissUpdate = async () => {
    if (isDemo) {
      setStatus((prev) => (prev ? { ...prev, update_dismissed: true } : prev));
      return;
    }
    await fetch("/api/update/dismiss", { method: "POST" });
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
    1,
    (status?.match_count ?? 14) - (status?.shuttle_mirrored_matches ?? 14)
  );
  const usbProgressPct = status?.shuttle_device?.progress_pct ?? 68;
  const matchCount = status?.match_count ?? bundles.length;

  const handleSelectTab = (next: CartViewTab) => {
    setUsbPopoverOpen(false);
    setTab(next);
    if (next === "archive") refreshBundles();
    if (next === "system") refreshConfigAndDiag();
  };

  return (
    <div className="stars flex h-screen w-screen flex-col overflow-hidden text-hig-ink-primary">
      <TopNavBar
        activeTab={tab}
        onSelectTab={handleSelectTab}
        teamNumber={status?.team_number ?? config?.team_number ?? 118}
        eventCode={status?.event_code ?? config?.default_event_code ?? "TXMAN"}
        onEventClick={() => setShowEventPicker(true)}
        matchCount={matchCount}
        usbState={usbVisualState}
        usbRemainingFiles={usbRemainingFiles}
        usbProgressPct={usbProgressPct}
        usbPopoverOpen={usbPopoverOpen}
        onUsbClick={() => {
          setPitPopoverOpen(false);
          setUsbPopoverOpen((v) => !v);
        }}
        pitState={pitVisualState}
        pitPendingCount={effectivePendingPit}
        onPitClick={() => {
          setUsbPopoverOpen(false);
          setPitPopoverOpen((v) => !v);
        }}
        dsState={dsVisualState}
        dsCount={status?.ds_logs_ingested || (status?.ds_connected ? 1 : 0)}
        onDsClick={() => handleSelectTab("system")}
        chimesEnabled={Boolean(status?.audio_chimes ?? config?.audio_chimes ?? true)}
        onChimesToggle={() => {
          const curr = Boolean(config?.audio_chimes ?? status?.audio_chimes ?? true);
          handleToggleSetting("audio_chimes", !curr);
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
              etaText={
                status?.shuttle_device?.eta_seconds
                  ? `~${Math.max(1, Math.round(status.shuttle_device.eta_seconds))}s left`
                  : "~4s left"
              }
              onEject={handleEjectShuttle}
              onRescan={() => {
                refreshConfigAndDiag();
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
              className="flex h-10 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
            >
              Browse logs
            </PressableButton>
            <PressableButton
              onClick={() => setCopyError(null)}
              className="flex h-10 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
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
                    ? status?.event_code ?? "TXMAN"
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
            freeGb={status?.disk_cart_free_gb ?? 394}
            pendingPitCount={effectivePendingPit}
            refreshing={refreshingBundles}
          />
        )}

        {tab === "system" && (
          <SystemView
            status={status}
            config={config}
            diag={diag}
            onRunDiagnostics={refreshConfigAndDiag}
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
                const resp = await fetch("/api/system/restart", { method: "POST" });
                if (resp.ok) {
                  showToast("Cart Hub is restarting…");
                } else {
                  const detail = await readErrorDetail(resp);
                  showToast(detail ?? "Could not restart Cart Hub", true);
                }
              } catch {
                showToast("Could not reach the cart backend.", true);
              }
            }}
            checking={checkingDiag}
          />
        )}
      </main>

      {/* Modals */}
      {showEventPicker && (
        <EventPickerModal
          activeEventCode={status?.event_code ?? config?.default_event_code ?? "TXMAN"}
          seasonYear={status?.session.season_year ?? new Date().getFullYear()}
          localEventCodes={Array.from(new Set(bundles.map((b) => b.event_code)))}
          onClose={() => setShowEventPicker(false)}
          onSelectEvent={handleSelectEvent}
        />
      )}

      {showMatchKeypad && (
        <MatchKeypadModal
          title="Switch active match"
          initialEventCode={status?.event_code ?? config?.default_event_code ?? "TXMAN"}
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
          activeEventCode={status?.event_code ?? config?.default_event_code ?? "TXMAN"}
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
          initialEventCode={status?.event_code ?? config?.default_event_code ?? "TXMAN"}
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
          onClose={() => setShowUnsortedVault(false)}
          onMoveFiles={(bundleId, relativePaths, suggestedLabel) => {
            setShowUnsortedVault(false);
            setMoveFileTarget({
              bundleId,
              relativePaths,
              eventCode: status?.event_code ?? config?.default_event_code ?? "TXMAN",
              displayName: suggestedLabel || "Q1",
              suggestedMatchLabel: suggestedLabel,
            });
          }}
          onDeleteBundle={async (bundleId) => {
            await fetch(`/api/bundles/${encodeURIComponent(bundleId)}`, {
              method: "DELETE",
            });
            await refreshBundles();
          }}
        />
      )}

      {reassignBundle && (
        <MatchKeypadModal
          title={`Reassign bundle (${reassignBundle.display_name})`}
          initialEventCode={
            reassignBundle.event_code === "UNMATCHED"
              ? status?.event_code ?? "TXMAN"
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
          onClose={() => setShowBrowseLogs(false)}
          onDownloadComplete={(error) => {
            refreshBundles();
            if (error) setCopyError(error);
          }}
        />
      )}

      {showPickMedia && (
        <PickMediaModal
          onClose={() => setShowPickMedia(false)}
          onDone={refreshBundles}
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
                  {selectedBundleDetail.display_name} ·{" "}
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
                    className="h-10 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[12px] font-semibold text-hig-ink-secondary hig-hover-surface"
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
                            ? status?.event_code ?? "TXMAN"
                            : selectedBundleDetail.event_code,
                        displayName: selectedBundleDetail.display_name,
                      })
                    }
                    className="hig-btn-primary h-10 rounded-hig-control px-3.5 text-[13px]"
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
                // Mirror the backend rule: only Limelight `.avi` clips convert, and the
                // `.mp4` sibling must be missing.
                const mp4Path = limelightMp4Sibling(f.relative_path);
                const showConvert =
                  f.category === "limelight_video" &&
                  f.original_filename.toLowerCase().endsWith(".avi") &&
                  mp4Path !== null &&
                  !selectedBundleDetail.files.some(
                    (other) => other.relative_path === mp4Path
                  );
                const isChecked = selectedDetailPaths.has(f.relative_path);
                return (
                  <div
                    key={f.relative_path}
                    className="flex items-center justify-between gap-3 rounded-hig-sm border border-hig-sep-hairline hig-glass px-4 py-3"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <PressableButton
                        onClick={() => {
                          setSelectedDetailPaths((prev) => {
                            const next = new Set(prev);
                            if (next.has(f.relative_path)) next.delete(f.relative_path);
                            else next.add(f.relative_path);
                            return next;
                          });
                        }}
                        aria-label={`Select ${f.original_filename}`}
                        className={`flex h-6 w-6 shrink-0 items-center justify-center rounded border ${
                          isChecked
                            ? "border-hig-active bg-hig-active text-hig-ink-inverse"
                            : "border-hig-sep-strong bg-hig-inset"
                        }`}
                      >
                        {isChecked && <Check className="h-3.5 w-3.5" strokeWidth={3} />}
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
                        onClick={() =>
                          setMoveFileTarget({
                            bundleId: selectedBundleDetail.bundle_id,
                            relativePaths: [f.relative_path],
                            eventCode:
                              selectedBundleDetail.event_code === "UNMATCHED"
                                ? status?.event_code ?? "TXMAN"
                                : selectedBundleDetail.event_code,
                            displayName: selectedBundleDetail.display_name,
                            suggestedMatchLabel: f.suggested_match_label,
                          })
                        }
                        className="flex h-9 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[12px] font-semibold text-hig-ink-primary hig-hover-surface"
                      >
                        Move
                      </PressableButton>
                      {showConvert && (
                        <PressableButton
                          onClick={() => handleConvertAvi(f.relative_path)}
                          disabled={convertingPath !== null}
                          className="flex h-9 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[12px] font-semibold text-hig-ink-primary hig-hover-surface"
                        >
                          {convertingPath === f.relative_path
                            ? "Converting…"
                            : "Convert .avi to .mp4"}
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
