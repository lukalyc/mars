import { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowUpCircle,
  Check,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  Cpu,
  Download,
  Film,
  HardDrive,
  Lock,
  Pencil,
  Power,
  RefreshCw,
  Server,
  Tablet,
} from "lucide-react";
import { SPRING_PRESETS, useSpringValue } from "../motion/spring";
import type { CartConfig, CartLiveStatus, DiagnosticsSnapshot } from "../types";
import { PressableButton } from "./PressableButton";

interface SystemViewProps {
  isDemo?: boolean;
  status: CartLiveStatus | null;
  config: CartConfig | null;
  diag: DiagnosticsSnapshot | null;
  onRunDiagnostics: () => void;
  onRecheckPit?: () => void;
  recheckingPit?: boolean;
  onBackToLive: () => void;
  onToggleSetting: (field: keyof CartConfig, val: boolean) => void;
  onSaveIdentity: (teamNumber: number, defaultEventCode: string, roborioHost: string) => void;
  onRequestUpdate?: () => void;
  onDismissUpdate?: () => void;
  onOpenEventPicker?: () => void;
  onOpenUnsortedVault?: () => void;
  onRestartCartHub?: () => Promise<void> | void;
  checking?: boolean;
}

function AccessibleSwitch({
  checked,
  label,
  description,
  testId,
  showDivider,
  onToggle,
}: {
  checked: boolean;
  label: string;
  description: string;
  testId: string;
  showDivider: boolean;
  onToggle: () => void;
}) {
  const thumbX = useSpringValue(checked ? 28 : 0, SPRING_PRESETS.toggle);

  return (
    <PressableButton
      role="switch"
      aria-checked={checked}
      aria-label={`${label}, ${checked ? "on" : "off"}`}
      data-testid={testId}
      pressedScale={0.99}
      onClick={onToggle}
      className={`flex min-h-[56px] w-full flex-1 items-center justify-between gap-4 py-2 text-left ${
        showDivider ? "border-b border-hig-sep-hairline" : ""
      }`}
    >
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="text-[17px] font-semibold leading-snug text-hig-ink-primary">
          {label}
        </span>
        <span className="truncate text-[14px] text-hig-ink-tertiary">{description}</span>
      </div>

      <div className="flex h-12 shrink-0 items-center gap-3">
        <span
          className={`min-w-[26px] text-right text-[14px] font-semibold ${
            checked ? "text-hig-ok-text" : "text-hig-ink-tertiary"
          }`}
        >
          {checked ? "On" : "Off"}
        </span>

        {/* 64x36 tactile switch track with color-blind-safe | (On) and ○ (Off) glyphs */}
        <span
          aria-hidden="true"
          className={`relative inline-flex h-9 w-16 items-center rounded-full border transition-colors duration-150 ${
            checked
              ? "border-hig-ok bg-hig-ok"
              : "border-hig-sep-strong bg-hig-control"
          }`}
        >
          {/* On vertical bar cue */}
          <span
            className="pointer-events-none absolute left-[14px] h-3 w-[2.5px] rounded-full bg-hig-ok-ink transition-opacity duration-150"
            style={{ opacity: checked ? 1 : 0 }}
          />
          {/* Off hollow circle cue */}
          <span
            className="pointer-events-none absolute right-[10px] h-3 w-3 rounded-full border-2 border-hig-ink-tertiary transition-opacity duration-150"
            style={{ opacity: checked ? 0 : 1 }}
          />
          {/* Spring-gliding 28px thumb */}
          <span
            className={`pointer-events-none absolute left-[3px] h-7 w-7 rounded-full ${
              checked ? "bg-ink" : "bg-hig-ink-secondary"
            }`}
            style={{ transform: `translate3d(${thumbX.toFixed(1)}px, 0, 0)` }}
          />
        </span>
      </div>
    </PressableButton>
  );
}

function IdentityConfigTile({
  label,
  value,
  testId,
  readOnly = false,
  uppercase = false,
  onCommit,
}: {
  label: string;
  value: string;
  testId: string;
  readOnly?: boolean;
  uppercase?: boolean;
  onCommit?: (next: string) => void;
}) {
  const [draft, setDraft] = useState(value);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setDraft(value);
  }, [value]);

  if (readOnly) {
    return (
      <div
        data-testid={testId}
        aria-label={`${label}: ${value} (locked)`}
        className="flex h-16 items-center justify-between gap-2 rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-4"
      >
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="text-[12px] font-medium text-hig-ink-tertiary">{label}</span>
          <span className="truncate font-mono text-[16px] font-bold text-hig-ink-secondary hig-tabular">
            {value}
          </span>
        </div>
        <Lock className="h-4 w-4 shrink-0 text-hig-ink-tertiary" aria-hidden="true" />
      </div>
    );
  }

  return (
    <label
      data-testid={testId}
      onClick={() => inputRef.current?.focus()}
      className="flex h-16 cursor-text items-center justify-between gap-2 rounded-hig-control bg-hig-surface-raised px-4 transition-colors focus-within:border-hig-active"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="text-[12px] font-medium text-hig-ink-tertiary">{label}</span>
        <input
          ref={inputRef}
          type="text"
          value={draft}
          onChange={(e) => setDraft(uppercase ? e.target.value.toUpperCase() : e.target.value)}
          onBlur={() => {
            const trimmed = draft.trim();
            if (trimmed && trimmed !== value) onCommit?.(trimmed);
            else setDraft(value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.currentTarget.blur();
            }
          }}
          className="w-full bg-transparent font-mono text-[16px] font-bold text-hig-ink-primary outline-none hig-tabular"
        />
      </div>
      <Pencil className="h-4 w-4 shrink-0 text-hig-ink-secondary" />
    </label>
  );
}

export function SystemView({
  isDemo = false,
  status,
  config,
  diag,
  onRunDiagnostics,
  onRecheckPit,
  recheckingPit = false,
  onBackToLive,
  onToggleSetting,
  onSaveIdentity,
  onRequestUpdate,
  onDismissUpdate,
  onOpenEventPicker,
  onOpenUnsortedVault,
  onRestartCartHub,
  checking = false,
}: SystemViewProps) {
  const [confirmRestart, setConfirmRestart] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [updateLogLines, setUpdateLogLines] = useState<string[]>([]);

  const cartUpdateState = status?.update_state ?? "idle";
  const cartUpdatePolling =
    cartUpdateState === "requested" ||
    cartUpdateState === "transferring" ||
    cartUpdateState === "installing" ||
    cartUpdateState === "restarting";
  const cartUpdateShowLog = cartUpdatePolling || cartUpdateState === "error";

  useEffect(() => {
    if (!cartUpdateShowLog || isDemo) {
      setUpdateLogLines([]);
      return;
    }
    let alive = true;
    const fetchLog = async () => {
      try {
        const resp = await fetch("/api/update/log");
        if (resp.ok && alive) {
          const data = await resp.json();
          if (Array.isArray(data.lines)) setUpdateLogLines(data.lines);
        }
      } catch {
        // Ignore transient disconnect while Cart Hub restarts
      }
    };
    void fetchLog();
    if (!cartUpdatePolling) {
      return () => {
        alive = false;
      };
    }
    const timer = window.setInterval(() => void fetchLog(), 1500);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [cartUpdatePolling, cartUpdateShowLog, isDemo]);

  const cartIp = config?.cart_robot_ip ?? "";
  const roborioHost = config?.roborio_host ?? "";
  const roborioOk = Boolean(diag?.roborio_reachable);
  const pitOk = Boolean(status?.pit_connected);
  const mediaConnected =
    Boolean(diag?.adb_devices && diag.adb_devices.length > 0) ||
    Boolean(status?.media_device?.connected);
  const shuttleErrored = status?.shuttle_state === "error";
  const shuttleSyncing = status?.shuttle_state === "syncing";
  const shuttleLow = Boolean(status?.disk_shuttle_low);
  const shuttleMounted =
    status?.shuttle_state === "synced" ||
    status?.shuttle_state === "safe_to_pull" ||
    Boolean(diag?.shuttle_mount);
  const shuttleOk =
    !shuttleErrored && !shuttleSyncing && !shuttleLow && shuttleMounted;
  const ffmpegOk = Boolean(diag?.ffmpeg_installed ?? status?.ffmpeg_available);

  const hardwareRows = [
    {
      name: "roboRIO",
      sub: roborioHost || "Not configured",
      icon: Cpu,
      ok: roborioOk,
      status: roborioOk ? "Reachable" : "Unreachable",
    },
    {
      name: "Pit PC",
      sub:
        status?.pit_status_text ||
        (pitOk ? "Connected to Pit Station" : "Waiting for Pit Station"),
      icon: Server,
      ok: pitOk,
      status: pitOk ? "Online" : "Offline",
    },
    {
      name: "Media tablet",
      sub:
        diag?.adb_devices && diag.adb_devices.length > 0
          ? `${diag.adb_devices[0]} (ADB)`
          : "No ADB device attached",
      icon: Tablet,
      ok: mediaConnected,
      status: mediaConnected ? "Connected" : "Idle",
    },
    {
      name: "USB shuttle",
      sub:
        shuttleErrored && status?.shuttle_device?.detail
          ? `${status.shuttle_device.detail}${
              status?.disk_shuttle_free_gb != null
                ? ` · ${status.disk_shuttle_free_gb} GB free`
                : ""
            }`
          : diag?.shuttle_mount
            ? `${diag.shuttle_mount}${
                status?.disk_shuttle_free_gb != null
                  ? ` · ${status.disk_shuttle_free_gb} GB free`
                  : ""
              }`
            : "Not mounted",
      icon: HardDrive,
      ok: shuttleOk,
      status: shuttleErrored
        ? status?.shuttle_device?.detail?.toLowerCase().includes("full")
          ? "Full"
          : "Error"
        : shuttleSyncing
          ? "Syncing"
          : shuttleLow && shuttleMounted
            ? "Low space"
            : status?.shuttle_state === "synced"
              ? "Synced"
              : shuttleOk
                ? "Mounted"
                : "Missing",
    },
    {
      name: "FFmpeg transcoder",
      sub: status?.ffmpeg_active_file
        ? `Converting ${status.ffmpeg_active_file} → .mp4`
        : status?.ffmpeg_last_error
          ? status.ffmpeg_last_error
          : diag?.ffmpeg_path
            ? diag.ffmpeg_path
            : ffmpegOk
              ? "Limelight & field video → .mp4 ready"
              : "Install FFmpeg for debrief tablet .mp4",
      icon: Film,
      ok: ffmpegOk && !status?.ffmpeg_last_error,
      status: status?.ffmpeg_active_file
        ? "Converting"
        : status?.ffmpeg_last_error
          ? "Warning"
          : ffmpegOk
            ? "Ready"
            : "Missing",
    },
  ];

  const healthyCount = hardwareRows.filter((r) => r.ok).length;
  const freeGb = status?.disk_cart_free_gb ?? null;
  const totalGb = status?.disk_cart_total_gb ?? null;
  const usedPct =
    freeGb != null && totalGb != null && totalGb > 0
      ? Math.min(100, Math.max(0, Math.round(((totalGb - freeGb) / totalGb) * 100)))
      : 0;

  const rules: { field: keyof CartConfig; name: string; desc: string }[] = [
    {
      field: "auto_pull_fms_logs",
      name: "FMS match logs",
      desc: "Pull verified .wpilog files automatically",
    },
    {
      field: "auto_pull_non_fms_logs",
      name: "Non-FMS logs",
      desc: "Include pit tests and practice runs",
    },
    {
      field: "auto_pull_hoot_logs",
      name: "CTRE .hoot logs",
      desc: "Pull Phoenix 6 CANivore telemetry",
    },
    {
      field: "auto_pull_limelights",
      name: "Limelight clips",
      desc: "Pull front and back camera footage",
    },
    {
      field: "ffmpeg_enabled",
      name: "Convert videos to MP4",
      desc: "Transcode Limelight .avi & HDR/HEVC field clips for debrief tablets",
    },
    {
      field: "auto_pull_media",
      name: "Field video",
      desc: "Pull video clips from connected tablet",
    },
    {
      field: "audio_chimes",
      name: "Completion chimes",
      desc: "Play chime when safe to unplug",
    },
  ];

  const activeRulesCount = config
    ? rules.filter((r) => Boolean(config[r.field])).length
    : 0;

  return (
    <div className="flex min-h-full w-full flex-col gap-5 p-6">
      {/* Header Row */}
      <div className="flex shrink-0 items-center justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
            System &amp; settings
          </h1>
          <p className="text-[15px] text-hig-ink-secondary hig-tabular">
            Opened from the top-right settings cog · Cart Hub {cartIp || "—"}
          </p>
        </div>

        <div className="flex items-center gap-3">
          <PressableButton
            onClick={onRunDiagnostics}
            data-testid="system-run-check"
            className="flex h-[52px] items-center gap-2.5 rounded-hig-control bg-hig-surface-raised pl-[18px] pr-5 text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            <RefreshCw
              className={`h-[18px] w-[18px] text-hig-ink-secondary ${
                checking ? "animate-spin" : ""
              }`}
            />
            <span>Run check</span>
          </PressableButton>

          <PressableButton
            onClick={onBackToLive}
            data-testid="system-back-live"
            className="flex h-[52px] items-center gap-2.5 rounded-hig-control hig-btn-secondary pl-[18px] pr-[22px] text-[15px]"
          >
            <ArrowLeft className="h-[18px] w-[18px]" />
            <span>Back to Live</span>
          </PressableButton>
        </div>
      </div>

      {/* Two-Column Split (520px Hardware / flex-1 Automation) */}
      <div className="flex min-h-0 flex-1 items-stretch gap-6">
        {/* Left Column: Hardware & Connections + Driver Station Portal */}
        <div className="flex w-[42.2%] min-w-[380px] flex-col gap-5 xl:min-w-[440px]">
          <section
            aria-label="Hardware and connections"
            className="flex min-h-0 flex-1 flex-col justify-between gap-4 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
          >
            <div className="flex min-h-0 flex-1 flex-col gap-3">
              <div className="flex shrink-0 items-center justify-between gap-2">
                <h2 className="text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
                  Hardware &amp; connections
                </h2>
                <span
                  className={`inline-flex items-center rounded-full border px-3 py-[5px] font-mono text-[12px] font-bold hig-tabular ${
                    healthyCount === hardwareRows.length
                      ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                      : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                  }`}
                >
                  {healthyCount} of {hardwareRows.length} healthy
                </span>
              </div>

              <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
                {hardwareRows.map((row, idx) => {
                  const Icon = row.icon;
                  const isFault =
                    !row.ok &&
                    (row.status === "Missing" ||
                      row.status === "Offline" ||
                      row.status === "Unreachable" ||
                      row.status === "Full" ||
                      row.status === "Error");
                  const isWarn =
                    !row.ok &&
                    !isFault &&
                    (row.status === "Warning" || row.status === "Low space");
                  return (
                    <div
                      key={row.name}
                      className={`flex min-h-[58px] flex-1 items-center justify-between gap-3 py-2 ${
                        idx < hardwareRows.length - 1
                          ? "border-b border-hig-sep-hairline"
                          : ""
                      }`}
                    >
                      <div className="flex min-w-0 items-center gap-3.5">
                        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-hig-badge bg-hig-surface-raised">
                          <Icon className="h-5 w-5 text-hig-ink-secondary" />
                        </div>
                        <div className="flex min-w-0 flex-col gap-0.5">
                          <span className="text-[16px] font-semibold text-hig-ink-primary">
                            {row.name}
                          </span>
                          <span className="truncate font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                            {row.sub}
                          </span>
                        </div>
                      </div>

                      <div className="flex shrink-0 items-center gap-2">
                        {row.name === "Pit PC" && onRecheckPit && (
                          <PressableButton
                            onClick={onRecheckPit}
                            disabled={recheckingPit}
                            data-testid="system-recheck-pit"
                            className="flex h-11 min-h-[44px] items-center gap-1.5 rounded-hig-control border border-hig-sep-strong bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface disabled:opacity-60"
                          >
                            <RefreshCw
                              className={`h-3.5 w-3.5 text-hig-ink-secondary ${
                                recheckingPit ? "animate-spin" : ""
                              }`}
                            />
                            <span>Recheck</span>
                          </PressableButton>
                        )}
                        <span
                          className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-[5px] text-[13px] font-semibold ${
                            row.ok
                              ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                              : isFault
                                ? "border-hig-err-border bg-hig-err-surface text-hig-err-text"
                                : isWarn
                                  ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                                  : "border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary"
                          }`}
                        >
                          {row.ok ? (
                            <CircleCheck className="h-3.5 w-3.5 text-hig-ok" />
                          ) : row.status === "Syncing" ? (
                            <RefreshCw className="h-3.5 w-3.5 animate-spin text-hig-ink-secondary" />
                          ) : (
                            <CircleAlert
                              className={`h-3.5 w-3.5 ${
                                isFault
                                  ? "text-hig-err"
                                  : isWarn
                                    ? "text-hig-warn"
                                    : "text-hig-ink-tertiary"
                              }`}
                            />
                          )}
                          <span>{row.status}</span>
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* NVMe Storage Bar */}
            <div className="flex shrink-0 flex-col gap-2.5 border-t border-hig-sep-hairline pt-4">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[15px] font-semibold text-hig-ink-primary">
                  Cart NVMe storage
                </span>
                <span
                  className={`font-mono text-[14px] font-semibold hig-tabular ${
                    status?.disk_cart_low || (freeGb != null && freeGb < 15)
                      ? "text-hig-err"
                      : "text-hig-ink-secondary"
                  }`}
                >
                  {freeGb != null && totalGb != null
                    ? `${freeGb} / ${totalGb} GB free`
                    : "—"}
                </span>
              </div>
              <div className="h-2.5 w-full overflow-hidden rounded-full bg-hig-inset">
                <div
                  className={`h-full rounded-full ${
                    status?.disk_cart_low || (freeGb != null && freeGb < 15)
                      ? "bg-hig-alert"
                      : "bg-hig-brand"
                  }`}
                  style={{ width: `${usedPct}%` }}
                />
              </div>
              {onOpenEventPicker && (
                <PressableButton
                  onClick={onOpenEventPicker}
                  className="mt-1 flex h-12 min-h-[48px] items-center justify-center rounded-hig-control border border-hig-sep-hairline bg-hig-surface-raised text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
                >
                  Switch Active Event ({status?.event_code || "No active event"})
                </PressableButton>
              )}
              {onOpenUnsortedVault && (
                <PressableButton
                  onClick={onOpenUnsortedVault}
                  data-testid="system-open-unsorted"
                  className="flex h-12 min-h-[48px] items-center justify-center rounded-hig-control border border-hig-sep-hairline bg-hig-inset text-[13px] font-medium text-hig-ink-secondary hig-hover-surface"
                >
                  Unsorted vault ({status?.unsorted_file_count ?? 0} file
                  {(status?.unsorted_file_count ?? 0) === 1 ? "" : "s"})
                </PressableButton>
              )}
            </div>
          </section>

          {/* Driver Station Portal Card (concentric 24px / 12px) */}
          <section
            aria-label="Driver Station portal"
            className="flex shrink-0 flex-col gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
          >
            <div className="flex items-center justify-between gap-2 px-3 pt-2 pb-1">
              <h2 className="text-[17px] font-semibold text-hig-ink-primary">
                Driver Station portal
              </h2>
              <span className="font-mono text-[13px] font-semibold text-hig-active-text hig-tabular">
                {cartIp ? `${cartIp}:8080/ds` : "/ds"}
              </span>
            </div>

            <a
              href="/ds"
              data-testid="open-ds-downloads"
              className="hig-pressable hig-hover-surface flex h-[52px] w-full items-center justify-between rounded-hig-tile bg-hig-surface-raised px-5"
            >
              <span className="flex items-center gap-2.5 text-[16px] font-semibold text-hig-ink-primary">
                <Download className="h-5 w-5 text-hig-ink-secondary" />
                <span>Open DS downloads</span>
              </span>
              <ChevronRight className="h-5 w-5 text-hig-ink-tertiary" />
            </a>
          </section>

          {/* Software & OTA Updates Card (Connected-Only via Pit PC) */}
          <section
            aria-label="Cart software updates"
            className="flex shrink-0 flex-col gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
          >
            <div className="flex items-center justify-between gap-2 px-3 pt-2 pb-1">
              <div className="flex items-center gap-2">
                <ArrowUpCircle
                  className={`h-5 w-5 ${
                    status?.update_available_version ? "text-hig-active" : "text-hig-ink-secondary"
                  }`}
                />
                <h2 className="text-[17px] font-semibold text-hig-ink-primary">
                  Software updates
                </h2>
              </div>
              <span className="font-mono text-[13px] font-semibold text-hig-ink-secondary hig-tabular">
                v{status?.app_version ?? "0.0.0"}
              </span>
            </div>

            {(() => {
              const uState = status?.update_state ?? "idle";
              const uBusy =
                uState === "requested" ||
                uState === "transferring" ||
                uState === "installing" ||
                uState === "restarting";
              const availVer = status?.update_available_version;

              if (uBusy) {
                // Counterpart of `pit-agent/dashboard/src/components/PitUpdateSteps.tsx`: the Cart
                // only shows the receive/install leg it drives, while the Pit shows the full
                // download → verify → push → install chain it orchestrates.
                const steps = [
                  "Requested from Pit PC",
                  "Receiving package",
                  "Install & restart",
                ];
                // Explicit mapping so an unrecognised busy state reads as "receiving", never as a
                // finished install.
                let stepIndex: number;
                switch (uState) {
                  case "requested":
                    stepIndex = 0;
                    break;
                  case "transferring":
                    stepIndex = 1;
                    break;
                  case "installing":
                  case "restarting":
                    stepIndex = 2;
                    break;
                  default:
                    stepIndex = 1;
                    break;
                }

                const pct =
                  status?.update_progress_pct != null
                    ? Math.max(4, Math.min(100, Math.round(status.update_progress_pct)))
                    : Math.round(((stepIndex + 1) / steps.length) * 85);

                return (
                  <div className="flex flex-col gap-2.5 rounded-hig-tile border border-hig-active-border bg-hig-active-surface px-4 py-3.5">
                    <div className="flex flex-col gap-1">
                      <div className="flex items-center justify-between gap-2 text-[12px]">
                        <span className="truncate font-medium text-hig-active-text">
                          {status?.update_detail || "Installing update…"}
                        </span>
                        <span className="shrink-0 font-mono font-bold text-hig-ink-primary hig-tabular">
                          {pct}%
                        </span>
                      </div>
                      <div className="h-2 w-full overflow-hidden rounded-full bg-hig-inset">
                        <div
                          className="h-full rounded-full bg-hig-brand transition-[width] duration-300 ease-out"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                    {steps.map((label, idx) => {
                      const done = idx < stepIndex;
                      const active = idx === stepIndex;
                      return (
                        <div key={label} className="flex items-center gap-2.5">
                          <span className="flex h-4 w-4 shrink-0 items-center justify-center">
                            {done ? (
                              <Check className="h-3.5 w-3.5 text-hig-ok" strokeWidth={3} />
                            ) : active ? (
                              <RefreshCw className="h-3.5 w-3.5 animate-spin text-hig-active" />
                            ) : (
                              <span className="h-1 w-1 rounded-full bg-hig-sep-strong" />
                            )}
                          </span>
                          <div className="min-w-0">
                            <div
                              className={`text-[13px] ${
                                active
                                  ? "font-semibold text-hig-ink-primary"
                                  : "text-hig-ink-tertiary"
                              }`}
                            >
                              {label}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                    {updateLogLines.length > 0 && (
                      <pre className="hig-scroll-clean max-h-28 overflow-y-auto rounded-hig-sm border border-hig-sep-hairline bg-ink p-2 font-mono text-[11px] leading-relaxed text-hig-ink-secondary">
                        {updateLogLines.join("\n")}
                      </pre>
                    )}
                  </div>
                );
              }

              if (uState === "error") {
                return (
                  <div className="flex flex-col gap-2.5 rounded-hig-tile border border-hig-err-border bg-hig-err-surface px-4 py-3.5">
                    <div className="text-[13px] text-hig-err-text">
                      {status?.update_error ||
                        status?.update_detail ||
                        "Update did not finish. Retry from Pit Station."}
                    </div>
                    {updateLogLines.length > 0 && (
                      <pre className="hig-scroll-clean max-h-28 overflow-y-auto rounded-hig-sm border border-hig-err-border bg-ink p-2 font-mono text-[11px] leading-relaxed text-hig-ink-secondary">
                        {updateLogLines.join("\n")}
                      </pre>
                    )}
                    {status?.pit_connected && availVer && onRequestUpdate && (
                      <PressableButton
                        onClick={onRequestUpdate}
                        data-testid="cart-retry-update"
                        className="flex h-12 min-h-[48px] w-full items-center justify-center gap-2 rounded-hig-control bg-hig-brand px-4 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
                      >
                        <Download className="h-4 w-4" />
                        <span>Retry Cart Update (v{availVer})</span>
                      </PressableButton>
                    )}
                  </div>
                );
              }

              if (status?.pit_connected && availVer) {
                return (
                  <div className="flex flex-col gap-2.5">
                    <div className="flex items-center justify-between gap-3 rounded-hig-tile border border-hig-active-border bg-hig-active-surface px-4 py-3">
                      <div className="min-w-0">
                        <div className="text-[15px] font-bold text-hig-ink-primary">
                          v{availVer} ready via Pit PC
                        </div>
                        <div className="truncate text-[13px] text-hig-active-text">
                          {status.update_asset_size_mb
                            ? `${status.update_asset_size_mb} MB · Verified over Pit Ethernet`
                            : "Verified over Pit Ethernet"}
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center gap-2.5">
                      <PressableButton
                        onClick={onRequestUpdate}
                        data-testid="cart-request-update"
                        className="flex h-[52px] flex-1 items-center justify-center gap-2 rounded-hig-tile bg-hig-brand px-5 text-[15px] font-bold text-hig-ink-inverse shadow-hig-control"
                      >
                        <Download className="h-5 w-5" />
                        <span>Update Cart Now</span>
                      </PressableButton>
                      {!status.update_dismissed && onDismissUpdate && (
                        <PressableButton
                          onClick={onDismissUpdate}
                          className="flex h-[52px] shrink-0 items-center justify-center rounded-hig-tile border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-secondary hig-hover-surface"
                        >
                          Later
                        </PressableButton>
                      )}
                    </div>
                  </div>
                );
              }

              return (
                <div className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-4 py-3 text-[13px] text-hig-ink-tertiary">
                  {status?.update_error
                    ? status.update_error
                    : status?.pit_connected
                      ? "Cart Hub is up to date with Pit Station."
                      : "Connect Cart to Pit Ethernet to check for updates."}
                </div>
              );
            })()}

            {onRestartCartHub && (
              <div className="pt-1">
                {confirmRestart ? (
                  <div className="flex items-center gap-2.5">
                    <PressableButton
                      onClick={async () => {
                        setRestarting(true);
                        setConfirmRestart(false);
                        try {
                          await onRestartCartHub();
                        } finally {
                          setRestarting(false);
                        }
                      }}
                      disabled={restarting}
                      data-testid="confirm-restart-cart"
                      className="flex h-[52px] flex-1 items-center justify-center gap-2 rounded-hig-tile bg-hig-alert px-4 text-[15px] font-bold text-hig-ink-primary shadow-hig-control"
                    >
                      <Power className="h-4 w-4" />
                      <span>{restarting ? "Restarting…" : "Confirm restart"}</span>
                    </PressableButton>
                    <PressableButton
                      onClick={() => setConfirmRestart(false)}
                      disabled={restarting}
                      className="flex h-[52px] shrink-0 items-center justify-center rounded-hig-tile border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-secondary hig-hover-surface"
                    >
                      Cancel
                    </PressableButton>
                  </div>
                ) : (
                  <PressableButton
                    onClick={() => setConfirmRestart(true)}
                    disabled={restarting}
                    data-testid="restart-cart-btn"
                    className="flex h-[52px] w-full items-center justify-center gap-2 rounded-hig-tile border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
                  >
                    <Power className="h-4 w-4 text-hig-ink-secondary" />
                    <span>Restart Cart Hub</span>
                  </PressableButton>
                )}
              </div>
            )}
          </section>
        </div>

        {/* Right Column: Auto-Ingest Rules + Cart Identity Config */}
        <section
          aria-label="Auto-ingest rules and cart identity"
          className="flex min-w-0 flex-1 flex-col justify-between gap-4 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
        >
          <div className="flex min-h-0 flex-1 flex-col gap-3">
            <div className="flex shrink-0 items-center justify-between gap-2">
              <h2 className="text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
                Auto-ingest rules
              </h2>
              <span className="inline-flex items-center rounded-full border border-hig-ok-border bg-hig-ok-surface px-3 py-[5px] font-mono text-[13px] font-semibold text-hig-ok-text hig-tabular">
                {activeRulesCount} of {rules.length} active
              </span>
            </div>

            <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
              {rules.map((r, idx) => (
                <AccessibleSwitch
                  key={r.field}
                  label={r.name}
                  description={r.desc}
                  checked={Boolean(config?.[r.field])}
                  testId={`toggle-${r.field}`}
                  showDivider={idx < rules.length - 1}
                  onToggle={() => {
                    if (config) onToggleSetting(r.field, !Boolean(config[r.field]));
                  }}
                />
              ))}
            </div>
          </div>

          {config && (
            <div className="grid shrink-0 grid-cols-3 gap-3 border-t border-hig-sep-hairline pt-4">
              <IdentityConfigTile
                label="Team number"
                value={String(config.team_number)}
                readOnly
                testId="config-team-number"
              />
              <IdentityConfigTile
                label="Default event"
                value={config.default_event_code}
                uppercase
                testId="config-default-event"
                onCommit={(v) =>
                  onSaveIdentity(
                    config.team_number,
                    v || config.default_event_code,
                    config.roborio_host
                  )
                }
              />
              <IdentityConfigTile
                label="roboRIO host"
                value={config.roborio_host}
                testId="config-roborio-host"
                onCommit={(v) =>
                  onSaveIdentity(
                    config.team_number,
                    config.default_event_code,
                    v || config.roborio_host
                  )
                }
              />
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
