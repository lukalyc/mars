import { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowUpCircle,
  Calendar,
  Check,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CloudUpload,
  Copy,
  Cpu,
  Download,
  HardDrive,
  Laptop,
  Lock,
  Network,
  Power,
  RefreshCw,
  Settings,
} from "lucide-react";
import { PressableButton } from "../motion/spring";
import type {
  PitLiveStatus,
  PitUpdateSnapshot,
} from "../types";
import { PitUpdateSteps } from "./PitUpdateSteps";

interface PipelineViewProps {
  status: PitLiveStatus | null;
  updates: PitUpdateSnapshot | null;
  manualCartUrl: string;
  onManualCartUrlChange: (url: string) => void;
  onSyncCart: () => void;
  onScanShuttle: () => void;
  onRetryUploads: () => void;
  onCheckUpdates: () => void;
  onApplyPitUpdate: () => void;
  onSaveCartConfigOverrides?: (
    overrides: Record<string, unknown>
  ) => Promise<boolean | void>;
  onRestartPitAgent?: () => Promise<void> | void;
  onBackToMatches: () => void;
  onSetActiveEvent?: (eventCode: string) => Promise<void>;
  onOpenEventPicker?: () => void;
  onOpenUnsortedVault?: () => void;
  onOpenSettings?: () => void;
  syncingCart?: boolean;
  scanningShuttle?: boolean;
  checkingUpdates?: boolean;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to execCommand fallback (e.g. non-HTTPS LAN HTTP contexts)
    }
  }
  if (typeof document === "undefined") return false;
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.top = "-9999px";
  textarea.style.left = "-9999px";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  try {
    textarea.focus();
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    document.body.removeChild(textarea);
  }
}

export function PipelineView({
  status,
  updates,
  manualCartUrl,
  onManualCartUrlChange,
  onSyncCart,
  onScanShuttle,
  onRetryUploads,
  onCheckUpdates,
  onApplyPitUpdate,
  onSaveCartConfigOverrides,
  onRestartPitAgent,
  onBackToMatches,
  onSetActiveEvent,
  onOpenEventPicker,
  onOpenUnsortedVault,
  onOpenSettings,
  syncingCart = false,
  scanningShuttle = false,
  checkingUpdates = false,
}: PipelineViewProps) {
  const [eventInput, setEventInput] = useState("");
  const [savingEvent, setSavingEvent] = useState(false);
  const [confirmRestart, setConfirmRestart] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [showCartConfigPrep, setShowCartConfigPrep] = useState(false);
  const [cartOverridesDraft, setCartOverridesDraft] = useState<Record<string, unknown>>({});
  const [overridesError, setOverridesError] = useState<string | null>(null);
  const [savingOverrides, setSavingOverrides] = useState(false);
  const [uploadErrorExpanded, setUploadErrorExpanded] = useState(false);
  const [copiedUploadError, setCopiedUploadError] = useState(false);
  const copyTimerRef = useRef<number | null>(null);
  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);
  const cartOnline = Boolean(status?.cart_connected);
  const cartLowDisk =
    cartOnline && /low disk/i.test(status?.cart_detail ?? "");
  const shuttleSyncing = Boolean(
    status?.shuttle_syncing || (status?.shuttle_connected && !status?.shuttle_safe_to_remove)
  );
  const shuttleSafe = Boolean(
    status?.shuttle_connected && status?.shuttle_safe_to_remove && !status?.shuttle_syncing
  );
  const driveFault = (status?.upload_failed_count ?? 0) > 0;
  const driveUploading = Boolean(status?.upload_active_file);
  const rcloneAvailable = Boolean(status?.rclone_available);
  const rcloneDisabledByConfig = status?.rclone_enabled === false;
  const driveDisabled = rcloneDisabledByConfig || !rcloneAvailable;
  const cartBusy = [
    "requested",
    "transferring",
    "downloading",
    "installing",
    "restarting",
  ].includes(updates?.cart_update_state ?? "");
  // Mirrors the update overlay's guard so the in-page buttons cannot start a second run.
  const updateBusy =
    ["checking", "downloading", "transferring", "installing", "restarting"].includes(
      updates?.state ?? ""
    ) || cartBusy;

  return (
    <div className="flex min-h-full w-full flex-col gap-5 p-6">
      {/* Header Row */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
            Sync pipeline
          </h1>
          <p className="text-[15px] text-hig-ink-secondary hig-tabular">
            Pit Station · Team {status?.team_number ?? 118} · Local archive{" "}
            {status?.archive_root || "C:\\FRC_MatchData"}
          </p>
        </div>

        <div className="flex items-center gap-3">
          <PressableButton
            onClick={onScanShuttle}
            className="flex h-[52px] items-center gap-2.5 rounded-hig-control bg-hig-surface-raised pl-[18px] pr-5 text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            <HardDrive className="h-[18px] w-[18px] text-hig-ink-secondary" />
            <span>{scanningShuttle ? "Scanning…" : "Scan shuttle"}</span>
          </PressableButton>

          <PressableButton
            onClick={onBackToMatches}
            className="flex h-[52px] items-center gap-2.5 rounded-hig-control hig-btn-secondary pl-[18px] pr-[22px] text-[15px]"
          >
            <ArrowLeft className="h-[18px] w-[18px]" />
            <span>Back to Matches</span>
          </PressableButton>
        </div>
      </div>

      {/* Two-Column Pipeline Grid */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-6 lg:grid-cols-2">
        {/* Left Column: Ingest (Cart Ethernet + Shuttle SSD) */}
        <div className="flex flex-col gap-5">
          {/* Cart Ethernet Uplink Card */}
          <section
            aria-label="Cart Ethernet uplink"
            className="flex shrink-0 flex-col gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
          >
                <div
                  className={`flex flex-col gap-2.5 rounded-hig-tile border px-6 py-5 ${
                    cartLowDisk
                      ? "border-hig-err-border bg-hig-err-surface"
                      : cartOnline
                        ? "border-hig-ok-border bg-hig-ok-surface"
                        : "border-hig-sep-hairline bg-hig-inset"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <Network
                        className={`h-[22px] w-[22px] ${
                          cartLowDisk
                            ? "text-hig-err"
                            : cartOnline
                              ? "text-hig-ok"
                              : "text-hig-ink-tertiary"
                        }`}
                      />
                      <h2 className="text-[20px] font-bold tracking-[-0.015em] text-hig-ink-primary">
                        Cart Ethernet uplink
                      </h2>
                    </div>
                    <span
                      className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 font-mono text-[12px] font-bold ${
                        cartLowDisk
                          ? "bg-hig-alert text-hig-ink-primary"
                          : cartOnline
                            ? "bg-hig-ok text-hig-ok-ink"
                            : "bg-hig-control text-hig-ink-secondary"
                      }`}
                    >
                      {cartOnline && !cartLowDisk && (
                        <Check className="h-3 w-3" strokeWidth={3.2} />
                      )}
                      <span>
                        {cartLowDisk
                          ? "LOW DISK"
                          : cartOnline
                            ? "ONLINE"
                            : "WAITING"}
                      </span>
                    </span>
                  </div>

                  <p
                    className={`text-[15px] ${
                      cartLowDisk
                        ? "text-hig-err-text"
                        : cartOnline
                          ? "text-hig-ok-text"
                          : "text-hig-ink-secondary"
                    }`}
                  >
                    {status?.cart_detail ||
                      "Waiting for Cart Hub on Pit Ethernet"}
                  </p>
                </div>

            <div className="flex items-center gap-3">
              <input
                type="text"
                value={manualCartUrl}
                onChange={(e) => onManualCartUrlChange(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.nativeEvent.isComposing && !syncingCart) {
                    e.preventDefault();
                    onSyncCart();
                  }
                }}
                placeholder="Optional Cart URL override (auto-discovered via mDNS)"
                aria-label="Optional Cart URL override"
                className="h-[52px] min-w-0 flex-1 rounded-hig-control border border-hig-sep-subtle bg-ink px-4 font-mono text-[13px] text-hig-ink-primary placeholder:text-hig-ink-tertiary outline-none focus:border-hig-active"
              />
              <PressableButton
                onClick={onSyncCart}
                disabled={syncingCart}
                className="flex h-[52px] shrink-0 items-center justify-center gap-2 rounded-hig-control hig-btn-secondary px-[22px] text-[15px] disabled:opacity-60"
              >
                <RefreshCw
                  className={`h-[18px] w-[18px] ${syncingCart ? "animate-spin" : ""}`}
                />
                <span>Sync now</span>
              </PressableButton>
            </div>
          </section>

          {/* USB Shuttle SSD Handoff Card */}
          <section
            aria-label="USB Shuttle SSD handoff"
            className="flex min-h-[280px] flex-1 flex-col justify-between gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
          >
            <div
              className={`flex flex-1 flex-col justify-between gap-4 rounded-hig-tile p-6 ${
                shuttleSyncing
                  ? "hig-verdict-active"
                  : shuttleSafe
                    ? "hig-verdict-ok"
                    : " bg-hig-inset"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span
                  className={`text-[15px] font-bold ${
                    shuttleSafe ? "text-hig-ok-ink" : "text-hig-ink-secondary"
                  }`}
                >
                  USB Shuttle SSD
                </span>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-mono text-[13px] font-bold hig-tabular ${
                    shuttleSyncing
                      ? "bg-hig-active text-hig-ink-inverse"
                      : shuttleSafe
                        ? "bg-[rgba(0,0,0,0.16)] text-hig-ok-ink"
                        : "bg-hig-control text-hig-ink-secondary"
                  }`}
                >
                  {(shuttleSyncing || shuttleSafe) && (
                    <span className="hig-lamp" data-state={shuttleSyncing ? "hold" : "safe"} aria-hidden />
                  )}
                  {status?.shuttle_mount
                    ? `${status.shuttle_mount} · ${status.matches_total} matches`
                    : "Not inserted"}
                </span>
              </div>

              <div className="flex items-center gap-3">
                {shuttleSyncing ? (
                  <HardDrive className="h-8 w-8 shrink-0 text-hig-active" />
                ) : shuttleSafe ? (
                  <CircleCheck className="h-8 w-8 shrink-0 text-hig-ok-ink" />
                ) : (
                  <HardDrive className="h-8 w-8 shrink-0 text-hig-ink-disabled" />
                )}
                <h2
                  className={`text-[30px] font-bold leading-tight tracking-[-0.02em] ${
                    shuttleSafe ? "text-hig-ok-ink" : "text-hig-ink-primary"
                  }`}
                >
                  {shuttleSyncing
                    ? status?.shuttle_syncing
                      ? "Copying from shuttle…"
                      : "Do not remove shuttle"
                    : shuttleSafe
                      ? "Safe to remove shuttle"
                      : "Insert FRC_SHUTTLE to import"}
                </h2>
              </div>

              <p
                className={`text-[15px] font-medium ${
                  shuttleSyncing
                    ? "text-hig-active-text"
                    : shuttleSafe
                      ? "text-hig-ok-ink/90"
                      : "text-hig-ink-tertiary"
                }`}
              >
                {status?.shuttle_detail ||
                  (shuttleSyncing
                    ? "Wait until import finishes before unplugging FRC_SHUTTLE."
                    : "Plug in detachable exFAT shuttle drive if Pit Ethernet is unavailable.")}
              </p>
            </div>

            <PressableButton
              onClick={onScanShuttle}
              className="flex h-[52px] w-full shrink-0 items-center justify-between rounded-hig-tile bg-hig-surface-raised px-5 hig-hover-surface"
            >
              <span className="flex items-center gap-2.5 text-[16px] font-semibold text-hig-ink-primary">
                <HardDrive className="h-5 w-5 text-hig-ink-secondary" />
                <span>Scan USB shuttle drive</span>
              </span>
              <ChevronRight className="h-5 w-5 text-hig-ink-tertiary" />
            </PressableButton>
          </section>
        </div>

        {/* Right Column: Google Shared Drive & Software Updates */}
        <div className="flex flex-col gap-5">
          {/* Google Shared Drive Sync Card */}
          <section
            aria-label="Google Shared Drive sync"
            className="flex shrink-0 flex-col gap-4 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
          >
            <div className="flex flex-col gap-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <CloudUpload
                    className={`h-[22px] w-[22px] ${
                      driveDisabled
                        ? "text-hig-ink-tertiary"
                        : driveFault
                          ? "text-hig-err"
                          : driveUploading
                            ? "text-hig-active"
                            : "text-hig-ok"
                    }`}
                  />
                  <h2 className="text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
                    Google Shared Drive sync
                  </h2>
                </div>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 font-mono text-[12px] font-bold ${
                    driveDisabled
                      ? "border-hig-sep-subtle bg-hig-control text-hig-ink-secondary"
                      : driveFault
                        ? "border-hig-err-border bg-hig-err-surface text-hig-err-text"
                        : driveUploading
                          ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                          : "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                  }`}
                >
                  {driveFault && !driveDisabled && <CircleAlert className="h-3.5 w-3.5 text-hig-err" />}
                  <span>
                    {rcloneDisabledByConfig
                      ? "Disabled in Settings"
                      : !rcloneAvailable
                        ? "rclone missing / not configured"
                        : driveFault
                          ? "ATTENTION"
                          : driveUploading
                            ? `SYNCING · rclone${status?.upload_active_pct != null ? ` (${Math.round(status.upload_active_pct)}%)` : ""}`
                            : "SYNCED"}
                  </span>
                </span>
              </div>

              <div className="flex flex-col gap-2.5 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-5 py-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-mono text-[15px] font-semibold text-hig-ink-primary">
                    {rcloneDisabledByConfig
                      ? "Google Shared Drive disabled in Pit Settings"
                      : !rcloneAvailable
                        ? "rclone missing or not configured"
                        : status?.upload_active_file
                          ? `Uploading ${status.upload_active_file}`
                          : "All bundles uploaded"}
                  </span>
                  <span className="shrink-0 font-mono text-[13px] font-semibold text-hig-active-text hig-tabular">
                    {status?.upload_pending_count ?? 0} pending ·{" "}
                    {status?.upload_failed_count ?? 0} failed
                  </span>
                </div>

                {status?.upload_last_error && (
                  <div
                    data-testid="pit-upload-last-error"
                    className="flex flex-col gap-2 rounded-hig-sm border border-hig-err-border bg-hig-err-surface px-3 py-2"
                  >
                    <p
                      className={`font-mono text-[12px] text-hig-err-text ${
                        uploadErrorExpanded ? "whitespace-pre-wrap break-words" : "truncate"
                      }`}
                    >
                      {status.upload_last_error}
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setUploadErrorExpanded((v) => !v)}
                        className="inline-flex items-center gap-1 rounded-hig-sm border border-hig-err-border bg-hig-surface-raised px-2.5 py-1 text-[11px] font-semibold text-hig-ink-primary hig-hover-surface"
                      >
                        {uploadErrorExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        <span>{uploadErrorExpanded ? "Collapse error" : "Show full error"}</span>
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          const copied = await copyTextToClipboard(status.upload_last_error ?? "");
                          if (copied) {
                            setCopiedUploadError(true);
                            if (copyTimerRef.current !== null) {
                              window.clearTimeout(copyTimerRef.current);
                            }
                            copyTimerRef.current = window.setTimeout(() => {
                              copyTimerRef.current = null;
                              setCopiedUploadError(false);
                            }, 2000);
                          } else {
                            setCopiedUploadError(false);
                            setUploadErrorExpanded(true);
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded-hig-sm border border-hig-sep-subtle bg-hig-surface-raised px-2.5 py-1 text-[11px] font-semibold text-hig-ink-primary hig-hover-surface"
                      >
                        <Copy className="h-3.5 w-3.5" />
                        <span>{copiedUploadError ? "Copied" : "Copy error"}</span>
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {/* Locked Read-Only Local Archive Path Tile */}
              <div className="flex h-[60px] items-center justify-between gap-3 rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-4">
                <div className="flex min-w-0 flex-col gap-0.5">
                  <span className="text-[12px] font-medium text-hig-ink-tertiary">
                    Local Pit archive (read-only)
                  </span>
                  <span className="truncate font-mono text-[15px] font-bold text-hig-ink-secondary">
                    {status?.archive_root || "C:\\FRC_MatchData"}
                  </span>
                </div>
                <Lock className="h-4 w-4 shrink-0 text-hig-ink-tertiary" aria-hidden="true" />
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2.5">
              <PressableButton
                onClick={onRetryUploads}
                className="flex h-[52px] min-w-[200px] flex-1 items-center justify-center gap-2.5 rounded-hig-control bg-hig-surface-raised px-4 text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                <RefreshCw className="h-[18px] w-[18px] text-hig-ink-secondary" />
                <span>Retry pending uploads</span>
              </PressableButton>
              {onOpenSettings && (
                <PressableButton
                  onClick={onOpenSettings}
                  data-testid="pipeline-open-settings"
                  className="flex h-[52px] shrink-0 items-center justify-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
                >
                  <Settings className="h-[18px] w-[18px] text-hig-ink-secondary" />
                  <span>Open Settings</span>
                </PressableButton>
              )}
            </div>
          </section>

          {/* Software & OTA Updates Card (Pit + Connected Cart) */}
          <section
            aria-label="Software and OTA updates"
            className="flex shrink-0 flex-col gap-4 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <ArrowUpCircle
                  className={`h-[22px] w-[22px] ${
                    updates?.pit_update_available || updates?.cart_update_available
                      ? "text-hig-active"
                      : "text-hig-ok"
                  }`}
                />
                <div>
                  <h2 className="text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
                    Software &amp; Cart updates
                  </h2>
                  <p className="text-[13px] text-hig-ink-secondary hig-tabular">
                    {updates?.latest_version
                      ? `Latest GitHub Release: v${updates.latest_version}${
                          updates.latest_asset_size_mb ? ` (${updates.latest_asset_size_mb} MB)` : ""
                        }`
                      : "Not checked yet"}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2.5">
                <PressableButton
                  onClick={onCheckUpdates}
                  disabled={checkingUpdates || updateBusy}
                  className="flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary shadow-hig-control hig-hover-surface"
                >
                  <RefreshCw className={`h-4 w-4 ${checkingUpdates ? "animate-spin" : ""}`} />
                  <span>{checkingUpdates ? "Checking…" : "Check for updates"}</span>
                </PressableButton>
                {onRestartPitAgent && (
                  confirmRestart ? (
                    <div className="flex items-center gap-2">
                      <PressableButton
                        onClick={async () => {
                          setRestarting(true);
                          setConfirmRestart(false);
                          try {
                            await onRestartPitAgent();
                          } finally {
                            setRestarting(false);
                          }
                        }}
                        disabled={restarting}
                        data-testid="confirm-restart-pit"
                        className="flex h-11 items-center gap-1.5 rounded-hig-control bg-hig-alert px-4 text-[14px] font-bold text-hig-ink-primary shadow-hig-control"
                      >
                        <Power className="h-4 w-4" />
                        <span>{restarting ? "Restarting…" : "Confirm restart"}</span>
                      </PressableButton>
                      <PressableButton
                        onClick={() => setConfirmRestart(false)}
                        disabled={restarting}
                        className="flex h-11 items-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[14px] font-semibold text-hig-ink-secondary hig-hover-surface"
                      >
                        Cancel
                      </PressableButton>
                    </div>
                  ) : (
                    <PressableButton
                      onClick={() => setConfirmRestart(true)}
                      disabled={restarting || updateBusy}
                      data-testid="restart-pit-btn"
                      className="flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary shadow-hig-control hig-hover-surface"
                    >
                      <Power className="h-4 w-4 text-hig-ink-secondary" />
                      <span>Restart Pit Agent</span>
                    </PressableButton>
                  )
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 2xl:grid-cols-2">
              {/* Pit Station tile */}
              <div className="flex items-center justify-between gap-3 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-5 py-4">
                <div className="flex min-w-0 items-center gap-3">
                  <Laptop className="h-5 w-5 shrink-0 text-hig-ink-secondary" />
                  <div className="min-w-0">
                    <div className="text-[15px] font-semibold text-hig-ink-primary">Pit Station</div>
                    <div className="font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                      Installed v{updates?.pit_version ?? status?.app_version ?? "0.0.0"}
                      {updates?.pit_update_available && updates.latest_version
                        ? ` → v${updates.latest_version}`
                        : ""}
                    </div>
                  </div>
                </div>
                {updates?.pit_update_available ? (
                  <PressableButton
                    onClick={onApplyPitUpdate}
                    disabled={updateBusy}
                    className="flex h-10 shrink-0 items-center gap-1.5 rounded-hig-control bg-hig-active px-4 text-[13px] font-bold text-hig-ink-inverse"
                  >
                    <Download className="h-3.5 w-3.5" />
                    <span>Update Pit</span>
                  </PressableButton>
                ) : (
                  <span className="inline-flex items-center gap-1 rounded-full border border-hig-ok-border bg-hig-ok-surface px-3 py-1 font-mono text-[12px] font-bold text-hig-ok-text">
                    <Check className="h-3 w-3 text-hig-ok" strokeWidth={3} />
                    Up to date
                  </span>
                )}
              </div>

              {/* Cart Hub tile */}
              <div className="flex items-center justify-between gap-3 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-5 py-4">
                <div className="flex min-w-0 items-center gap-3">
                  <Cpu className="h-5 w-5 shrink-0 text-hig-ink-secondary" />
                  <div className="min-w-0">
                    <div className="text-[15px] font-semibold text-hig-ink-primary">Cart Hub</div>
                    <div className="font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                      {!updates?.cart_connected
                        ? "Connect Cart Ethernet to check & update"
                        : `Installed v${updates.cart_version ?? "0.0.0"}${
                            updates.cart_update_available && updates.latest_version
                              ? ` → v${updates.latest_version}`
                              : ""
                          }`}
                    </div>
                  </div>
                </div>
                {updates?.cart_connected && cartBusy ? (
                  <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-hig-active-border bg-hig-active-surface px-3 py-1 font-mono text-[12px] font-bold text-hig-active-text">
                    Updating…
                  </span>
                ) : updates?.cart_connected && updates.cart_update_available ? (
                  <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-hig-warn-border bg-hig-warn-surface px-3 py-1 font-mono text-[12px] font-bold text-hig-warn-text">
                    Start on Cart
                  </span>
                ) : updates?.cart_connected ? (
                  <span className="inline-flex items-center gap-1 rounded-full border border-hig-ok-border bg-hig-ok-surface px-3 py-1 font-mono text-[12px] font-bold text-hig-ok-text">
                    <Check className="h-3 w-3 text-hig-ok" strokeWidth={3} />
                    Up to date
                  </span>
                ) : (
                  <span className="rounded-full bg-hig-control px-3 py-1 font-mono text-[12px] font-semibold text-hig-ink-secondary">
                    Offline
                  </span>
                )}
              </div>
            </div>

            {updates && <PitUpdateSteps updates={updates} />}

            {updates?.cart_connected &&
              updates.cart_update_available &&
              (updates.cart_config_schema?.length ?? 0) > 0 &&
              onSaveCartConfigOverrides && (
                <div className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-4 py-3">
                  <button
                    type="button"
                    onClick={() => setShowCartConfigPrep((v) => !v)}
                    className="flex w-full items-center justify-between gap-2 text-left text-[13px] font-semibold text-hig-ink-primary"
                  >
                    <span>
                      Pre-configure Cart settings for update
                      {(updates.cart_config_missing_keys?.length ?? 0) > 0 && (
                        <span className="ml-2 rounded-full bg-hig-warn-surface px-2 py-0.5 font-mono text-[11px] text-hig-warn-text">
                          {updates.cart_config_missing_keys?.length} new
                        </span>
                      )}
                    </span>
                    <ChevronRight
                      className={`h-4 w-4 text-hig-ink-tertiary transition-transform ${
                        showCartConfigPrep || (updates.cart_config_missing_keys?.length ?? 0) > 0
                          ? "rotate-90"
                          : ""
                      }`}
                    />
                  </button>

                  {(showCartConfigPrep || (updates.cart_config_missing_keys?.length ?? 0) > 0) && (
                    <div className="mt-3 space-y-2.5 border-t border-hig-sep-hairline pt-3">
                      <p className="text-[12px] text-hig-ink-tertiary">
                        Cart has no keyboard. Set any new or updated Cart settings here — Pit sends them automatically when Cart confirms the update.
                      </p>
                      {(updates.cart_config_schema ?? []).map((field) => {
                        const currentVal =
                          field.key in cartOverridesDraft
                            ? cartOverridesDraft[field.key]
                            : (updates.cart_config_overrides?.[field.key] ??
                              updates.cart_config?.[field.key] ??
                              field.default);
                        const isMissing = updates.cart_config_missing_keys?.includes(field.key);
                        const isNumeric =
                          field.type === "integer" || field.type === "number";
                        return (
                          <div
                            key={field.key}
                            className="flex items-center justify-between gap-3 rounded-hig-sm border border-hig-sep-hairline bg-hig-surface px-3 py-2"
                          >
                            <div className="min-w-0">
                              <div className="text-[13px] font-semibold text-hig-ink-primary">
                                {field.label}
                                {isMissing && (
                                  <span className="ml-1.5 font-mono text-[11px] text-hig-warn-text">
                                    (new)
                                  </span>
                                )}
                              </div>
                              <div className="truncate text-[11px] text-hig-ink-tertiary">
                                {field.description}
                              </div>
                            </div>
                            {field.type === "boolean" ? (
                              <PressableButton
                                onClick={() => {
                                  setOverridesError(null);
                                  setCartOverridesDraft((prev) => ({
                                    ...prev,
                                    [field.key]: !Boolean(currentVal),
                                  }));
                                }}
                                className={`h-8 shrink-0 rounded-hig-control border px-3 font-mono text-[12px] font-bold ${
                                  Boolean(currentVal)
                                    ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                                    : "border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary"
                                }`}
                              >
                                {Boolean(currentVal) ? "ON" : "OFF"}
                              </PressableButton>
                            ) : isNumeric ? (
                              <input
                                type="number"
                                inputMode={field.type === "integer" ? "numeric" : "decimal"}
                                step={field.type === "integer" ? 1 : "any"}
                                aria-label={field.label}
                                value={String(currentVal ?? "")}
                                onChange={(e) => {
                                  setOverridesError(null);
                                  setCartOverridesDraft((prev) => ({
                                    ...prev,
                                    [field.key]: e.target.value,
                                  }));
                                }}
                                className="h-8 w-36 shrink-0 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-2.5 font-mono text-[12px] text-hig-ink-primary outline-none focus:border-hig-active"
                              />
                            ) : (
                              <input
                                type="text"
                                aria-label={field.label}
                                value={String(currentVal ?? "")}
                                onChange={(e) => {
                                  setOverridesError(null);
                                  setCartOverridesDraft((prev) => ({
                                    ...prev,
                                    [field.key]: e.target.value,
                                  }));
                                }}
                                className="h-8 w-36 shrink-0 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-2.5 font-mono text-[12px] text-hig-ink-primary outline-none focus:border-hig-active"
                              />
                            )}
                          </div>
                        );
                      })}
                      {overridesError && (
                        <p
                          role="alert"
                          className="rounded-hig-sm border border-hig-err-border bg-hig-err-surface px-3 py-2 text-[12px] font-semibold text-hig-err-text"
                        >
                          {overridesError}
                        </p>
                      )}
                      <div className="flex justify-end pt-1">
                        <PressableButton
                          disabled={savingOverrides}
                          onClick={async () => {
                            const schema = updates.cart_config_schema ?? [];
                            const missingKeys = new Set(
                              updates.cart_config_missing_keys ?? []
                            );
                            const existingOverrides =
                              updates.cart_config_overrides ?? {};
                            const payload: Record<string, unknown> = {
                              ...existingOverrides,
                            };

                            for (const field of schema) {
                              const inDraft = field.key in cartOverridesDraft;
                              const inExisting = field.key in existingOverrides;
                              const isMissing = missingKeys.has(field.key);
                              if (!inDraft && !inExisting && !isMissing) continue;

                              const raw = inDraft
                                ? cartOverridesDraft[field.key]
                                : (existingOverrides[field.key] ??
                                  updates.cart_config?.[field.key] ??
                                  field.default);

                              if (field.type === "boolean") {
                                payload[field.key] = Boolean(raw);
                              } else if (
                                field.type === "integer" ||
                                field.type === "number"
                              ) {
                                const text =
                                  typeof raw === "number"
                                    ? String(raw)
                                    : String(raw ?? "").trim();
                                if (!text) {
                                  setOverridesError(
                                    `"${field.label}" must be a valid ${field.type === "integer" ? "whole number" : "number"}.`
                                  );
                                  return;
                                }
                                if (field.type === "integer") {
                                  if (!/^-?\d+$/.test(text)) {
                                    setOverridesError(
                                      `"${field.label}" must be a valid whole number.`
                                    );
                                    return;
                                  }
                                  const parsed = Number.parseInt(text, 10);
                                  if (!Number.isSafeInteger(parsed)) {
                                    setOverridesError(
                                      `"${field.label}" must be a valid whole number.`
                                    );
                                    return;
                                  }
                                  payload[field.key] = parsed;
                                } else {
                                  const parsed = Number(text);
                                  if (!Number.isFinite(parsed)) {
                                    setOverridesError(
                                      `"${field.label}" must be a valid number.`
                                    );
                                    return;
                                  }
                                  payload[field.key] = parsed;
                                }
                              } else {
                                payload[field.key] = String(raw ?? "");
                              }
                            }

                            setOverridesError(null);
                            setSavingOverrides(true);
                            try {
                              const ok = await onSaveCartConfigOverrides(payload);
                              if (ok !== false) {
                                setCartOverridesDraft({});
                              }
                            } finally {
                              setSavingOverrides(false);
                            }
                          }}
                          className="hig-btn-primary h-9 rounded-hig-control px-4 text-[13px]"
                        >
                          {savingOverrides ? "Saving…" : "Save Cart settings for update"}
                        </PressableButton>
                      </div>
                    </div>
                  )}
                </div>
              )}
          </section>
        </div>
      </div>
      {/* Active Event & Archive Tools Card */}
      <section
        aria-label="Active Event and Archive Tools"
        className="flex shrink-0 flex-col gap-4 rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-6 shadow-hig-card"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Calendar className="h-[22px] w-[22px] text-hig-active" />
            <div>
              <h2 className="text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
                Active Event &amp; Archive Tools
              </h2>
              <p className="text-[13px] text-hig-ink-secondary">
                Active:{" "}
                <span className="font-mono font-bold text-hig-ink-primary">
                  {status?.active_event_code ?? "TEST"}
                </span>{" "}
                · Folder:{" "}
                <span className="font-mono">
                  {new Date().getFullYear()}_
                  {eventInput.trim().replace(/\s+/g, "_") ||
                    status?.active_event_code ||
                    "TEST"}
                </span>{" "}
                · Automatically synced to Cart Hub &amp; Shuttle SSD
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            {onOpenEventPicker && (
              <PressableButton
                onClick={onOpenEventPicker}
                className="flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                Switch Event
              </PressableButton>
            )}
            {onOpenUnsortedVault && (
              <PressableButton
                onClick={onOpenUnsortedVault}
                data-testid="pit-open-unsorted"
                className="flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-4 text-[13px] font-medium text-hig-ink-secondary hig-hover-surface"
              >
                Unsorted vault ({status?.unsorted_file_count ?? 0} file
                {(status?.unsorted_file_count ?? 0) === 1 ? "" : "s"})
              </PressableButton>
            )}
          </div>
        </div>

        {onSetActiveEvent && (
          <div className="flex flex-wrap items-center gap-3">
            <input
              type="text"
              value={eventInput}
              onChange={(e) => setEventInput(e.target.value)}
              onKeyDown={(e) => {
                const clean = eventInput.trim().replace(/\s+/g, "_");
                if (e.key === "Enter" && clean && !savingEvent) {
                  setSavingEvent(true);
                  void onSetActiveEvent(clean)
                    .then(() => setEventInput(""))
                    .catch(() => {})
                    .finally(() => setSavingEvent(false));
                }
              }}
              placeholder="Type active event name (e.g. Manor)"
              maxLength={24}
              className="h-11 min-w-[260px] flex-1 rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-4 font-mono text-[14px] font-bold text-hig-ink-primary outline-none focus:border-hig-active"
            />
            <PressableButton
              disabled={!eventInput.trim() || savingEvent}
              onClick={async () => {
                const clean = eventInput.trim().replace(/\s+/g, "_");
                if (!clean) return;
                setSavingEvent(true);
                try {
                  await onSetActiveEvent(clean);
                  setEventInput("");
                } catch {
                  // Parent shows error toast
                } finally {
                  setSavingEvent(false);
                }
              }}
              className="hig-btn-primary h-11 rounded-hig-control px-5 text-[14px]"
            >
              {savingEvent ? "Saving…" : "Set Active Event"}
            </PressableButton>
          </div>
        )}
      </section>
    </div>
  );
}
