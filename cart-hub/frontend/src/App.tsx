import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { ArchiveView } from "./components/ArchiveView";
import { BrowseLogsModal } from "./components/BrowseLogsModal";
import { DriverStationView } from "./components/DriverStationView";
import { IconStatesPreview } from "./components/IconStatesPreview";
import { LiveView } from "./components/LiveView";
import { MatchKeypadModal } from "./components/MatchKeypadModal";
import { PickMediaModal } from "./components/PickMediaModal";
import { PressableButton } from "./components/PressableButton";
import { SystemView } from "./components/SystemView";
import {
  UsbFeedbackOverlay,
  type DsVisualState,
  type PitVisualState,
  type UsbVisualState,
} from "./components/TopBarControls";
import { TopNavBar, type CartViewTab } from "./components/TopNavBar";
import { DEMO_BUNDLES, DEMO_CONFIG, DEMO_DIAG, DEMO_STATUS } from "./demoData";
import { APPLE_SPRINGS, useReducedMotion, useSpringValue } from "./motion/spring";
import type {
  CartConfig,
  CartLiveStatus,
  DiagnosticsSnapshot,
  MatchManifest,
} from "./types";
import { formatBytes, playCompletionChime } from "./utils";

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

function tabIndex(tab: CartViewTab): number {
  if (tab === "live") return 0;
  if (tab === "archive") return 1;
  return 2;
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
  const [showMatchKeypad, setShowMatchKeypad] = useState(false);
  const [reassignBundle, setReassignBundle] = useState<MatchManifest | null>(null);
  const [showBrowseLogs, setShowBrowseLogs] = useState(false);
  const [showPickMedia, setShowPickMedia] = useState(false);
  const [selectedBundleDetail, setSelectedBundleDetail] = useState<MatchManifest | null>(null);

  const prevSafeRobotRef = useRef(false);
  const prevSafeMediaRef = useRef(false);
  const prevDebriefReadyRef = useRef(false);
  const prevShuttleStateRef = useRef<string | null>(null);

  const reducedMotion = useReducedMotion();
  const activeTabProgress = useSpringValue(tabIndex(tab), APPLE_SPRINGS.view);

  const refreshBundles = async () => {
    if (isDemo) return;
    setRefreshingBundles(true);
    try {
      const resp = await fetch("/api/bundles");
      if (resp.ok) {
        const list: MatchManifest[] = await resp.json();
        setBundles(list);
        setSelectedBundleId((prev) =>
          prev && list.some((b) => b.bundle_id === prev) ? prev : list[0]?.bundle_id ?? null
        );
      }
    } catch {
      // ignore transient network errors
    } finally {
      setRefreshingBundles(false);
    }
  };

  const refreshConfigAndDiag = async () => {
    if (isDemo) return;
    setCheckingDiag(true);
    try {
      const [cfgResp, diagResp] = await Promise.all([
        fetch("/api/config"),
        fetch("/api/diagnostics"),
      ]);
      if (cfgResp.ok) setConfig(await cfgResp.json());
      if (diagResp.ok) setDiag(await diagResp.json());
    } catch {
      // ignore
    } finally {
      setCheckingDiag(false);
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
      setStatus(next);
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
    const archiveTimer = window.setInterval(refreshBundles, 5000);

    return () => {
      active = false;
      ws?.close();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      window.clearInterval(archiveTimer);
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

  const handleEjectShuttle = async () => {
    if (isDemo) {
      setStatus((prev) => (prev ? { ...prev, shuttle_state: "safe_to_pull" } : prev));
      return;
    }
    await fetch("/api/shuttle/eject", { method: "POST" });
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

  const handleStartNewSession = async () => {
    if (!isDemo) {
      await fetch("/api/session/new", { method: "POST" });
      await refreshBundles();
    }
    setTab("live");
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
  // On Archive in demo mode, surface the 1 pending Pit sync badge matching Cart — Archive — Apple HIG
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

  const slideOffsetPx = reducedMotion
    ? 0
    : (tabIndex(tab) - activeTabProgress) * 28;

  return (
    <div className="relative flex h-screen w-screen flex-col overflow-hidden bg-hig-canvas text-hig-ink-primary">
      <TopNavBar
        activeTab={tab}
        onSelectTab={handleSelectTab}
        teamNumber={status?.team_number ?? config?.team_number ?? 118}
        eventCode={status?.event_code ?? config?.default_event_code ?? "TXMAN"}
        matchCount={matchCount}
        usbState={usbVisualState}
        usbRemainingFiles={usbRemainingFiles}
        usbProgressPct={usbProgressPct}
        usbPopoverOpen={usbPopoverOpen}
        onUsbClick={() => setUsbPopoverOpen((v) => !v)}
        pitState={pitVisualState}
        pitPendingCount={effectivePendingPit}
        onPitClick={() => handleSelectTab("system")}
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

      {/* Main Workspace with Interruptible Spring View Transition */}
      <main
        className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden"
        style={{
          transform:
            Math.abs(slideOffsetPx) < 0.2
              ? undefined
              : `translate3d(${slideOffsetPx.toFixed(1)}px, 0, 0)`,
        }}
      >
        {tab === "live" && (
          <LiveView
            status={status}
            onOpenMatchKeypad={() => setShowMatchKeypad(true)}
            onOpenBrowseLogs={() => setShowBrowseLogs(true)}
            onOpenPickMedia={() => setShowPickMedia(true)}
          />
        )}

        {tab === "archive" && (
          <ArchiveView
            bundles={bundles}
            selectedBundleId={selectedBundleId}
            onSelectBundle={(b) => setSelectedBundleId(b.bundle_id)}
            onOpenBundleDetail={(b) => setSelectedBundleDetail(b)}
            onRefresh={refreshBundles}
            onStartNewSession={handleStartNewSession}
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
            onBackToLive={() => handleSelectTab("live")}
            onToggleSetting={handleToggleSetting}
            onSaveIdentity={saveTeamEventConfig}
            onRequestUpdate={handleRequestUpdate}
            onDismissUpdate={handleDismissUpdate}
            checking={checkingDiag}
          />
        )}
      </main>

      {/* Modals */}
      {showMatchKeypad && (
        <MatchKeypadModal
          title="Switch active match"
          initialEventCode={status?.event_code ?? config?.default_event_code ?? "TXMAN"}
          initialMatchLabel={status?.session.display_name ?? "Q1"}
          onClose={() => setShowMatchKeypad(false)}
          onSubmit={handleSetMatch}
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
          onClose={() => setReassignBundle(null)}
          onSubmit={handleReassignBundle}
        />
      )}

      {showBrowseLogs && (
        <BrowseLogsModal
          onClose={() => setShowBrowseLogs(false)}
          onDownloadComplete={refreshBundles}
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
          <div className="hig-modal-sheet flex max-h-[88vh] w-full max-w-2xl flex-col rounded-hig-card border border-hig-sep-subtle bg-hig-surface p-6 text-left shadow-hig-overlay">
            <div className="mb-4 flex items-center justify-between gap-3">
              <div>
                <h3 className="text-[22px] font-extrabold tracking-[-0.02em] text-hig-ink-primary hig-tabular">
                  {selectedBundleDetail.display_name} · {selectedBundleDetail.event_code}
                </h3>
                <div className="font-mono text-[13px] text-hig-ink-tertiary">
                  {selectedBundleDetail.bundle_id}
                </div>
              </div>
              <PressableButton
                onClick={() => setSelectedBundleDetail(null)}
                aria-label="Close bundle details"
                className="flex h-12 w-12 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary shadow-hig-control hig-hover-surface"
              >
                <X className="h-5 w-5" />
              </PressableButton>
            </div>

            <div className="flex-1 space-y-2 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
              {selectedBundleDetail.files.map((f) => (
                <div
                  key={f.relative_path}
                  className="flex items-center justify-between gap-3 rounded-hig-sm border border-hig-sep-hairline bg-hig-surface px-4 py-3"
                >
                  <div className="min-w-0">
                    <div className="truncate font-mono text-[14px] font-medium text-hig-ink-primary">
                      {f.relative_path}
                    </div>
                    <div className="text-[12px] text-hig-ink-tertiary">
                      {f.category} · {f.source_device}
                    </div>
                  </div>
                  <div className="shrink-0 font-mono text-[14px] font-semibold text-hig-ink-secondary hig-tabular">
                    {formatBytes(f.size_bytes)}
                  </div>
                </div>
              ))}
            </div>

            <div className="mt-5 flex justify-end gap-3">
              <PressableButton
                onClick={() => setReassignBundle(selectedBundleDetail)}
                className="flex h-[52px] items-center justify-center rounded-hig-control border border-hig-warn-border bg-hig-warn-surface px-5 text-[15px] font-bold text-hig-warn-text"
              >
                Change match label
              </PressableButton>
              <PressableButton
                onClick={() => setSelectedBundleDetail(null)}
                className="flex h-[52px] items-center justify-center rounded-hig-control bg-hig-brand px-6 text-[15px] font-bold text-hig-ink-inverse shadow-hig-control"
              >
                Done
              </PressableButton>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default App;
