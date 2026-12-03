import { useEffect, useRef, useState } from "react";
import {
  Activity,
  CheckCircle2,
  Edit3,
  FolderArchive,
  Network,
  PlusCircle,
  RefreshCw,
  Settings,
  Tablet,
  Usb,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import { BrowseLogsModal } from "./components/BrowseLogsModal";
import { DriverStationView } from "./components/DriverStationView";
import { MatchKeypadModal } from "./components/MatchKeypadModal";
import { PickMediaModal } from "./components/PickMediaModal";
import type {
  CardStatus,
  CartConfig,
  CartLiveStatus,
  DebriefDeviceState,
  DeviceTransferState,
  DiagnosticsSnapshot,
  MatchManifest,
  ShuttleState,
} from "./types";
import { formatBytes, formatTime, playCompletionChime } from "./utils";

type TabKey = "live" | "archive" | "network";

function cardHeaderColors(status: CardStatus): string {
  switch (status) {
    case "transferring":
      return "border-active-border bg-active-surface text-active-text";
    case "attention":
      return "border-warn-border bg-warn-surface text-warn-text";
    case "complete":
      return "border-ok-border bg-ok-surface text-ok-text";
    case "error":
      return "border-err-border bg-err-surface text-err-text";
    default:
      return "border-border-subtle bg-surface-alt text-ink-secondary";
  }
}

function cardBorderColors(status: CardStatus): string {
  switch (status) {
    case "transferring":
      return "border-active-border";
    case "attention":
      return "border-warn-border";
    case "complete":
      return "border-ok-border";
    case "error":
      return "border-err-border";
    default:
      return "border-border-subtle";
  }
}

function formatCardStatus(status: CardStatus): string {
  switch (status) {
    case "transferring":
      return "Transferring";
    case "attention":
      return "Attention";
    case "complete":
      return "Complete";
    case "error":
      return "Error";
    default:
      return "Idle";
  }
}

function formatShuttleState(state?: ShuttleState): string {
  switch (state) {
    case "syncing":
      return "Syncing";
    case "synced":
      return "Synced";
    case "ejecting":
      return "Ejecting";
    case "safe_to_pull":
      return "Safe to unplug";
    case "error":
      return "Error";
    default:
      return "Disconnected";
  }
}

function DeviceRow({ device }: { device: DeviceTransferState }) {
  const dotColor =
    device.status === "complete"
      ? "bg-ok"
      : device.status === "transferring"
        ? "bg-active animate-pulse"
        : device.status === "flushing" || device.status === "attention"
          ? "bg-warn animate-pulse"
          : device.status === "error"
            ? "bg-err"
            : device.connected
              ? "bg-active"
              : "bg-border-strong";

  return (
    <div className="rounded-md border border-border-subtle bg-inset p-3 text-left">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className={`h-2 w-2 shrink-0 rounded-sm ${dotColor}`} />
          <span className="truncate text-sm font-bold text-ink-primary">{device.name}</span>
        </div>
        <span className="shrink-0 text-xs font-semibold text-ink-muted">
          {device.status === "transferring"
            ? `${device.progress_pct.toFixed(0)}%`
            : device.status.toUpperCase()}
        </span>
      </div>
      <div className="mt-1 truncate font-mono text-xs text-ink-muted">
        {device.current_file || device.detail}
      </div>
      {(device.status === "transferring" || device.status === "complete") && (
        <div className="mt-2">
          <div className="h-2 w-full overflow-hidden rounded-sm bg-surface-alt">
            <div
              className={`h-full transition-all duration-200 ${
                device.status === "complete" ? "bg-ok" : "bg-active"
              }`}
              style={{ width: `${Math.min(100, Math.max(0, device.progress_pct))}%` }}
            />
          </div>
          {device.status === "transferring" && (
            <div className="mt-2 flex items-center justify-between gap-2 text-xs font-semibold text-active-text">
              <span>{device.speed_mbps.toFixed(1)} MB/s</span>
              <span>
                {formatBytes(device.bytes_done)} / {formatBytes(device.bytes_total)}
                {device.eta_seconds !== null ? `, ~${device.eta_seconds.toFixed(0)}s left` : ""}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function DebriefDeviceRow({ device }: { device: DebriefDeviceState }) {
  const dotColor =
    device.ready_to_unplug || device.status === "ready"
      ? "bg-ok"
      : device.status === "syncing"
        ? "bg-active animate-pulse"
        : device.status === "error"
          ? "bg-err"
          : device.connected
            ? "bg-active"
            : "bg-border-strong";

  return (
    <div className="rounded-md border border-border-subtle bg-inset p-3 text-left">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className={`h-2 w-2 shrink-0 rounded-sm ${dotColor}`} />
          <span className="truncate text-sm font-bold text-ink-primary">{device.label}</span>
          {device.synced_display_name && (
            <span className="rounded-sm border border-active-border bg-active-surface px-1.5 py-0.5 text-[11px] font-black text-active-text">
              {device.synced_display_name}
            </span>
          )}
        </div>
        <span className="shrink-0 text-xs font-semibold text-ink-muted">
          {device.status === "syncing"
            ? `${device.progress_pct.toFixed(0)}%`
            : device.ready_to_unplug
              ? "READY TO GRAB"
              : device.status.toUpperCase()}
        </span>
      </div>
      <div className="mt-1 truncate font-mono text-xs text-ink-muted">
        {device.detail || (device.connected ? "Docked on cart Ethernet" : "Unplugged")}
      </div>
      {(device.status === "syncing" || device.ready_to_unplug) && (
        <div className="mt-2 h-2 w-full overflow-hidden rounded-sm bg-surface-alt">
          <div
            className={`h-full transition-all duration-200 ${
              device.ready_to_unplug ? "bg-ok" : "bg-active"
            }`}
            style={{ width: `${Math.min(100, Math.max(0, device.progress_pct))}%` }}
          />
        </div>
      )}
    </div>
  );
}

export function App() {
  if (window.location.pathname.startsWith("/ds")) {
    return <DriverStationView />;
  }

  const [tab, setTab] = useState<TabKey>("live");
  const [status, setStatus] = useState<CartLiveStatus | null>(null);
  const [bundles, setBundles] = useState<MatchManifest[]>([]);
  const [config, setConfig] = useState<CartConfig | null>(null);
  const [diag, setDiag] = useState<DiagnosticsSnapshot | null>(null);
  const [wsConnected, setWsConnected] = useState(false);

  const [showMatchKeypad, setShowMatchKeypad] = useState(false);
  const [reassignBundle, setReassignBundle] = useState<MatchManifest | null>(null);
  const [showBrowseLogs, setShowBrowseLogs] = useState(false);
  const [showPickMedia, setShowPickMedia] = useState(false);
  const [selectedBundleDetail, setSelectedBundleDetail] = useState<MatchManifest | null>(null);

  const prevSafeRobotRef = useRef(false);
  const prevSafeMediaRef = useRef(false);
  const prevDebriefReadyRef = useRef(false);

  const refreshBundles = async () => {
    try {
      const resp = await fetch("/api/bundles");
      if (resp.ok) setBundles(await resp.json());
    } catch {
      // ignore transient network errors
    }
  };

  const refreshConfigAndDiag = async () => {
    try {
      const [cfgResp, diagResp] = await Promise.all([
        fetch("/api/config"),
        fetch("/api/diagnostics"),
      ]);
      if (cfgResp.ok) setConfig(await cfgResp.json());
      if (diagResp.ok) setDiag(await diagResp.json());
    } catch {
      // ignore
    }
  };

  useEffect(() => {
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
      prevSafeRobotRef.current = next.robot_safe_to_power_off;
      prevSafeMediaRef.current = next.media_safe_to_unplug;
      prevDebriefReadyRef.current = Boolean(next.debrief_any_ready);
      setStatus(next);
    };

    const connectWs = () => {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/status`);
      ws.onopen = () => setWsConnected(true);
      ws.onmessage = (ev) => {
        try {
          handleNewStatus(JSON.parse(ev.data));
        } catch {
          // ignore malformed payload
        }
      };
      ws.onclose = () => {
        setWsConnected(false);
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
  }, []);

  const handleSetMatch = async (matchLabel: string, eventCode: string) => {
    await fetch("/api/session/match", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ match_label: matchLabel, event_code: eventCode }),
    });
    await refreshBundles();
  };

  const handleReassignBundle = async (matchLabel: string, eventCode: string) => {
    if (!reassignBundle) return;
    await fetch(`/api/bundles/${encodeURIComponent(reassignBundle.bundle_id)}/reassign`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ match_label: matchLabel, event_code: eventCode }),
    });
    setReassignBundle(null);
    setSelectedBundleDetail(null);
    await refreshBundles();
  };

  const handleEjectShuttle = async () => {
    await fetch("/api/shuttle/eject", { method: "POST" });
  };

  const handleToggleSetting = async (field: keyof CartConfig, val: boolean) => {
    if (!config) return;
    const resp = await fetch("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ [field]: val }),
    });
    if (resp.ok) setConfig(await resp.json());
  };

  const saveTeamEventConfig = async (
    teamNumber: number,
    defaultEventCode: string,
    roborioHost: string
  ) => {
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

  const debriefDevices = status?.debrief_devices ?? [];
  const debriefCardStatus: CardStatus = status?.debrief_any_ready
    ? "complete"
    : debriefDevices.some((d) => d.status === "syncing")
      ? "transferring"
      : debriefDevices.some((d) => d.status === "error")
        ? "error"
        : "idle";

  const shuttleCardStatus: CardStatus =
    status?.shuttle_state === "safe_to_pull" || status?.shuttle_state === "synced"
      ? "complete"
      : status?.shuttle_state === "syncing"
        ? "transferring"
        : status?.shuttle_state === "ejecting"
          ? "attention"
          : status?.shuttle_state === "error"
            ? "error"
            : "idle";

  return (
    <div className="flex h-screen w-screen flex-col bg-canvas text-ink-primary">
      {/* Top Bar */}
      <header className="flex h-16 shrink-0 items-center justify-between gap-3 border-b border-border-subtle bg-surface px-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 items-center rounded-md bg-brand px-3 text-sm font-black tracking-wide text-ink-inverse">
            TEAM {status?.team_number ?? 118}
          </div>
          <div className="flex h-10 items-center rounded-md border border-border-subtle bg-inset px-3 text-sm font-bold text-ink-secondary">
            Event: {status?.event_code ?? "TXHOU"}
          </div>
          <button
            type="button"
            onClick={() => setShowMatchKeypad(true)}
            className="flex h-12 items-center gap-2 rounded-md border border-active-border bg-active-surface px-4 text-base font-black text-active-text active:bg-surface-hover"
          >
            <span>Match: {status?.session.display_name ?? "READY"}</span>
            <Edit3 className="h-4 w-4" />
          </button>
        </div>

        <div className="flex items-center gap-2">
          <div
            className={`flex h-10 items-center gap-2 rounded-md border px-3 text-xs font-bold ${
              status?.pit_connected
                ? "border-ok-border bg-ok-surface text-ok-text"
                : "border-border-subtle bg-inset text-ink-muted"
            }`}
          >
            <span
              className={`h-2 w-2 rounded-sm ${
                status?.pit_connected ? "bg-ok" : "bg-border-strong"
              }`}
            />
            Pit: {status?.pit_connected ? "Online" : "Offline"}
          </div>

          <div
            className={`hidden h-10 items-center gap-2 rounded-md border px-3 text-xs font-bold md:flex ${
              status?.ds_connected
                ? "border-active-border bg-active-surface text-active-text"
                : "border-border-subtle bg-inset text-ink-muted"
            }`}
          >
            <span
              className={`h-2 w-2 rounded-sm ${
                status?.ds_connected ? "bg-active" : "bg-border-strong"
              }`}
            />
            DS: {status?.ds_connected ? "Connected" : "Idle"}
            {(status?.ds_logs_ingested ?? 0) > 0 && ` (${status?.ds_logs_ingested})`}
          </div>

          <button
            type="button"
            onClick={() => {
              if (config) handleToggleSetting("audio_chimes", !config.audio_chimes);
            }}
            aria-label="Toggle audio chimes"
            title="Toggle audio chimes"
            className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
          >
            {status?.audio_chimes ? (
              <Volume2 className="h-5 w-5 text-ok-text" />
            ) : (
              <VolumeX className="h-5 w-5 text-ink-muted" />
            )}
          </button>

          <button
            type="button"
            onClick={() => {
              setTab("network");
              refreshConfigAndDiag();
            }}
            aria-label="Open network and settings"
            title="Network and settings"
            className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
          >
            <Settings className="h-6 w-6" />
          </button>
        </div>
      </header>

      {/* Main Content */}
      <main className="min-h-0 flex-1 overflow-y-auto p-4">
        {tab === "live" && (
          <div className="grid h-full min-h-[420px] grid-cols-1 gap-4 md:grid-cols-12">
            {/* Primary Left Workspace: Robot & Limelights + Flight Crew Debrief Tablets */}
            <div className="flex flex-col gap-4 md:col-span-7">
              <section
                className={`flex flex-1 flex-col overflow-hidden rounded-lg border-2 bg-surface ${cardBorderColors(
                  status?.robot_card_status ?? "idle"
                )}`}
              >
                <div
                  className={`flex items-center justify-between gap-3 border-b px-4 py-3 ${cardHeaderColors(
                    status?.robot_card_status ?? "idle"
                  )}`}
                >
                  <h2 className="text-base font-black">Robot & Limelights</h2>
                  <span className="rounded-sm border border-current px-2 py-1 text-xs font-bold uppercase">
                    {formatCardStatus(status?.robot_card_status ?? "idle")}
                  </span>
                </div>

                <div className="flex flex-1 flex-col justify-between gap-4 p-4 text-left">
                  <div className="space-y-3 overflow-y-auto">
                    {status?.robot_safe_to_power_off && (
                      <div className="rounded-md border-2 border-ok-border bg-ok p-4 text-left text-ink-inverse">
                        <div className="flex items-center gap-2 text-lg font-black">
                          <CheckCircle2 className="h-6 w-6 shrink-0" />
                          <span>Safe to power off robot</span>
                        </div>
                        <p className="mt-1 text-xs font-bold">
                          Robot logs (.wpilog / .hoot) and Limelight clips verified on cart storage.
                        </p>
                      </div>
                    )}

                    {(status?.robot_devices ?? []).map((dev) => (
                      <DeviceRow key={dev.id} device={dev} />
                    ))}
                  </div>

                  <button
                    type="button"
                    onClick={() => setShowBrowseLogs(true)}
                    className="flex h-14 w-full items-center justify-between rounded-md border border-border-strong bg-surface-alt px-4 text-left text-base font-bold text-ink-primary active:bg-surface-hover"
                  >
                    <span>Browse roboRIO logs</span>
                    <span className="text-xs font-semibold text-ink-muted">Manual select</span>
                  </button>
                </div>
              </section>

              {/* Flight Crew Debrief Tablets */}
              <section
                className={`flex flex-col overflow-hidden rounded-lg border-2 bg-surface ${cardBorderColors(
                  debriefCardStatus
                )}`}
              >
                <div
                  className={`flex items-center justify-between gap-3 border-b px-4 py-3 ${cardHeaderColors(
                    debriefCardStatus
                  )}`}
                >
                  <h2 className="flex items-center gap-2 text-base font-black">
                    <Tablet className="h-4 w-4" />
                    Flight Crew Debrief Tablets
                  </h2>
                  <span className="rounded-sm border border-current px-2 py-1 text-xs font-bold uppercase">
                    {status?.debrief_any_ready
                      ? `${status.debrief_ready_labels.length} Ready`
                      : formatCardStatus(debriefCardStatus)}
                  </span>
                </div>

                <div className="space-y-3 p-4 text-left">
                  {status?.debrief_any_ready && (
                    <div className="rounded-md border-2 border-ok-border bg-ok p-3 text-left text-ink-inverse">
                      <div className="flex items-center gap-2 text-base font-black">
                        <CheckCircle2 className="h-6 w-6 shrink-0" />
                        <span>
                          Safe to unplug debrief tablet — Grab{" "}
                          {status.debrief_ready_labels.join(", ")}
                        </span>
                      </div>
                      <p className="mt-1 text-xs font-bold">
                        Latest match bundle synced to docked flight crew tablet(s).
                      </p>
                    </div>
                  )}

                  {debriefDevices.length > 0 ? (
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      {debriefDevices.map((dev) => (
                        <DebriefDeviceRow key={dev.device_id} device={dev} />
                      ))}
                    </div>
                  ) : (
                    <div className="rounded-md border border-dashed border-border-strong bg-inset p-3 text-left text-sm text-ink-secondary">
                      Dock Lenovo debrief tablets via single USB-C Ethernet + PD cable to auto-sync
                      match bundles for immediate drive-team review.
                    </div>
                  )}
                </div>
              </section>
            </div>

            {/* Right Stacked Rail */}
            <div className="flex flex-col gap-4 md:col-span-5">
              {/* Top Module: Field Video */}
              <section
                className={`flex flex-col overflow-hidden rounded-lg border-2 bg-surface ${cardBorderColors(
                  status?.media_card_status ?? "idle"
                )}`}
              >
                <div
                  className={`flex items-center justify-between gap-3 border-b px-4 py-3 ${cardHeaderColors(
                    status?.media_card_status ?? "idle"
                  )}`}
                >
                  <h2 className="text-base font-black">Field Video</h2>
                  <span className="rounded-sm border border-current px-2 py-1 text-xs font-bold uppercase">
                    {formatCardStatus(status?.media_card_status ?? "idle")}
                  </span>
                </div>

                <div className="flex flex-col gap-3 p-4 text-left">
                  {status?.media_safe_to_unplug && (
                    <div className="rounded-md border-2 border-ok-border bg-ok p-3 text-left text-ink-inverse">
                      <div className="flex items-center gap-2 text-base font-black">
                        <CheckCircle2 className="h-6 w-6 shrink-0" />
                        <span>Safe to unplug media</span>
                      </div>
                      <p className="mt-1 text-xs font-bold">
                        Media copied to cart storage. Ready for film review.
                      </p>
                    </div>
                  )}

                  {status?.media_device && <DeviceRow device={status.media_device} />}

                  {status?.media_card_status === "idle" && (
                    <div className="rounded-md border border-dashed border-border-strong bg-inset p-3 text-left text-sm text-ink-secondary">
                      Connect an Android tablet (ADB), SD card, or USB-C drive to copy match video
                      automatically.
                    </div>
                  )}

                  <button
                    type="button"
                    onClick={() => setShowPickMedia(true)}
                    className="flex h-14 w-full items-center justify-between rounded-md border border-border-strong bg-surface-alt px-4 text-left text-base font-bold text-ink-primary active:bg-surface-hover"
                  >
                    <span>Select or upload video</span>
                    <span className="text-xs font-semibold text-ink-muted">Manual</span>
                  </button>
                </div>
              </section>

              {/* Bottom Module: Pit & Shuttle Handoff */}
              <section
                className={`flex flex-1 flex-col overflow-hidden rounded-lg border-2 bg-surface ${cardBorderColors(
                  shuttleCardStatus
                )}`}
              >
                <div
                  className={`flex items-center justify-between gap-3 border-b px-4 py-3 ${cardHeaderColors(
                    shuttleCardStatus
                  )}`}
                >
                  <h2 className="text-base font-black">Pit & Shuttle Handoff</h2>
                  <span className="rounded-sm border border-current px-2 py-1 text-xs font-bold uppercase">
                    {formatShuttleState(status?.shuttle_state)}
                  </span>
                </div>

                <div className="flex flex-1 flex-col justify-between gap-3 p-4 text-left">
                  <div className="space-y-3">
                    {status?.shuttle_state === "safe_to_pull" ? (
                      <div className="rounded-md border-2 border-pull-border bg-pull p-4 text-left text-ink-inverse">
                        <div className="flex items-center gap-2 text-lg font-black">
                          <CheckCircle2 className="h-6 w-6 shrink-0" />
                          <span>Safe to unplug Shuttle SSD</span>
                        </div>
                        <p className="mt-1 text-sm font-bold">
                          Unplug drive and connect it to the Pit PC.
                        </p>
                      </div>
                    ) : status?.shuttle_state === "ejecting" ? (
                      <div className="rounded-md border-2 border-warn-border bg-warn p-4 text-left text-ink-inverse">
                        <div className="text-lg font-black">Flushing Shuttle SSD</div>
                        <p className="mt-1 text-xs font-bold">
                          Do not unplug the drive until writing finishes.
                        </p>
                      </div>
                    ) : (
                      <>
                        {status?.shuttle_device && <DeviceRow device={status.shuttle_device} />}
                        <div className="grid grid-cols-2 divide-x divide-border-subtle rounded-md border border-border-subtle bg-inset text-left">
                          <div className="p-3">
                            <div className="text-xs font-bold uppercase text-ink-muted">
                              Mirrored matches
                            </div>
                            <div className="mt-1 text-xl font-black text-ink-primary">
                              {status?.shuttle_mirrored_matches ?? 0} / {status?.match_count ?? 0}
                            </div>
                          </div>
                          <div className="p-3">
                            <div className="text-xs font-bold uppercase text-ink-muted">
                              Shuttle free
                            </div>
                            <div className="mt-1 text-xl font-black text-ink-primary">
                              {status?.disk_shuttle_free_gb !== null &&
                              status?.disk_shuttle_free_gb !== undefined
                                ? `${status.disk_shuttle_free_gb} GB`
                                : "N/A"}
                            </div>
                          </div>
                        </div>
                      </>
                    )}

                    <div className="space-y-1 border-t border-border-subtle pt-3 text-left">
                      <div className="flex items-center justify-between text-xs font-bold uppercase text-ink-muted">
                        <span>Pit Ethernet</span>
                        <span>{status?.unsynced_pit_bundles ?? 0} unsynced</span>
                      </div>
                      <div className="text-sm font-semibold text-ink-primary">
                        {status?.pit_status_text ?? "Connect Pit Ethernet cable"}
                      </div>
                      <div className="text-xs text-ink-muted">
                        Driver Station URL:{" "}
                        <span className="font-mono text-active-text">
                          http://{config?.cart_robot_ip ?? "10.1.18.250"}:8080/ds
                        </span>
                      </div>
                    </div>
                  </div>

                  <button
                    type="button"
                    disabled={
                      status?.shuttle_state === "disconnected" ||
                      status?.shuttle_state === "safe_to_pull"
                    }
                    onClick={handleEjectShuttle}
                    className="flex h-14 w-full items-center justify-center gap-2 rounded-md bg-warn px-4 text-base font-black text-ink-inverse disabled:bg-surface-alt disabled:text-ink-muted active:bg-warn-hover"
                  >
                    <Usb className="h-5 w-5" />
                    Eject Shuttle SSD
                  </button>
                </div>
              </section>
            </div>
          </div>
        )}

        {tab === "archive" && (
          <div className="space-y-4 text-left">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-xl font-black text-ink-primary">
                Match Archive ({bundles.length})
              </h2>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={async () => {
                    await fetch("/api/session/new", { method: "POST" });
                  }}
                  className="flex h-12 items-center gap-2 rounded-md border border-border-strong bg-surface-alt px-4 text-sm font-bold text-ink-primary active:bg-surface-hover"
                >
                  <PlusCircle className="h-4 w-4" />
                  Start new session
                </button>
                <button
                  type="button"
                  onClick={refreshBundles}
                  className="flex h-12 items-center gap-2 rounded-md border border-border-strong bg-surface-alt px-4 text-sm font-bold text-ink-primary active:bg-surface-hover"
                >
                  <RefreshCw className="h-4 w-4" />
                  Refresh list
                </button>
              </div>
            </div>

            <div className="overflow-x-auto rounded-lg border border-border-subtle bg-surface">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-border-subtle bg-inset text-xs font-bold uppercase text-ink-muted">
                  <tr>
                    <th className="px-4 py-3">Match</th>
                    <th className="px-4 py-3">Event</th>
                    <th className="px-4 py-3">Updated</th>
                    <th className="px-4 py-3">Robot Logs</th>
                    <th className="px-4 py-3">Limelight</th>
                    <th className="px-4 py-3">Field Video</th>
                    <th className="px-4 py-3">Shuttle</th>
                    <th className="px-4 py-3">Pit</th>
                    <th className="px-4 py-3 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {bundles.map((b) => {
                    const logs = b.files.filter((f) => f.category === "robot_log");
                    const hoots = b.files.filter((f) => f.category === "hoot_log");
                    const dsLogs = b.files.filter((f) => f.category === "ds_log");
                    const ll = b.files.filter((f) => f.category === "limelight_video");
                    const fv = b.files.filter((f) => f.category === "field_video");
                    return (
                      <tr key={b.bundle_id} className="hover:bg-surface-alt">
                        <td className="px-4 py-3 font-black text-active-text">{b.display_name}</td>
                        <td className="px-4 py-3 text-ink-secondary">{b.event_code}</td>
                        <td className="px-4 py-3 text-ink-muted">{formatTime(b.updated_at)}</td>
                        <td className="px-4 py-3">
                          {logs.length > 0 || hoots.length > 0 || dsLogs.length > 0 ? (
                            <div className="flex flex-wrap gap-1">
                              {logs.length > 0 && (
                                <span className="rounded-sm border border-ok-border bg-ok-surface px-2 py-1 text-xs font-bold text-ok-text">
                                  {logs.length} wpilog
                                </span>
                              )}
                              {hoots.length > 0 && (
                                <span className="rounded-sm border border-active-border bg-active-surface px-2 py-1 text-xs font-bold text-active-text">
                                  {hoots.length} hoot
                                </span>
                              )}
                              {dsLogs.length > 0 && (
                                <span className="rounded-sm border border-border-strong bg-surface-alt px-2 py-1 text-xs font-bold text-ink-secondary">
                                  {dsLogs.length} DS
                                </span>
                              )}
                            </div>
                          ) : (
                            <span className="text-xs text-ink-muted">None</span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          {ll.length > 0 ? (
                            <span className="rounded-sm border border-ok-border bg-ok-surface px-2 py-1 text-xs font-bold text-ok-text">
                              {ll.length} clip{ll.length > 1 ? "s" : ""}
                            </span>
                          ) : (
                            <span className="text-xs text-ink-muted">None</span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          {fv.length > 0 ? (
                            <span className="rounded-sm border border-ok-border bg-ok-surface px-2 py-1 text-xs font-bold text-ok-text">
                              {formatBytes(fv.reduce((s, f) => s + f.size_bytes, 0))}
                            </span>
                          ) : (
                            <span className="text-xs text-ink-muted">None</span>
                          )}
                        </td>
                        <td className="px-4 py-3 text-xs font-bold">
                          {b.sync_state.shuttle_ssd === "complete" ? (
                            <span className="text-ok-text">Synced</span>
                          ) : (
                            <span className="text-warn-text">Pending</span>
                          )}
                        </td>
                        <td className="px-4 py-3 text-xs font-bold">
                          {b.sync_state.pit_pc === "complete" ? (
                            <span className="text-ok-text">Synced</span>
                          ) : (
                            <span className="text-warn-text">Pending</span>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <button
                            type="button"
                            onClick={() => setSelectedBundleDetail(b)}
                            className="h-10 rounded-md border border-border-strong bg-surface-alt px-3 text-xs font-bold text-ink-primary active:bg-surface-hover"
                          >
                            View files
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                  {bundles.length === 0 && (
                    <tr>
                      <td colSpan={9} className="px-4 py-6 text-left text-sm text-ink-muted">
                        No match bundles recorded yet.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === "network" && (
          <div className="grid grid-cols-1 gap-4 text-left md:grid-cols-12">
            {/* Hardware & Network Diagnostics */}
            <div className="overflow-hidden rounded-lg border border-border-subtle bg-surface md:col-span-5">
              <div className="flex items-center justify-between border-b border-border-subtle bg-inset px-4 py-3">
                <h2 className="text-lg font-black text-ink-primary">Hardware & Network</h2>
                <button
                  type="button"
                  onClick={refreshConfigAndDiag}
                  className="flex h-10 items-center gap-2 rounded-md border border-border-strong bg-surface-alt px-3 text-sm font-bold text-ink-primary active:bg-surface-hover"
                >
                  <RefreshCw className="h-4 w-4" />
                  Run check
                </button>
              </div>

              <dl className="divide-y divide-border-subtle px-4 text-sm">
                <div className="flex items-center justify-between gap-3 py-3">
                  <dt className="text-ink-muted">roboRIO ({config?.roborio_host})</dt>
                  <dd className="flex items-center gap-2 font-bold">
                    <span
                      className={`h-2 w-2 rounded-sm ${
                        diag?.roborio_reachable ? "bg-ok" : "bg-border-strong"
                      }`}
                    />
                    <span className={diag?.roborio_reachable ? "text-ok-text" : "text-ink-muted"}>
                      {diag?.roborio_reachable ? "Reachable" : "Unreachable"}
                    </span>
                  </dd>
                </div>

                <div className="flex items-center justify-between gap-3 py-3">
                  <dt className="text-ink-muted">Cart NVMe storage</dt>
                  <dd className="font-bold text-ink-primary">
                    {status?.disk_cart_free_gb} GB free / {status?.disk_cart_total_gb} GB
                  </dd>
                </div>

                <div className="flex items-center justify-between gap-3 py-3">
                  <dt className="text-ink-muted">ADB media devices</dt>
                  <dd className="font-bold text-ink-primary">
                    {diag?.adb_installed
                      ? diag.adb_devices.length > 0
                        ? diag.adb_devices.join(", ")
                        : "None connected"
                      : "adb not installed"}
                  </dd>
                </div>

                <div className="flex items-center justify-between gap-3 py-3">
                  <dt className="text-ink-muted">Shuttle mount</dt>
                  <dd className="truncate font-mono text-xs text-ink-secondary">
                    {diag?.shuttle_mount ?? "Not mounted"}
                  </dd>
                </div>
              </dl>

              <div className="border-t border-border-subtle bg-inset p-4">
                <div className="text-sm font-bold text-ink-primary">Driver Station Access</div>
                <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-sm text-active-text">
                    http://{config?.cart_robot_ip ?? "10.1.18.250"}:8080/ds
                  </span>
                  <a
                    href="/ds"
                    className="flex h-10 items-center rounded-md bg-active px-3 text-xs font-black text-ink-inverse active:bg-active-hover"
                  >
                    Open DS downloads
                  </a>
                </div>
              </div>
            </div>

            {/* Automation & Config */}
            {config && (
              <div className="overflow-hidden rounded-lg border border-border-subtle bg-surface md:col-span-7">
                <div className="border-b border-border-subtle bg-inset px-4 py-3">
                  <h2 className="text-lg font-black text-ink-primary">Automation & Config</h2>
                </div>

                <div className="space-y-4 p-4">
                  <div className="space-y-2">
                    {(
                      [
                        ["auto_pull_fms_logs", "Auto-copy FMS match logs"],
                        ["auto_pull_non_fms_logs", "Auto-copy non-FMS logs"],
                        ["auto_pull_hoot_logs", "Auto-copy CTRE .hoot logs"],
                        ["auto_pull_limelights", "Auto-copy Limelight clips"],
                        ["auto_pull_media", "Auto-copy field video"],
                        ["audio_chimes", "Completion audio chimes"],
                      ] as const
                    ).map(([field, label]) => {
                      const enabled = Boolean(config[field]);
                      return (
                        <button
                          key={field}
                          type="button"
                          onClick={() => handleToggleSetting(field, !enabled)}
                          className={`flex h-14 w-full items-center justify-between rounded-md border px-4 text-left text-sm font-bold ${
                            enabled
                              ? "border-ok-border bg-ok-surface text-ok-text"
                              : "border-border-subtle bg-inset text-ink-secondary"
                          }`}
                        >
                          <span>{label}</span>
                          <span className="rounded-sm border border-current px-2 py-1 text-xs font-black">
                            {enabled ? "ON" : "OFF"}
                          </span>
                        </button>
                      );
                    })}
                  </div>

                  <div className="grid grid-cols-1 gap-3 border-t border-border-subtle pt-4 sm:grid-cols-3">
                    <label className="rounded-md border border-border-subtle bg-inset p-3 text-xs">
                      <span className="block text-ink-muted">Team number</span>
                      <input
                        type="number"
                        defaultValue={config.team_number}
                        onBlur={(e) =>
                          saveTeamEventConfig(
                            Number(e.target.value) || 118,
                            config.default_event_code,
                            config.roborio_host
                          )
                        }
                        className="mt-1 w-full bg-transparent text-base font-bold text-ink-primary outline-none"
                      />
                    </label>
                    <label className="rounded-md border border-border-subtle bg-inset p-3 text-xs">
                      <span className="block text-ink-muted">Default event code</span>
                      <input
                        defaultValue={config.default_event_code}
                        onBlur={(e) =>
                          saveTeamEventConfig(
                            config.team_number,
                            e.target.value || "TXHOU",
                            config.roborio_host
                          )
                        }
                        className="mt-1 w-full bg-transparent text-base font-bold uppercase text-ink-primary outline-none"
                      />
                    </label>
                    <label className="rounded-md border border-border-subtle bg-inset p-3 text-xs">
                      <span className="block text-ink-muted">roboRIO host</span>
                      <input
                        defaultValue={config.roborio_host}
                        onBlur={(e) =>
                          saveTeamEventConfig(
                            config.team_number,
                            config.default_event_code,
                            e.target.value || "10.1.18.2"
                          )
                        }
                        className="mt-1 w-full bg-transparent font-mono text-sm font-bold text-ink-primary outline-none"
                      />
                    </label>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </main>

      {/* Bottom Navigation */}
      <footer className="grid h-16 shrink-0 grid-cols-3 gap-2 border-t border-border-subtle bg-surface px-4 py-2">
        <button
          type="button"
          onClick={() => setTab("live")}
          className={`flex items-center justify-center gap-2 rounded-md text-base font-black ${
            tab === "live"
              ? "bg-active text-ink-inverse"
              : "border border-border-subtle bg-surface-alt text-ink-secondary active:bg-surface-hover"
          }`}
        >
          <Activity className="h-5 w-5" />
          Live Hub
        </button>
        <button
          type="button"
          onClick={() => {
            setTab("archive");
            refreshBundles();
          }}
          className={`flex items-center justify-center gap-2 rounded-md text-base font-black ${
            tab === "archive"
              ? "bg-active text-ink-inverse"
              : "border border-border-subtle bg-surface-alt text-ink-secondary active:bg-surface-hover"
          }`}
        >
          <FolderArchive className="h-5 w-5" />
          Match Archive ({bundles.length})
        </button>
        <button
          type="button"
          onClick={() => {
            setTab("network");
            refreshConfigAndDiag();
          }}
          className={`flex items-center justify-center gap-2 rounded-md text-base font-black ${
            tab === "network"
              ? "bg-active text-ink-inverse"
              : "border border-border-subtle bg-surface-alt text-ink-secondary active:bg-surface-hover"
          }`}
        >
          <Network className="h-5 w-5" />
          Network & Settings {!wsConnected && "(Offline)"}
        </button>
      </footer>

      {/* Modals */}
      {showMatchKeypad && (
        <MatchKeypadModal
          title="Set Active Match"
          initialEventCode={status?.event_code ?? "TXHOU"}
          initialMatchLabel={status?.session.display_name ?? "Q1"}
          onClose={() => setShowMatchKeypad(false)}
          onSubmit={handleSetMatch}
        />
      )}

      {reassignBundle && (
        <MatchKeypadModal
          title={`Reassign Bundle (${reassignBundle.display_name})`}
          initialEventCode={
            reassignBundle.event_code === "UNMATCHED"
              ? status?.event_code ?? "TXHOU"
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
        <div className="fixed inset-0 z-40 flex items-center justify-center bg-scrim p-4">
          <div className="flex max-h-[88vh] w-full max-w-2xl flex-col rounded-lg border border-border-strong bg-surface p-4 text-left">
            <div className="mb-3 flex items-center justify-between gap-3">
              <div>
                <h3 className="text-xl font-black text-ink-primary">
                  {selectedBundleDetail.event_code} / {selectedBundleDetail.display_name}
                </h3>
                <div className="font-mono text-xs text-ink-muted">
                  {selectedBundleDetail.bundle_id}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedBundleDetail(null)}
                aria-label="Close bundle details"
                className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
              >
                <X className="h-6 w-6" />
              </button>
            </div>
            <div className="flex-1 space-y-2 overflow-y-auto rounded-md border border-border-subtle bg-inset p-3">
              {selectedBundleDetail.files.map((f) => (
                <div
                  key={f.relative_path}
                  className="flex items-center justify-between gap-2 rounded-md border border-border-subtle bg-surface px-3 py-2"
                >
                  <div className="min-w-0">
                    <div className="truncate font-mono text-xs text-ink-primary">
                      {f.relative_path}
                    </div>
                    <div className="text-xs text-ink-muted">
                      {f.category} / {f.source_device}
                    </div>
                  </div>
                  <div className="shrink-0 text-xs font-bold text-ink-secondary">
                    {formatBytes(f.size_bytes)}
                  </div>
                </div>
              ))}
            </div>
            <div className="mt-4 flex justify-end gap-3">
              <button
                type="button"
                onClick={() => setReassignBundle(selectedBundleDetail)}
                className="h-12 rounded-md bg-warn px-4 text-sm font-black text-ink-inverse active:bg-warn-hover"
              >
                Change match label
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
export default App;
