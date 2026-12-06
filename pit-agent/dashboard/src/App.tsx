import { useEffect, useState } from "react";
import { MatchesView } from "./components/MatchesView";
import { PipelineView } from "./components/PipelineView";
import { PitStatesPreview } from "./components/PitStatesPreview";
import {
  PitFeedbackOverlay,
  type PitCartVisualState,
  type PitDriveVisualState,
  type PitFfmpegVisualState,
  type PitOverlayKind,
  type PitShuttleVisualState,
} from "./components/PitTopBarControls";
import { PitTopNavBar, type PitViewTab } from "./components/PitTopNavBar";
import { DEMO_PIT_MATCHES, DEMO_PIT_STATUS } from "./demoData";
import { APPLE_SPRINGS, useReducedMotion, useSpringValue } from "./motion/spring";
import type { MatchManifest, PitLiveStatus } from "./types";

function mapCartState(status: PitLiveStatus | null): PitCartVisualState {
  if (!status) return "waiting";
  if (status.cart_syncing) return "syncing";
  if (status.cart_connected) return "online";
  return "waiting";
}

function mapShuttleState(status: PitLiveStatus | null): PitShuttleVisualState {
  if (!status) return "disabled";
  if (status.shuttle_syncing) return "syncing";
  if (status.shuttle_safe_to_remove) return "safe_to_remove";
  if (status.shuttle_connected) return "safe_to_remove";
  return "disabled";
}

function mapFfmpegState(
  status: PitLiveStatus | null,
  tab: PitViewTab,
  isDemo: boolean
): PitFfmpegVisualState {
  if (!status) return "disabled";
  if (!status.ffmpeg_available) return "missing";
  if (isDemo && tab === "matches") return "ready";
  if (status.ffmpeg_active_file || status.ffmpeg_pending_count > 0) return "transcoding";
  return "ready";
}

function mapDriveState(status: PitLiveStatus | null): PitDriveVisualState {
  if (!status) return "disabled";
  if (!status.rclone_available) return "disabled";
  if (status.upload_failed_count > 0) return "attention";
  if (status.upload_active_file || status.upload_pending_count > 0) return "uploading";
  return "synced";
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
  const [toast, setToast] = useState<string | null>(null);
  const [activeOverlay, setActiveOverlay] = useState<PitOverlayKind | null>(null);

  const reducedMotion = useReducedMotion();
  const tabIndex = tab === "matches" ? 0 : 1;
  const springTabIndex = useSpringValue(tabIndex, APPLE_SPRINGS.view);

  const showToast = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(null), 3500);
  };

  const refreshMatches = async () => {
    if (isDemo) return;
    try {
      const resp = await fetch("/api/matches");
      if (resp.ok) {
        const list: MatchManifest[] = await resp.json();
        setMatches(list);
        setSelectedBundleId((prev) =>
          prev && list.some((m) => m.bundle_id === prev) ? prev : list[0]?.bundle_id ?? null
        );
      }
    } catch {
      // ignore transient network errors
    }
  };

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
          setStatus(JSON.parse(ev.data));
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
    const timer = window.setInterval(refreshMatches, 4000);
    return () => {
      active = false;
      ws?.close();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      window.clearInterval(timer);
    };
  }, [isDemo]);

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

  const openFolder = async (bundleId: string) => {
    if (isDemo) {
      showToast(`Opening local folder for ${bundleId}`);
      return;
    }
    await fetch(`/api/matches/${encodeURIComponent(bundleId)}/open-folder`, {
      method: "POST",
    });
  };

  const openAdvantageScope = async (bundleId: string) => {
    if (isDemo) {
      showToast(`Launching AdvantageScope for ${bundleId}`);
      return;
    }
    const resp = await fetch(
      `/api/matches/${encodeURIComponent(bundleId)}/open-advantagescope`,
      { method: "POST" }
    );
    if (!resp.ok) {
      showToast("AdvantageScope.exe not found — opening folder or configure executable path");
    }
  };

  const cartState = mapCartState(status);
  const shuttleState = mapShuttleState(status);
  const ffmpegState = mapFfmpegState(status, tab, isDemo);
  const driveState = mapDriveState(status);
  const totalCount = Math.max(status?.matches_total ?? 0, matches.length);

  const slideOffsetPx = reducedMotion ? 0 : (tabIndex - springTabIndex) * 28;

  return (
    <div className="relative flex h-screen w-screen flex-col overflow-hidden bg-hig-canvas text-hig-ink-primary">
      <PitTopNavBar
        activeTab={tab}
        onSelectTab={(next) => {
          setActiveOverlay(null);
          setTab(next);
        }}
        teamNumber={status?.team_number ?? 118}
        eventCode={activeEventCode}
        matchCount={totalCount}
        cartState={cartState}
        shuttleState={shuttleState}
        ffmpegState={ffmpegState}
        ffmpegQueuedCount={status?.ffmpeg_pending_count ?? 1}
        driveState={driveState}
        drivePendingCount={status?.upload_pending_count ?? 1}
        onCartClick={() => {
          setActiveOverlay(null);
          setTab("pipeline");
        }}
        onShuttleClick={() =>
          setActiveOverlay((curr) =>
            curr === "shuttle_safe" ? null : "shuttle_safe"
          )
        }
        onFfmpegClick={() => {
          setActiveOverlay(null);
          setTab("pipeline");
        }}
        onDriveClick={() => {
          const target: PitOverlayKind =
            driveState === "attention" ? "drive_fault" : "drive_uploading";
          setActiveOverlay((curr) => (curr === target ? null : target));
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
              kind={activeOverlay}
              matchCount={totalCount}
              activeFile={status?.upload_active_file ?? "P15_field.mp4"}
              pendingCount={status?.upload_pending_count ?? 1}
              failedCount={status?.upload_failed_count ?? 0}
              progressPct={72}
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
          className="hig-popover-top-right fixed right-6 bottom-6 z-40 rounded-hig-control border border-hig-active-border bg-hig-active-surface px-4 py-3 text-[14px] font-semibold text-hig-active-text shadow-hig-overlay"
        >
          {toast}
        </div>
      )}

      {/* Main Scroll-Safe Workspace */}
      <main
        className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden"
        style={{
          transform:
            Math.abs(slideOffsetPx) < 0.2
              ? undefined
              : `translate3d(${slideOffsetPx.toFixed(1)}px, 0, 0)`,
        }}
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
            archiveRoot={status?.archive_root ?? "C:\\FRC_MatchData"}
            totalMatchesCount={totalCount}
            syncingCart={syncingCart}
          />
        ) : (
          <PipelineView
            status={status}
            manualCartUrl={manualCartUrl}
            onManualCartUrlChange={setManualCartUrl}
            onSyncCart={triggerCartSync}
            onScanShuttle={triggerShuttleScan}
            onRetryUploads={retryUploads}
            onBackToMatches={() => setTab("matches")}
            syncingCart={syncingCart}
            scanningShuttle={scanningShuttle}
          />
        )}
      </main>
    </div>
  );
}

export default App;
