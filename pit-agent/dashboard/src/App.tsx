import { useCallback, useEffect, useRef, useState } from "react";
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
import type {
  MatchManifest,
  PitLiveStatus,
  PitUpdateSnapshot,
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
  if (!status.rclone_available) return "disabled";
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
    isDemo ? "2026_TXMAN" : "ALL"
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
  const [toast, setToast] = useState<string | null>(null);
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

  const showToast = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(null), 3500);
  };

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

    const connectWs = () => {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/status`);
      ws.onmessage = (ev) => {
        if (!active) return;
        try {
          const next: PitLiveStatus = JSON.parse(ev.data);
          const comparableKey = JSON.stringify({ ...next, updated_at: "" });
          if (comparableKey !== lastStatusKeyRef.current) {
            lastStatusKeyRef.current = comparableKey;
            setStatus(next);
          }
        } catch {
          // ignore malformed payload
        }
      };
      ws.onclose = () => {
        if (active) reconnectTimer = window.setTimeout(connectWs, 2500);
      };
    };

    fetch("/api/status")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && active) setStatus(d);
      })
      .catch(() => {});

    connectWs();
    refreshMatches();
    refreshUpdates();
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
      ws?.close();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      window.clearInterval(matchesTimer);
      window.clearInterval(updatesTimer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [isDemo]);

  useEffect(() => {
    if (isDemo) return;
    const busyStates = ["downloading", "transferring", "installing", "restarting", "requested"];
    const isUpdateBusy =
      busyStates.includes(updates?.state ?? "") ||
      busyStates.includes(updates?.cart_update_state ?? "");
    if (!isUpdateBusy) return;
    const timer = window.setInterval(() => {
      void refreshUpdates();
    }, 1500);
    return () => window.clearInterval(timer);
  }, [isDemo, updates?.state, updates?.cart_update_state]);

  useEffect(() => {
    if (!activeOverlay) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setActiveOverlay(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [activeOverlay]);

  const events = Array.from(new Set(matches.map((m) => m.event_dir))).sort();
  const visibleMatches =
    eventFilter === "ALL"
      ? matches
      : matches.filter((m) => m.event_dir === eventFilter);

  const activeEventCode =
    visibleMatches[0]?.event_code ||
    matches[0]?.event_code ||
    "TXMAN";

  const triggerCartSync = async () => {
    setSyncingCart(true);
    try {
      if (isDemo) {
        showToast("Cart sync complete (+0 new files)");
        return;
      }
      const resp = await fetch("/api/sync/cart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cart_url: manualCartUrl.trim() || null }),
      });
      if (resp.ok) {
        const res = await resp.json();
        showToast(`Cart sync complete (+${res.pulled} files)`);
        await refreshMatches();
      } else {
        const err = await resp.json().catch(() => null);
        const detail =
          err && typeof err.detail === "string" && err.detail.trim()
            ? err.detail
            : `Cart sync failed (${resp.status})`;
        showToast(detail);
      }
    } catch {
      showToast("Could not reach Cart Hub");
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
      const resp = await fetch("/api/sync/shuttle", { method: "POST" });
      if (resp.ok) {
        const res = await resp.json();
        showToast(`Shuttle scan complete (+${res.pulled} files)`);
        await refreshMatches();
      }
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
    const resp = await fetch("/api/upload/retry", { method: "POST" });
    if (resp.ok) {
      const res = await resp.json();
      showToast(`Queued ${res.queued} pending files for Google Shared Drive`);
      setActiveOverlay(null);
    }
  };

  const recheckDrive = async () => {
    setRecheckingDrive(true);
    try {
      if (isDemo) {
        showToast("rclone still not found in PATH");
        return;
      }
      const resp = await fetch("/api/diagnostics/recheck", { method: "POST" });
      if (resp.ok) {
        const res = await resp.json();
        if (res.rclone_available) {
          showToast(
            res.upload_pending_count > 0
              ? `Google Shared Drive online · ${res.upload_pending_count} pending`
              : "Google Shared Drive online"
          );
          setActiveOverlay(null);
        } else {
          showToast("rclone still unavailable — check config or PATH");
        }
      }
    } catch {
      showToast("Failed to recheck rclone");
    } finally {
      setRecheckingDrive(false);
    }
  };

  const openFolder = async (bundleId: string) => {
    if (isDemo) {
      showToast(`Opening local folder for ${bundleId}`);
      return;
    }
    await fetch(`/api/matches/${encodeURIComponent(bundleId)}/open-folder`, {
      method: "POST",
    });
  };

  const openAdvantageScope = async (bundleId: string, relativePath?: string) => {
    if (isDemo) {
      showToast(`Launching AdvantageScope for ${bundleId}`);
      return;
    }
    const resp = await fetch(
      `/api/matches/${encodeURIComponent(bundleId)}/open-advantagescope`,
      {
        method: "POST",
        headers: relativePath ? { "Content-Type": "application/json" } : undefined,
        body: relativePath ? JSON.stringify({ relative_path: relativePath }) : undefined,
      }
    );
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Failed to launch AdvantageScope" }));
      showToast(err.detail || "AdvantageScope executable not found — configure path in Settings");
      return;
    }
    const data = await resp.json().catch(() => ({}));
    showToast(`Opened ${data.filename || bundleId} in AdvantageScope`);
  };

  const checkUpdatesNow = async () => {
    setCheckingUpdates(true);
    try {
      if (isDemo) {
        showToast("Checked GitHub Releases · v1.1.0 available");
        return;
      }
      const resp = await fetch("/api/updates/check", { method: "POST" });
      if (resp.ok) {
        const snap: PitUpdateSnapshot = await resp.json();
        setUpdates(snap);
        showToast(snap.detail || "Checked for updates");
      }
    } catch {
      showToast("Could not reach GitHub Releases");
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
      const resp = await fetch("/api/updates/apply-pit", { method: "POST" });
      if (resp.ok) {
        showToast("Pit Station is updating & restarting…");
        await refreshUpdates();
      } else {
        const err = await resp.json().catch(() => ({ detail: "Update failed" }));
        showToast(err.detail || "Pit update failed");
      }
    } catch {
      showToast("Could not start Pit update");
    }
  };

  const applyCartUpdate = async () => {
    if (isDemo) {
      showToast("Pushing v1.1.0 to Cart Hub over Ethernet…");
      setActiveOverlay(null);
      return;
    }
    try {
      const resp = await fetch("/api/updates/apply-cart", { method: "POST" });
      if (resp.ok) {
        const data = await resp.json().catch(() => ({}));
        if (data?.status === "awaiting_cart_confirmation") {
          showToast(
            `Tap "Update Cart Now" on the Cart touchscreen to install v${data.version ?? ""}.`
          );
        } else {
          showToast("Pushed update to Cart Hub — Cart is restarting…");
        }
        await refreshUpdates();
      } else {
        const err = await resp.json().catch(() => ({ detail: "Cart update failed" }));
        showToast(err.detail || "Cart update failed");
      }
    } catch {
      showToast("Could not push update to Cart Hub");
    }
  };

  const applyAllUpdates = async () => {
    if (isDemo) {
      showToast("Updating Cart Hub first, then Pit Station…");
      setActiveOverlay(null);
      return;
    }
    try {
      const resp = await fetch("/api/updates/apply-all", { method: "POST" });
      if (resp.ok) {
        const data = await resp.json().catch(() => ({}));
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
      } else {
        const err = await resp.json().catch(() => ({ detail: "Update failed" }));
        showToast(err.detail || "Update failed");
      }
    } catch {
      showToast("Could not start combined update");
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
      const resp = await fetch("/api/updates/cart-config-overrides", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ overrides }),
      });
      if (resp.ok) {
        const snap: PitUpdateSnapshot = await resp.json();
        setUpdates(snap);
        showToast("Saved Cart settings for next update");
        return true;
      }
      const err = await resp.json().catch(() => ({ detail: "Failed to save Cart overrides" }));
      showToast(err.detail || "Failed to save Cart overrides");
      return false;
    } catch {
      showToast("Could not reach Pit Agent to save Cart overrides");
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
      const resp = await fetch("/api/updates/dismiss", { method: "POST" });
      if (resp.ok) setUpdates(await resp.json());
    } catch {
      // ignore
    }
  };

  const handleSetActiveEvent = async (
    eventCode: string,
    seasonYear?: number
  ) => {
    if (isDemo) return;
    const resp = await fetch("/api/event", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event_code: eventCode, season_year: seasonYear }),
    });
    if (resp.ok) {
      const ev = await resp.json();
      showToast(`Active event: ${ev.event_code}`);
      await refreshMatches();
    }
  };

  const handleApproveDrive = async (bundleId: string) => {
    if (isDemo) return;
    const resp = await fetch(
      `/api/matches/${encodeURIComponent(bundleId)}/approve-drive`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ drive_approval: "approved" }),
      }
    );
    if (resp.ok) {
      showToast("Approved & queued for Google Drive");
      await refreshMatches();
    }
  };

  const handleDeleteBundle = async (bundleId: string) => {
    if (isDemo) return;
    const resp = await fetch(`/api/matches/${encodeURIComponent(bundleId)}`, {
      method: "DELETE",
    });
    if (resp.ok) {
      showToast("Bundle deleted");
      await refreshMatches();
    }
  };

  const handleReassignBundle = async (matchLabel: string, eventCode: string) => {
    if (!reassignBundle || isDemo) return;
    const resp = await fetch(
      `/api/matches/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ match_label: matchLabel, event_code: eventCode }),
      }
    );
    if (resp.ok) {
      showToast(`Reassigned to ${matchLabel}`);
      await refreshMatches();
    }
  };

  const handleReassignToTestRun = async () => {
    if (!reassignBundle || isDemo) return;
    await fetch(
      `/api/matches/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bundle_kind: "test" }),
      }
    );
    showToast("Moved to Practice / Test Run");
    await refreshMatches();
  };

  const handleMoveFile = async (matchLabel: string, eventCode: string) => {
    if (!moveFileTarget || isDemo) return;
    const paths = moveFileTarget.relativePaths;
    const resp =
      paths.length === 1
        ? await fetch(
            `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-file`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                relative_path: paths[0],
                match_label: matchLabel,
                event_code: eventCode,
              }),
            }
          )
        : await fetch(
            `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-files`,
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
    if (resp.ok) {
      showToast(`Moved ${paths.length} file${paths.length === 1 ? "" : "s"} to ${matchLabel}`);
      await refreshMatches();
    }
  };

  const handleMoveFileToTestRun = async () => {
    if (!moveFileTarget || isDemo) return;
    const paths = moveFileTarget.relativePaths;
    if (paths.length === 1) {
      await fetch(
        `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-file`,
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
        `/api/matches/${encodeURIComponent(moveFileTarget.bundle.bundle_id)}/move-files`,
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
    showToast(`Moved ${paths.length} file${paths.length === 1 ? "" : "s"} to Test Run`);
    await refreshMatches();
  };

  const restartPitAgent = async () => {
    if (isDemo) {
      showToast("Restarting Pit Agent…");
      return;
    }
    try {
      const resp = await fetch("/api/system/restart", { method: "POST" });
      if (resp.ok) {
        showToast("Pit Agent is restarting…");
      } else {
        const err = await resp.json().catch(() => ({ detail: "Restart failed" }));
        showToast(err.detail || "Could not restart Pit Agent");
      }
    } catch {
      showToast("Could not reach Pit Agent");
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
        eventCode={status?.active_event_code || activeEventCode}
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
          refreshUpdates();
          setActiveOverlay((curr) => (curr === "updates" ? null : "updates"));
        }}
        onSettingsClick={() => {
          setActiveOverlay(null);
          setShowSettings(true);
        }}
      />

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
              updates={updates}
              checkingUpdates={checkingUpdates}
              recheckingDrive={recheckingDrive}
              onCheckUpdates={checkUpdatesNow}
              onRecheckDrive={recheckDrive}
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
          role="status"
          aria-live="polite"
          className="hig-popover-top-right fixed right-6 bottom-6 z-40 rounded-hig-control border border-hig-active-border bg-hig-active-surface px-4 py-3 text-[14px] font-semibold text-hig-active-text"
        >
          {toast}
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
            onOpenFolder={openFolder}
            onApproveDrive={handleApproveDrive}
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
            onDeleteBundle={handleDeleteBundle}
            archiveRoot={status?.archive_root ?? "C:\\FRC_MatchData"}
            totalMatchesCount={totalCount}
            syncingCart={syncingCart}
            advantagescopeAvailable={
              isDemo ? true : Boolean(status?.advantagescope_available)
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
          onClose={() => setShowUnsortedVault(false)}
          onMoveFiles={(bundle, relativePaths) => {
            setShowUnsortedVault(false);
            setMoveFileTarget({ bundle, relativePaths });
          }}
          onOpenAdvantageScope={openAdvantageScope}
          onOpenFolder={openFolder}
          onDeleteBundle={handleDeleteBundle}
          advantagescopeAvailable={
            isDemo ? true : Boolean(status?.advantagescope_available)
          }
        />
      )}

      {showSettings && (
        <PitSettingsModal
          unsortedFileCount={status?.unsorted_file_count ?? 0}
          onClose={() => setShowSettings(false)}
          onOpenUnsortedVault={() => setShowUnsortedVault(true)}
          onRestartPitAgent={restartPitAgent}
          onConfigSaved={(msg) => showToast(msg)}
        />
      )}

      {reassignBundle && (
        <PitMatchPickerModal
          title={`Reassign bundle (${reassignBundle.display_name})`}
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
