import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { apiDelete, apiPost } from "./api";
import { MatchesView } from "./components/MatchesView";
import { PipelineView } from "./components/PipelineView";
import { PitEventPickerModal } from "./components/PitEventPickerModal";
import { PitMatchPickerModal } from "./components/PitMatchPickerModal";
import { PitSettingsModal } from "./components/PitSettingsModal";
import { PitStatesPreview } from "./components/PitStatesPreview";
import { PitUnsortedVaultModal } from "./components/PitUnsortedVaultModal";
import {
  PitFeedbackOverlay,
  type PitCartVisualState,
  type PitDriveVisualState,
  type PitOverlayKind,
  type PitShuttleVisualState,
  type PitUpdateVisualState,
} from "./components/PitTopBarControls";
import { PitTopNavBar, type PitViewTab } from "./components/PitTopNavBar";
import { DEMO_PIT_MATCHES, DEMO_PIT_STATUS, DEMO_PIT_UPDATES } from "./demoData";
import {
  formatMatchDisplayLabel,
  type MatchManifest,
  type PitLiveStatus,
  type PitUpdateSnapshot,
} from "./types";

function mapCartState(status: PitLiveStatus | null): PitCartVisualState {
  if (!status) return "waiting";
  if (status.cart_syncing) return "syncing";
  if (status.cart_connected) return "online";
  return "waiting";
}

function mapShuttleState(status: PitLiveStatus | null): PitShuttleVisualState {
  if (!status) return "disabled";
  if (status.shuttle_syncing) return "syncing";
  if (status.shuttle_connected && status.shuttle_safe_to_remove) return "safe_to_remove";
  if (status.shuttle_connected) return "syncing";
  return "disabled";
}

function mapDriveState(status: PitLiveStatus | null): PitDriveVisualState {
  if (!status) return "disabled";
  if (status.rclone_enabled === false || !status.rclone_available) return "disabled";
  if (status.upload_failed_count > 0) return "attention";
  if (status.upload_active_file || status.upload_pending_count > 0) return "uploading";
  return "synced";
}

function mapUpdateState(
  status: PitLiveStatus | null,
  updates: PitUpdateSnapshot | null
): { state: PitUpdateVisualState; count: number; dismissed: boolean } {
  const st = updates?.state ?? status?.update_state ?? "idle";
  const pitNeeds = Boolean(updates?.pit_update_available ?? status?.pit_update_available);
  const cartNeeds = Boolean(updates?.cart_update_available ?? status?.cart_update_available);
  const count = (pitNeeds ? 1 : 0) + (cartNeeds ? 1 : 0);
  const dismissed = Boolean(
    status?.update_dismissed ||
      (updates?.latest_version && updates.dismissed_version === updates.latest_version)
  );
  if (st === "error") return { state: "error", count, dismissed };
  if (
    st === "checking" ||
    st === "downloading" ||
    st === "transferring" ||
    st === "installing" ||
    st === "restarting"
  ) {
    return { state: "busy", count, dismissed };
  }
  if (count > 0) return { state: "available", count, dismissed };
  return { state: "up_to_date", count: 0, dismissed: false };
}

export function App() {
  const params = new URLSearchParams(window.location.search);
  const isDemo = params.get("demo") === "1";
  const initialTab: PitViewTab =
    params.get("tab") === "pipeline" ? "pipeline" : "matches";

  if (
    window.location.pathname.startsWith("/states") ||
    params.get("view") === "states"
  ) {
    return <PitStatesPreview />;
  }

  const [tab, setTab] = useState<PitViewTab>(initialTab);
  const [status, setStatus] = useState<PitLiveStatus | null>(
    isDemo ? DEMO_PIT_STATUS : null
  );
  const [matches, setMatches] = useState<MatchManifest[]>(
    isDemo ? DEMO_PIT_MATCHES : []
  );
  const [eventFilter, setEventFilter] = useState<string>(
    isDemo ? DEMO_PIT_MATCHES[0].event_dir : "ALL"
  );
  const [selectedBundleId, setSelectedBundleId] = useState<string | null>(
    isDemo ? DEMO_PIT_MATCHES[0].bundle_id : null
  );
  const [manualCartUrl, setManualCartUrl] = useState<string>("");
  const [syncingCart, setSyncingCart] = useState(false);
  const [scanningShuttle, setScanningShuttle] = useState(false);
  const [updates, setUpdates] = useState<PitUpdateSnapshot | null>(
    isDemo ? DEMO_PIT_UPDATES : null
  );
  const [checkingUpdates, setCheckingUpdates] = useState(false);
  const [recheckingDrive, setRecheckingDrive] = useState(false);
  const [approvingAllReview, setApprovingAllReview] = useState(false);
  const [toast, setToast] = useState<{ message: string; isError?: boolean } | null>(null);
  const [wsReconnecting, setWsReconnecting] = useState(false);
  const [activeOverlay, setActiveOverlay] = useState<PitOverlayKind | null>(null);
  const [showEventPicker, setShowEventPicker] = useState(false);
  const [showUnsortedVault, setShowUnsortedVault] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [reassignBundle, setReassignBundle] = useState<MatchManifest | null>(null);
  const [moveFileTarget, setMoveFileTarget] = useState<{
    bundle: MatchManifest;
    relativePaths: string[];
    suggestedMatchLabel?: string | null;
  } | null>(null);

  const lastMatchesRawRef = useRef<string>("");
  const lastUpdatesRawRef = useRef<string>("");
  const lastStatusKeyRef = useRef<string>("");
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
    }, 3500);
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

  const handleNewStatus = useCallback((next: PitLiveStatus) => {
    if (!mountedRef.current) return;
    const comparableKey = JSON.stringify({ ...next, updated_at: "" });
    if (comparableKey !== lastStatusKeyRef.current) {
      lastStatusKeyRef.current = comparableKey;
      setStatus(next);
    }
  }, []);

  const refreshMatches = useCallback(async () => {
    if (isDemo) return;
    try {
      const resp = await fetch("/api/matches");
      if (resp.ok) {
        const text = await resp.text();
        if (text === lastMatchesRawRef.current) return;
        lastMatchesRawRef.current = text;
        const list: MatchManifest[] = JSON.parse(text);
        setMatches(list);
        setSelectedBundleId((prev) =>
          prev && list.some((m) => m.bundle_id === prev) ? prev : list[0]?.bundle_id ?? null
        );
      }
    } catch {
      // ignore transient network errors
    }
  }, [isDemo]);

  const refreshUpdates = useCallback(async () => {
    if (isDemo) return;
    try {
      const resp = await fetch("/api/updates");
      if (resp.ok) {
        const text = await resp.text();
        if (text === lastUpdatesRawRef.current) return;
        lastUpdatesRawRef.current = text;
        setUpdates(JSON.parse(text));
      }
    } catch {
      // ignore transient network errors
    }
  }, [isDemo]);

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
          handleNewStatus(JSON.parse(ev.data));
        } catch {
          // ignore malformed payload
        }
      };
      ws.onclose = () => {
        clearSocketTimers();
        if (active) {
          setWsReconnecting(true);
          reconnectTimer = window.setTimeout(connectWs, 2500);
        }
      };
    };

    fetch("/api/status")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && active) handleNewStatus(d);
      })
      .catch(() => {});

    connectWs();
    void refreshMatches();
    void refreshUpdates();
    const onVisibility = () => {
      if (!document.hidden) {
        void refreshMatches();
      }
    };
    const matchesTimer = window.setInterval(() => {
      if (!document.hidden) void refreshMatches();
    }, 4000);
    const updatesTimer = window.setInterval(() => {
      if (!document.hidden) void refreshUpdates();
    }, 15000);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      active = false;
      clearSocketTimers();
      ws?.close();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      window.clearInterval(matchesTimer);
      window.clearInterval(updatesTimer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [isDemo, handleNewStatus, refreshMatches, refreshUpdates]);

  useEffect(() => {
    if (isDemo) return;
    const busyStates = [
      "checking",
      "downloading",
      "transferring",
      "installing",
      "restarting",
      "requested",
    ];
    const isUpdateBusy =
      busyStates.includes(updates?.state ?? "") ||
      busyStates.includes(updates?.cart_update_state ?? "") ||
      busyStates.includes(status?.update_state ?? "");
    if (!isUpdateBusy) return;
    void refreshUpdates();
    const timer = window.setInterval(() => {
      void refreshUpdates();
    }, 1500);
    return () => window.clearInterval(timer);
  }, [
    isDemo,
    updates?.state,
    updates?.cart_update_state,
    status?.update_state,
    refreshUpdates,
  ]);

  useEffect(() => {
    if (!activeOverlay) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setActiveOverlay(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [activeOverlay]);

  const events = useMemo(
    () => Array.from(new Set(matches.map((m) => m.event_dir))).sort(),
    [matches]
  );

  useEffect(() => {
    if (eventFilter !== "ALL" && !events.includes(eventFilter)) {
      setEventFilter("ALL");
    }
  }, [eventFilter, events]);

  const visibleMatches =
    eventFilter === "ALL"
      ? matches
      : matches.filter((m) => m.event_dir === eventFilter);

  const activeEventCode =
    status?.active_event_code ||
    visibleMatches[0]?.event_code ||
    matches[0]?.event_code ||
    "";

  const triggerCartSync = async () => {
    setSyncingCart(true);
    try {
      if (isDemo) {
        showToast("Cart sync complete (+0 new files)");
        return;
      }
      const res = await apiPost<{ pulled: number }>(
        "/api/sync/cart",
        { cart_url: manualCartUrl.trim() || null },
        "Cart sync failed"
      );
      showToast(`Cart sync complete (+${res.pulled} files)`);
      await refreshMatches();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not reach Cart Hub", true);
    } finally {
      setSyncingCart(false);
    }
  };

  const triggerShuttleScan = async () => {
    setScanningShuttle(true);
    try {
      if (isDemo) {
        setActiveOverlay("shuttle_safe");
        return;
      }
      const res = await apiPost<{ pulled: number }>(
        "/api/sync/shuttle",
        undefined,
        "Shuttle scan failed"
      );
      showToast(`Shuttle scan complete (+${res.pulled} files)`);
      await refreshMatches();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not scan USB shuttle", true);
    } finally {
      setScanningShuttle(false);
    }
  };

  const retryUploads = async () => {
    if (isDemo) {
      showToast("Queued 1 pending file for Google Shared Drive");
      setActiveOverlay(null);
      return;
    }
    try {
      const res = await apiPost<{ queued: number }>(
        "/api/upload/retry",
        undefined,
        "Could not retry Google Drive uploads"
      );
      showToast(`Queued ${res.queued} pending files for Google Shared Drive`);
      setActiveOverlay(null);
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not retry Google Drive uploads",
        true
      );
    }
  };

  const recheckDrive = async () => {
    setRecheckingDrive(true);
    try {
      if (isDemo) {
        showToast("rclone still not found in PATH");
        return;
      }
      const res = await apiPost<{
        rclone_available?: boolean;
        upload_pending_count?: number;
      }>("/api/diagnostics/recheck", undefined, "Failed to recheck rclone");
      if (res.rclone_available) {
        showToast(
          (res.upload_pending_count ?? 0) > 0
            ? `Google Shared Drive online · ${res.upload_pending_count} pending`
            : "Google Shared Drive online"
        );
        setActiveOverlay(null);
      } else {
        showToast("rclone still unavailable — check config or PATH", true);
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Failed to recheck rclone", true);
    } finally {
      setRecheckingDrive(false);
    }
  };

  const openFolder = async (bundleId: string) => {
    if (isDemo) {
      showToast(`Opening local folder for ${bundleId}`);
      return;
    }
    try {
      await apiPost(
        `/api/matches/${encodeURIComponent(bundleId)}/open-folder`,
        undefined,
        "Could not open local folder"
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not open local folder", true);
    }
  };

  const openAdvantageScope = async (bundleId: string, relativePath?: string) => {
    if (isDemo) {
      showToast(`Launching AdvantageScope for ${bundleId}`);
      return;
    }
    try {
      const data = await apiPost<{ filename?: string }>(
        `/api/matches/${encodeURIComponent(bundleId)}/open-advantagescope`,
        relativePath ? { relative_path: relativePath } : undefined,
        "AdvantageScope executable not found — configure path in Settings"
      );
      showToast(`Opened ${data?.filename || bundleId} in AdvantageScope`);
    } catch (err) {
      showToast(
        err instanceof Error
          ? err.message
          : "AdvantageScope executable not found — configure path in Settings",
        true
      );
    }
  };

  const openDoglogStudio = async (bundleId: string, relativePath?: string) => {
    if (isDemo) {
      showToast(`Launching DogLog Studio for ${bundleId}`);
      return;
    }
    try {
      const data = await apiPost<{ filename?: string }>(
        `/api/matches/${encodeURIComponent(bundleId)}/open-doglog`,
        relativePath ? { relative_path: relativePath } : undefined,
        "DogLog Studio executable not found — configure path in Settings"
      );
      showToast(`Opened ${data?.filename || bundleId} in DogLog Studio`);
    } catch (err) {
      showToast(
        err instanceof Error
          ? err.message
          : "DogLog Studio executable not found — configure path in Settings",
        true
      );
    }
  };

  const checkUpdatesNow = async () => {
    setCheckingUpdates(true);
    try {
      if (isDemo) {
        showToast("Checked GitHub Releases · v1.1.0 available");
        return;
      }
      const snap = await apiPost<PitUpdateSnapshot>(
        "/api/updates/check",
        undefined,
        "Could not reach GitHub Releases"
      );
      setUpdates(snap);
      showToast(snap.detail || "Checked for updates");
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not reach GitHub Releases",
        true
      );
    } finally {
      setCheckingUpdates(false);
    }
  };

  const applyPitUpdate = async () => {
    if (isDemo) {
      showToast("Installing Pit update v1.1.0 & restarting…");
      setActiveOverlay(null);
      return;
    }
    try {
      await apiPost("/api/updates/apply-pit", undefined, "Pit update failed");
      showToast("Pit Station is updating & restarting…");
      await refreshUpdates();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not start Pit update", true);
    }
  };

  const applyCartUpdate = async () => {
    if (isDemo) {
      showToast("Pushing v1.1.0 to Cart Hub over Ethernet…");
      setActiveOverlay(null);
      return;
    }
    try {
      const data = await apiPost<{ status?: string; version?: string }>(
        "/api/updates/apply-cart",
        undefined,
        "Cart update failed"
      );
      if (data?.status === "awaiting_cart_confirmation") {
        showToast(
          `Tap "Update Cart Now" on the Cart touchscreen to install v${data.version ?? ""}.`
        );
      } else {
        showToast("Pushed update to Cart Hub — Cart is restarting…");
      }
      await refreshUpdates();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not push update to Cart Hub",
        true
      );
    }
  };

  const applyAllUpdates = async () => {
    if (isDemo) {
      showToast("Updating Cart Hub first, then Pit Station…");
      setActiveOverlay(null);
      return;
    }
    try {
      const data = await apiPost<{
        status?: string;
        cart?: { status?: string };
      }>("/api/updates/apply-all", undefined, "Update failed");
      if (data?.status === "already_running") {
        showToast("An update is already in progress.");
      } else if (
        data?.status === "awaiting_cart_confirmation" ||
        data?.cart?.status === "awaiting_cart_confirmation"
      ) {
        showToast(
          'Pit Station is updating… Tap "Update Cart Now" on the Cart touchscreen to confirm Cart.'
        );
      } else if (data?.status === "started") {
        showToast("Updating Cart Hub & Pit Station…");
      } else {
        showToast("Updating Cart Hub & Pit Station…");
      }
      await refreshUpdates();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not start combined update",
        true
      );
    }
  };

  const saveCartConfigOverrides = async (
    overrides: Record<string, unknown>
  ): Promise<boolean> => {
    if (isDemo) {
      showToast("Saved Cart settings for next update");
      return true;
    }
    try {
      const snap = await apiPost<PitUpdateSnapshot>(
        "/api/updates/cart-config-overrides",
        { overrides },
        "Failed to save Cart overrides"
      );
      setUpdates(snap);
      showToast("Saved Cart settings for next update");
      return true;
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Failed to save Cart overrides",
        true
      );
      return false;
    }
  };

  const dismissUpdates = async () => {
    setActiveOverlay(null);
    if (isDemo) {
      setUpdates((prev) => (prev ? { ...prev, dismissed_version: prev.latest_version } : prev));
      return;
    }
    try {
      const snap = await apiPost<PitUpdateSnapshot>(
        "/api/updates/dismiss",
        undefined,
        "Could not dismiss update notice"
      );
      setUpdates(snap);
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not dismiss update notice",
        true
      );
    }
  };

  const handleSetActiveEvent = async (
    eventCode: string,
    seasonYear?: number
  ) => {
    if (isDemo) return;
    try {
      const ev = await apiPost<{ event_code: string }>(
        "/api/event",
        { event_code: eventCode, season_year: seasonYear },
        "Could not set active event"
      );
      showToast(`Active event: ${ev.event_code}`);
      await refreshMatches();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not set active event", true);
      throw err;
    }
  };

  const handleApproveDrive = async (bundleId: string) => {
    if (isDemo) return;
    try {
      await apiPost(
        `/api/matches/${encodeURIComponent(bundleId)}/approve-drive`,
        { drive_approval: "approved" },
        "Could not approve bundle for Google Drive"
      );
      showToast("Approved & queued for Google Drive");
      await refreshMatches();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not approve bundle for Google Drive",
        true
      );
    }
  };

  const handleApproveAllReview = async (bundleIds: string[]) => {
    if (bundleIds.length === 0 || approvingAllReview) return;
    if (isDemo) {
      showToast(
        `Approved ${bundleIds.length} bundle${bundleIds.length === 1 ? "" : "s"} for Google Drive (demo)`
      );
      return;
    }
    setApprovingAllReview(true);
    let succeeded = 0;
    let failed = 0;
    try {
      for (const bundleId of bundleIds) {
        try {
          await apiPost(
            `/api/matches/${encodeURIComponent(bundleId)}/approve-drive`,
            { drive_approval: "approved" },
            "Could not approve bundle for Google Drive"
          );
          succeeded += 1;
        } catch {
          failed += 1;
        }
      }
      await refreshMatches();
      if (failed > 0 && succeeded > 0) {
        showToast(
          `Approved ${succeeded} bundle${succeeded === 1 ? "" : "s"}; ${failed} failed.`,
          true
        );
      } else if (failed > 0) {
        showToast(
          `Could not approve ${failed} Needs Review bundle${failed === 1 ? "" : "s"}.`,
          true
        );
      } else {
        showToast(
          `Approved ${succeeded} bundle${succeeded === 1 ? "" : "s"} & queued for Google Drive`
        );
      }
    } finally {
      setApprovingAllReview(false);
    }
  };

  const handleDeleteBundle = async (bundleId: string) => {
    if (isDemo) {
      showToast("Bundle deleted (demo)");
      return;
    }
    try {
      await apiDelete(
        `/api/matches/${encodeURIComponent(bundleId)}`,
        "Could not delete bundle"
      );
      showToast("Bundle deleted");
      await refreshMatches();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not delete bundle", true);
      throw err;
    }
  };

  const handleReassignBundle = async (matchLabel: string, eventCode: string) => {
    if (!reassignBundle || isDemo) return;
    try {
      await apiPost(
        `/api/matches/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`,
        { match_label: matchLabel, event_code: eventCode },
        "Could not reassign bundle"
      );
      showToast(`Reassigned to ${matchLabel}`);
      await refreshMatches();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not reassign bundle", true);
      throw err;
    }
  };

  const handleReassignToTestRun = async () => {
    if (!reassignBundle || isDemo) return;
    try {
      await apiPost(
        `/api/matches/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`,
        { bundle_kind: "test" },
        "Could not move bundle to Test Run"
      );
      showToast("Moved to Practice / Test Run");
      await refreshMatches();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not move bundle to Test Run",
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
          `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-file`,
          {
            relative_path: paths[0],
            match_label: matchLabel,
            event_code: eventCode,
          },
          "Could not move file"
        );
      } else {
        await apiPost(
          `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-files`,
          {
            relative_paths: paths,
            match_label: matchLabel,
            event_code: eventCode,
          },
          "Could not move files"
        );
      }
      showToast(`Moved ${paths.length} file${paths.length === 1 ? "" : "s"} to ${matchLabel}`);
      await refreshMatches();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not move file(s)", true);
      throw err;
    }
  };

  const handleMoveFileToTestRun = async () => {
    if (!moveFileTarget || isDemo) return;
    const paths = moveFileTarget.relativePaths;
    try {
      if (paths.length === 1) {
        await apiPost(
          `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-file`,
          {
            relative_path: paths[0],
            bundle_kind: "test",
          },
          "Could not move file to Test Run"
        );
      } else {
        await apiPost(
          `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-files`,
          {
            relative_paths: paths,
            bundle_kind: "test",
          },
          "Could not move files to Test Run"
        );
      }
      showToast(`Moved ${paths.length} file${paths.length === 1 ? "" : "s"} to Test Run`);
      await refreshMatches();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not move file(s) to Test Run",
        true
      );
      throw err;
    }
  };

  const restartPitAgent = async () => {
    if (isDemo) {
      showToast("Restarting Pit Agent…");
      return;
    }
    try {
      await apiPost("/api/system/restart", undefined, "Could not restart Pit Agent");
      showToast("Pit Agent is restarting…");
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Could not restart Pit Agent",
        true
      );
    }
  };
  const cartState = mapCartState(status);
  const shuttleState = mapShuttleState(status);
  const driveState = mapDriveState(status);
  const updateUi = mapUpdateState(status, updates);
  const totalCount = Math.max(status?.matches_total ?? 0, matches.length);

  return (
    <div className="stars flex h-screen w-screen flex-col overflow-hidden text-hig-ink-primary">
      <PitTopNavBar
        activeTab={tab}
        onSelectTab={(next) => {
          setActiveOverlay(null);
          setTab(next);
        }}
        teamNumber={status?.team_number ?? 118}
        eventCode={status?.active_event_code || activeEventCode || "—"}
        onEventClick={() => setShowEventPicker(true)}
        matchCount={totalCount}
        cartState={cartState}
        shuttleState={shuttleState}
        driveState={driveState}
        drivePendingCount={status?.upload_pending_count ?? 0}
        driveUploadPct={status?.upload_active_pct ?? null}
        updateState={updateUi.state}
        updateCount={updateUi.count}
        updateDismissed={updateUi.dismissed}
        onCartClick={() => {
          setActiveOverlay(null);
          setTab("pipeline");
        }}
        onShuttleClick={() => {
          const target: PitOverlayKind =
            shuttleState === "syncing"
              ? "shuttle_syncing"
              : shuttleState === "safe_to_remove"
                ? "shuttle_safe"
                : "shuttle_idle";
          setActiveOverlay((curr) =>
            curr === "shuttle_safe" ||
            curr === "shuttle_syncing" ||
            curr === "shuttle_idle"
              ? null
              : target
          );
        }}
        onDriveClick={() => {
          const target: PitOverlayKind =
            driveState === "attention"
              ? "drive_fault"
              : driveState === "uploading"
                ? "drive_uploading"
                : driveState === "disabled"
                  ? "drive_disabled"
                  : "drive_synced";
          setActiveOverlay((curr) => (curr === target ? null : target));
        }}
        onUpdateClick={() => {
          void refreshUpdates();
          setActiveOverlay((curr) => (curr === "updates" ? null : "updates"));
        }}
        onSettingsClick={() => {
          setActiveOverlay(null);
          setShowSettings(true);
        }}
      />

      {!isDemo && wsReconnecting && (
        <div
          role="alert"
          data-testid="pit-ws-reconnecting-banner"
          className="flex shrink-0 items-center justify-center gap-2 border-b border-hig-warn-border bg-hig-warn-surface px-4 py-2 text-[13px] font-semibold text-hig-warn-text"
        >
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>Connection to Pit Agent lost — reconnecting automatically…</span>
        </div>
      )}

      {/* Contextual Top-Right Pipeline Feedback Popover */}
      {activeOverlay && (
        <>
          <div
            aria-hidden="true"
            className="fixed inset-0 z-20"
            onPointerDown={() => setActiveOverlay(null)}
          />
          <div className="fixed top-[88px] right-6 z-30 w-[520px] max-w-[calc(100vw-32px)]">
            <PitFeedbackOverlay
              kind={
                activeOverlay === "shuttle_safe" ||
                activeOverlay === "shuttle_syncing" ||
                activeOverlay === "shuttle_idle"
                  ? shuttleState === "syncing"
                    ? "shuttle_syncing"
                    : shuttleState === "safe_to_remove"
                      ? "shuttle_safe"
                      : "shuttle_idle"
                  : activeOverlay
              }
              matchCount={totalCount}
              shuttleDetail={status?.shuttle_detail}
              scanningShuttle={scanningShuttle}
              onScanShuttle={triggerShuttleScan}
              activeFile={status?.upload_active_file ?? ""}
              pendingCount={status?.upload_pending_count ?? 0}
              completedCount={status?.upload_completed_count ?? 0}
              failedCount={status?.upload_failed_count ?? 0}
              uploadPct={status?.upload_active_pct ?? null}
              uploadLastError={status?.upload_last_error ?? null}
              rcloneEnabled={status?.rclone_enabled}
              updates={updates}
              checkingUpdates={checkingUpdates}
              recheckingDrive={recheckingDrive}
              onCheckUpdates={checkUpdatesNow}
              onRecheckDrive={recheckDrive}
              onOpenSettings={() => {
                setActiveOverlay(null);
                setShowSettings(true);
              }}
              onApplyPitUpdate={applyPitUpdate}
              onApplyCartUpdate={applyCartUpdate}
              onApplyAllUpdates={applyAllUpdates}
              onDismissUpdates={dismissUpdates}
              onDismiss={() => setActiveOverlay(null)}
              onRetry={retryUploads}
            />
          </div>
        </>
      )}

      {/* Transient Action Toast */}
      {toast && (
        <div
          role={toast.isError ? "alert" : "status"}
          aria-live="polite"
          className={`hig-popover-top-right fixed right-6 bottom-6 z-40 rounded-hig-control border px-4 py-3 text-[14px] font-semibold ${
            toast.isError
              ? "border-hig-err-border bg-hig-err-surface text-hig-err-text"
              : "border-hig-active-border bg-hig-active-surface text-hig-active-text"
          }`}
        >
          {toast.message}
        </div>
      )}

      {/* Main Scroll-Safe Workspace */}
      <main
        className={`min-h-0 flex-1 overflow-x-hidden ${
          tab === "matches" ? "overflow-hidden" : "overflow-y-auto"
        }`}
      >
        {tab === "matches" ? (
          <MatchesView
            matches={visibleMatches}
            events={events}
            eventFilter={eventFilter}
            onEventFilterChange={setEventFilter}
            selectedBundleId={selectedBundleId}
            onSelectBundle={(b) => setSelectedBundleId(b.bundle_id)}
            onSyncCartNow={triggerCartSync}
            onOpenAdvantageScope={openAdvantageScope}
            onOpenDoglogStudio={openDoglogStudio}
            onOpenFolder={openFolder}
            onApproveDrive={handleApproveDrive}
            onApproveAllReview={handleApproveAllReview}
            approvingAllReview={approvingAllReview}
            onReassignBundle={(b) => setReassignBundle(b)}
            onMoveFile={(bundle, file) =>
              setMoveFileTarget({
                bundle,
                relativePaths: [file.relative_path],
                suggestedMatchLabel: file.suggested_match_label,
              })
            }
            onMoveFilesBatch={(bundle, relativePaths) =>
              setMoveFileTarget({ bundle, relativePaths })
            }
            onDeleteBundle={(id) => {
              void handleDeleteBundle(id).catch(() => {});
            }}
            archiveRoot={status?.archive_root ?? "C:\\FRC_MatchData"}
            totalMatchesCount={totalCount}
            syncingCart={syncingCart}
            advantagescopeAvailable={
              isDemo ? true : Boolean(status?.advantagescope_available)
            }
            doglogStudioAvailable={
              isDemo ? false : Boolean(status?.doglog_studio_available)
            }
          />
        ) : (
          <PipelineView
            status={status}
            updates={updates}
            manualCartUrl={manualCartUrl}
            onManualCartUrlChange={setManualCartUrl}
            onSyncCart={triggerCartSync}
            onScanShuttle={triggerShuttleScan}
            onRetryUploads={retryUploads}
            onCheckUpdates={checkUpdatesNow}
            onApplyPitUpdate={applyPitUpdate}
            onApplyCartUpdate={applyCartUpdate}
            onApplyAllUpdates={applyAllUpdates}
            onSaveCartConfigOverrides={saveCartConfigOverrides}
            onRestartPitAgent={restartPitAgent}
            onBackToMatches={() => setTab("matches")}
            onSetActiveEvent={(ev) => handleSetActiveEvent(ev)}
            onOpenEventPicker={() => setShowEventPicker(true)}
            onOpenUnsortedVault={() => setShowUnsortedVault(true)}
            onOpenSettings={() => setShowSettings(true)}
            syncingCart={syncingCart}
            scanningShuttle={scanningShuttle}
            checkingUpdates={checkingUpdates}
          />
        )}
      </main>

      {showEventPicker && (
        <PitEventPickerModal
          activeEventCode={status?.active_event_code || activeEventCode}
          localEventCodes={Array.from(new Set(matches.map((m) => m.event_code)))}
          onClose={() => setShowEventPicker(false)}
          onSelectEvent={handleSetActiveEvent}
        />
      )}

      {showUnsortedVault && (
        <PitUnsortedVaultModal
          isDemo={isDemo}
          onClose={() => setShowUnsortedVault(false)}
          onMoveFiles={(bundle, relativePaths) => {
            setShowUnsortedVault(false);
            setMoveFileTarget({ bundle, relativePaths });
          }}
          onOpenAdvantageScope={openAdvantageScope}
          onOpenDoglogStudio={openDoglogStudio}
          onOpenFolder={openFolder}
          onDeleteBundle={handleDeleteBundle}
          advantagescopeAvailable={
            isDemo ? true : Boolean(status?.advantagescope_available)
          }
          doglogStudioAvailable={
            isDemo ? false : Boolean(status?.doglog_studio_available)
          }
        />
      )}

      {showSettings && (
        <PitSettingsModal
          isDemo={isDemo}
          unsortedFileCount={status?.unsorted_file_count ?? 0}
          rclonePath={status?.rclone_path ?? null}
          onClose={() => setShowSettings(false)}
          onOpenUnsortedVault={() => setShowUnsortedVault(true)}
          onRestartPitAgent={restartPitAgent}
          onConfigSaved={(msg) => showToast(msg)}
        />
      )}

      {reassignBundle && (
        <PitMatchPickerModal
          title={`Reassign bundle (${formatMatchDisplayLabel(reassignBundle.display_name, reassignBundle.season_year, reassignBundle.match_type, reassignBundle.match_number)})`}
          initialEventCode={
            ["UNMATCHED", "_UNSORTED", "_STAGING"].includes(reassignBundle.event_code)
              ? status?.active_event_code || "TEST"
              : reassignBundle.event_code
          }
          initialMatchLabel={reassignBundle.display_name}
          onSelectTestRun={handleReassignToTestRun}
          onClose={() => setReassignBundle(null)}
          onSubmit={handleReassignBundle}
        />
      )}

      {moveFileTarget && (
        <PitMatchPickerModal
          title={
            moveFileTarget.relativePaths.length > 1
              ? `Move ${moveFileTarget.relativePaths.length} files`
              : `Move ${moveFileTarget.relativePaths[0]?.split("/").pop() ?? "file"}`
          }
          initialEventCode={
            ["UNMATCHED", "_UNSORTED", "_STAGING"].includes(moveFileTarget.bundle.event_code)
              ? status?.active_event_code || "TEST"
              : moveFileTarget.bundle.event_code
          }
          initialMatchLabel={
            moveFileTarget.suggestedMatchLabel ||
            moveFileTarget.bundle.display_name
          }
          onSelectTestRun={handleMoveFileToTestRun}
          onClose={() => setMoveFileTarget(null)}
          onSubmit={handleMoveFile}
        />
      )}
    </div>
  );
}

export default App;
