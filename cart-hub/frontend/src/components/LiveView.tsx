import { memo } from "react";
import {
  AlertTriangle,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  Download,
  FolderOpen,
  Pencil,
  Tablet,
  Upload,
} from "lucide-react";
import type {
  CartLiveStatus,
  DebriefDeviceState,
  DeviceTransferState,
  RecentArrival,
} from "../types";
import { formatBytes, formatMatchDisplayLabel, formatTime } from "../utils";
import { PressableButton } from "./PressableButton";

interface LiveViewProps {
  status: CartLiveStatus | null;
  onOpenMatchKeypad: () => void;
  onOpenBrowseLogs: () => void;
  onOpenPickMedia: () => void;
  onOpenStagedTriage?: () => void;
  onMoveArrival?: (arrival: RecentArrival) => void;
  onQuickAssignArrival?: (arrival: RecentArrival) => void;
  onDismissArrival?: (arrivalId: string) => void;
}

function SpringProgressTrack({
  pct,
  colorClass,
  heightClass = "h-2",
  trackClass = "bg-track",
}: {
  pct: number;
  colorClass: string;
  heightClass?: string;
  trackClass?: string;
}) {
  const clamped = Math.min(100, Math.max(0, pct));
  return (
    <div className={`w-full overflow-hidden rounded-full ${trackClass} ${heightClass}`}>
      <div
        className={`h-full w-full origin-left rounded-full transition-transform duration-200 ease-out motion-reduce:transition-none ${colorClass}`}
        style={{ transform: `scaleX(${(clamped / 100).toFixed(4)})` }}
      />
    </div>
  );
}

function ChannelRow({
  device,
  showDivider,
}: {
  device: DeviceTransferState;
  showDivider: boolean;
}) {
  const isComplete = device.status === "complete";
  const isActive =
    device.status === "transferring" ||
    device.status === "connecting" ||
    device.status === "flushing";
  const isError = device.status === "error";
  const isWarn = device.status === "attention";

  const pct = isComplete ? 100 : Math.min(100, Math.max(0, device.progress_pct));
  const statusText = isComplete
    ? "Verified"
    : isActive
      ? `${Math.round(pct)}%`
      : isError
        ? "Fault"
        : isWarn
          ? "Check"
          : device.connected
            ? "Ready"
            : "Idle";

  const subText =
    isActive && device.bytes_total > 0
      ? `${formatBytes(device.bytes_done)} / ${formatBytes(device.bytes_total)} · ${device.speed_mbps.toFixed(1)} MB/s`
      : device.detail || device.current_file || (device.connected ? "Connected" : "Waiting for link");

  return (
    <div
      className={`flex min-h-[72px] flex-1 flex-col justify-center gap-3 py-3.5 ${
        showDivider ? "border-b border-hig-sep-hairline" : ""
      }`}
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          {isComplete ? (
            <CircleCheck className="h-5 w-5 shrink-0 text-hig-ok" />
          ) : isActive ? (
            <Download className="h-5 w-5 shrink-0 text-hig-active" />
          ) : isError ? (
            <CircleAlert className="h-5 w-5 shrink-0 text-hig-err" />
          ) : isWarn ? (
            <AlertTriangle className="h-5 w-5 shrink-0 text-hig-warn" />
          ) : (
            <CircleCheck className="h-5 w-5 shrink-0 text-hig-ink-disabled" />
          )}
          <span className="shrink-0 text-[17px] font-semibold text-hig-ink-primary">
            {device.name}
          </span>
          <span
            className={`truncate text-[14px] ${
              isActive
                ? "font-mono text-hig-active-text hig-tabular"
                : "text-hig-ink-tertiary"
            }`}
          >
            {subText}
          </span>
        </div>

        <span
          className={`min-w-[74px] shrink-0 text-right font-mono text-[15px] font-bold hig-tabular ${
            isComplete
              ? "text-hig-ok-text"
              : isActive
                ? "text-hig-active"
                : isError
                  ? "text-hig-err-text"
                  : isWarn
                    ? "text-hig-warn-text"
                    : "text-hig-ink-tertiary"
          }`}
        >
          {statusText}
        </span>
      </div>

      <SpringProgressTrack
        pct={pct}
        colorClass={
          isComplete
            ? "bg-hig-ok"
            : isActive
              ? "bg-hig-active"
              : isError
                ? "bg-hig-alert"
                : isWarn
                  ? "bg-hig-alert"
                  : "bg-track"
        }
      />
    </div>
  );
}

function DebriefTile({ device }: { device: DebriefDeviceState }) {
  const isReady = device.ready_to_unplug || device.status === "ready";
  const isSyncing = device.status === "syncing";
  const isError = device.status === "error";
  const freeGb =
    device.disk_free_bytes != null
      ? `${(device.disk_free_bytes / (1024 * 1024 * 1024)).toFixed(0)} GB free`
      : null;

  if (isReady) {
    return (
      <div className="hig-verdict-ok flex min-h-[132px] flex-1 flex-col justify-between rounded-hig-tile px-6 py-5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="text-[17px] font-bold text-hig-ok-ink">{device.label}</span>
            {freeGb && (
              <span className="rounded-full bg-[rgba(0,0,0,0.12)] px-2 py-0.5 font-mono text-[11px] font-semibold text-hig-ok-ink/85 hig-tabular">
                {freeGb}
              </span>
            )}
          </div>
          <span className="inline-flex items-center gap-1.5 rounded-full bg-[rgba(0,0,0,0.16)] px-2.5 py-1 font-mono text-[13px] font-bold text-hig-ok-ink hig-tabular">
            <span className="hig-lamp" data-state="safe" aria-hidden />
            <span>{device.synced_display_name ? formatMatchDisplayLabel(device.synced_display_name) : "Match"} ready</span>
          </span>
        </div>

        <div className="flex items-center gap-3">
          <Tablet className="h-7 w-7 shrink-0 text-hig-ok-ink" />
          <span className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ok-ink">
            Grab tablet
          </span>
        </div>

        <p className="text-[15px] font-medium text-hig-ok-ink/90">
          {device.detail || "Field video and robot logs synced."}
        </p>
      </div>
    );
  }

  if (isSyncing) {
    return (
      <div className="hig-verdict-active flex min-h-[132px] flex-1 flex-col justify-between rounded-hig-tile px-6 py-5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <Tablet className="h-[22px] w-[22px] shrink-0 text-hig-active" />
            <span className="text-[18px] font-bold text-hig-ink-primary">{device.label}</span>
            {freeGb && (
              <span className="rounded-full bg-hig-control px-2 py-0.5 font-mono text-[11px] font-semibold text-hig-ink-tertiary hig-tabular">
                {freeGb}
              </span>
            )}
          </div>
          <span className="flex items-center gap-2.5">
            <span className="hig-lamp hig-lamp-lg" data-state="hold" aria-hidden />
            <span className="min-w-[68px] text-right font-mono text-[28px] font-bold leading-none text-hig-active hig-tabular">
              {Math.round(device.progress_pct)}%
            </span>
          </span>
        </div>

        <p className="text-[15px] font-medium text-hig-active-text">
          {device.detail || "Syncing match bundle to tablet…"}
        </p>

        <SpringProgressTrack
          pct={device.progress_pct}
          colorClass="bg-hig-active"
          heightClass="h-2.5"
        />
      </div>
    );
  }

  return (
    <div
      className={`flex min-h-[132px] flex-1 flex-col justify-between rounded-hig-tile px-6 py-5 ${
        isError ? "hig-verdict-err" : "bg-hig-inset"
      }`}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <Tablet
            className={`h-[22px] w-[22px] shrink-0 ${
              isError ? "text-hig-err" : "text-hig-ink-disabled"
            }`}
          />
          <span className="text-[18px] font-bold text-hig-ink-primary">{device.label}</span>
          {freeGb && (
            <span className="rounded-full bg-hig-control px-2 py-0.5 font-mono text-[11px] font-semibold text-hig-ink-tertiary hig-tabular">
              {freeGb}
            </span>
          )}
        </div>
        <span
          className={`rounded-full px-2.5 py-1 font-mono text-[12px] font-bold uppercase ${
            isError
              ? "bg-hig-alert text-hig-ink-primary"
              : "bg-hig-control text-hig-ink-secondary"
          }`}
        >
          {isError && <span className="hig-lamp mr-1.5 align-[-1px]" data-state="error" aria-hidden />}
          {isError ? "Fault" : device.connected ? "Docked" : "Unplugged"}
        </span>
      </div>
      <p className="text-[15px] text-hig-ink-secondary">
        {device.detail ||
          (device.connected
            ? "Docked · Waiting for match video."
            : "Connect via USB-C Ethernet to auto-sync latest match.")}
      </p>
    </div>
  );
}

export const LiveView = memo(function LiveView({
  status,
  onOpenMatchKeypad,
  onOpenBrowseLogs,
  onOpenPickMedia,
  onOpenStagedTriage,
  onMoveArrival,
  onQuickAssignArrival,
  onDismissArrival,
}: LiveViewProps) {
  const robotDevices = status?.robot_devices ?? [];
  const activeDevice =
    robotDevices.find((d) => d.status === "transferring" || d.status === "flushing") ?? null;
  const verifiedCount = robotDevices.filter((d) => d.status === "complete").length;
  const totalChannels = Math.max(robotDevices.length, 1);

  const robotSafe = Boolean(status?.robot_safe_to_power_off);
  const robotError = status?.robot_card_status === "error";
  const robotTransferring =
    !robotSafe && (status?.robot_card_status === "transferring" || Boolean(activeDevice));

  // Aggregate percentage across channels or active channel progress
  const aggregatePct = robotSafe
    ? 100
    : activeDevice
      ? Math.round(activeDevice.progress_pct)
      : robotDevices.length > 0
        ? Math.round(
            robotDevices.reduce(
              (acc, d) => acc + (d.status === "complete" ? 100 : d.progress_pct),
              0
            ) / robotDevices.length
          )
        : 0;

  const throughputText = activeDevice
    ? `${activeDevice.speed_mbps.toFixed(1)} MB/s${
        activeDevice.eta_seconds !== null
          ? ` · ~${Math.max(1, Math.round(activeDevice.eta_seconds))}s left`
          : ""
      }`
    : robotSafe
      ? "All logs verified on cart"
      : "Waiting for robot Ethernet";

  const powerDetail = activeDevice
    ? `Pulling ${activeDevice.name} ${activeDevice.id === "roborio" || activeDevice.name.toLowerCase().includes("roborio") ? "logs" : "footage"} — ${formatBytes(activeDevice.bytes_done)} of ${formatBytes(activeDevice.bytes_total)} verified`
    : robotSafe
      ? "WPILib, CTRE .hoot, and Limelight clips verified on cart NVMe."
      : robotError
        ? "One or more robot channels failed verification. Check cable or browse logs."
        : "Plug robot Ethernet into Cart Hub to pull match logs automatically.";

  const mediaSafe = Boolean(status?.media_safe_to_unplug);
  const mediaDevice = status?.media_device;
  const mediaTransferring = status?.media_card_status === "transferring";
  const mediaError = status?.media_card_status === "error";

  const debriefDevices = [...(status?.debrief_devices ?? [])].sort(
    (a, b) => Number(Boolean(b.connected)) - Number(Boolean(a.connected))
  );
  const connectedDebriefCount = debriefDevices.filter((d) => d.connected).length;
  const readyDebriefCount = debriefDevices.filter(
    (d) => d.connected && (d.ready_to_unplug || d.status === "ready")
  ).length;
  const syncingDebriefCount = debriefDevices.filter(
    (d) => d.connected && d.status === "syncing"
  ).length;
  const errorDebriefCount = debriefDevices.filter(
    (d) => d.connected && d.status === "error"
  ).length;
  const debriefBase =
    connectedDebriefCount === 0
      ? "No tablets docked"
      : [
          `${readyDebriefCount} ready`,
          `${syncingDebriefCount} syncing`,
          ...(errorDebriefCount > 0 ? [`${errorDebriefCount} fault`] : []),
        ].join(" · ");
  const convertingLabel = status?.ffmpeg_active_file
    ? (status.ffmpeg_pending_count ?? 0) > 0
      ? `Converting (${(status.ffmpeg_pending_count ?? 0) + 1} queued)`
      : "Converting video…"
    : null;
  const debriefSummary = convertingLabel
    ? connectedDebriefCount === 0
      ? convertingLabel
      : `${debriefBase} · ${convertingLabel}`
    : debriefBase;

  const activeMatchSet = status?.session.mode === "active";
  const matchLabel = activeMatchSet
    ? status?.session.display_name
      ? formatMatchDisplayLabel(status.session.display_name)
      : "UNSET"
    : "SET MATCH";
  const latestArrival = status?.recent_arrivals?.[0] ?? null;
  const stagedRuns = status?.staged_runs ?? [];
  const stagedFileCount = status?.staged_file_count ?? 0;

  return (
    <div className="flex min-h-full w-full flex-col gap-4 p-4 xl:p-6">
      {stagedRuns.length > 0 && onOpenStagedTriage && (
        <div
          data-testid="staged-triage-banner"
          className="flex shrink-0 items-center justify-between gap-4 rounded-hig-card border border-hig-warn-border bg-hig-warn-surface px-5 py-3"
        >
          <div className="flex min-w-0 items-center gap-3">
            <AlertTriangle className="h-5 w-5 shrink-0 text-hig-warn" />
            <div className="min-w-0">
              <div className="truncate text-[15px] font-bold text-hig-ink-primary">
                {stagedRuns.length} run{stagedRuns.length === 1 ? "" : "s"} ({stagedFileCount} file
                {stagedFileCount === 1 ? "" : "s"}) ready to sort —{" "}
                {robotSafe
                  ? "Robot safe to power off"
                  : robotError
                    ? "Channel error — verify before powering off"
                    : "Transfers still in progress — do not power off yet"}
              </div>
              <div className="truncate text-[13px] text-hig-ink-secondary">
                {stagedRuns[0]?.reason || "Assign staged runs to matches"}
              </div>
            </div>
          </div>
          <PressableButton
            onClick={onOpenStagedTriage}
            data-testid="open-staged-triage-btn"
            className="hig-btn-primary h-12 min-h-[48px] shrink-0 rounded-hig-control px-5 text-[14px]"
          >
            Sort Now
          </PressableButton>
        </div>
      )}

      {latestArrival && (
        <div
          data-testid="live-arrival-banner"
          className={`flex shrink-0 items-center justify-between gap-4 rounded-hig-card border px-5 py-3 ${
            latestArrival.sort_confidence === "needs_review"
              ? "border-hig-warn-border bg-hig-warn-surface"
              : "border-hig-sep-hairline hig-glass"
          }`}
        >
          <div className="flex min-w-0 items-center gap-3">
            <span
              className={`inline-flex shrink-0 items-center rounded-full border px-2.5 py-1 text-[12px] font-bold ${
                latestArrival.sort_confidence === "needs_review"
                  ? "border-hig-warn-border bg-hig-inset text-hig-warn-text"
                  : latestArrival.sort_confidence === "auto"
                    ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                    : "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
              }`}
            >
              {latestArrival.sort_confidence === "needs_review"
                ? "Needs Review"
                : latestArrival.sort_confidence === "auto"
                  ? "Auto-matched"
                  : "Verified"}
            </span>
            <div className="min-w-0">
              <div className="truncate text-[15px] font-semibold text-hig-ink-primary">
                {latestArrival.filename} →{" "}
                <span className="font-mono text-hig-brand">
                  {formatMatchDisplayLabel(latestArrival.bundle_display_name)}
                </span>
              </div>
              <div className="truncate text-[12px] text-hig-ink-secondary">
                {latestArrival.sort_reason || "Sorted"}
                {latestArrival.captured_at ? ` · Filmed ${formatTime(latestArrival.captured_at)}` : ""}
              </div>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            {latestArrival.suggested_match_label &&
              latestArrival.sort_confidence !== "verified" &&
              onQuickAssignArrival && (
                <PressableButton
                  onClick={() => onQuickAssignArrival(latestArrival)}
                  className="hig-btn-primary h-12 min-h-[48px] rounded-hig-control px-4 text-[14px]"
                >
                  Move to Active ({formatMatchDisplayLabel(latestArrival.suggested_match_label)})
                </PressableButton>
              )}
            {onMoveArrival && (
              <PressableButton
                onClick={() => onMoveArrival(latestArrival)}
                data-testid="arrival-move-btn"
                className="h-12 min-h-[48px] rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                Move
              </PressableButton>
            )}
            {onDismissArrival && (
              <PressableButton
                onClick={() => onDismissArrival(latestArrival.id)}
                className="h-12 min-h-[48px] rounded-hig-control bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-secondary hig-hover-surface"
              >
                OK
              </PressableButton>
            )}
          </div>
        </div>
      )}

      <div className="flex min-h-0 flex-1 gap-4 xl:gap-6">
      {/* Left Column: Match & Robot Verdict + Robot & Limelights (688px proportion) */}
      <div className="flex w-[54%] min-w-[440px] flex-col gap-5 xl:w-[56%] xl:min-w-[540px]">
        {/* Match & Power Verdict Hero Card */}
        <section
          aria-label="Active match and robot power verdict"
          className="flex shrink-0 flex-col gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
        >
          {/* Header Row: Switch Match Control + Locked-Width Telemetry Readout */}
          <div className="flex items-center justify-between gap-2.5 px-2 py-2 xl:gap-4 xl:px-3">
            <PressableButton
              onClick={onOpenMatchKeypad}
              data-testid="switch-match-btn"
              aria-label={
                activeMatchSet
                  ? `Switch active match ${matchLabel}${(status?.session.replay_number ?? 0) > 0 ? ` R${status?.session.replay_number}` : ""}${status?.session.source === "ds_fms" ? " from DS FMS" : ""}`
                  : "Set active match"
              }
              className="flex h-[68px] min-w-0 items-center gap-2 rounded-hig-control bg-hig-surface-raised pl-3 pr-3 hig-hover-surface hig-cap-red xl:gap-4 xl:pl-[22px] xl:pr-5"
            >
              <span className="flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <span className="min-w-[72px] text-left font-mono text-[28px] font-bold leading-none tracking-[-0.03em] text-red-text hig-tabular xl:text-[36px]">
                  {matchLabel}
                </span>
                {activeMatchSet && (status?.session.replay_number ?? 0) > 0 && (
                  <span
                    data-testid="active-match-replay-pill"
                    className="inline-flex items-center rounded-full border border-hig-sep-strong bg-hig-control px-2 py-0.5 font-mono text-[12px] font-bold leading-none text-hig-ink-primary hig-tabular"
                  >
                    R{status?.session.replay_number}
                  </span>
                )}
              </span>
              <span className="flex min-w-0 flex-col text-left">
                <span className="hig-eyebrow truncate leading-tight tracking-[0.06em]! xl:tracking-[0.1em]!">
                  {activeMatchSet
                    ? status?.session.source === "ds_fms"
                      ? `DS FMS · ${status?.session.season_year ?? new Date().getFullYear()}_${status?.event_code ?? "TEST"}`
                      : `Active match · ${status?.session.season_year ?? new Date().getFullYear()}_${status?.event_code ?? "TEST"}`
                    : "No active match set"}
                </span>
                <span className="truncate text-[15px] font-semibold leading-tight text-hig-brand">
                  {activeMatchSet ? "Switch match" : "Set match"}
                </span>
              </span>
              <Pencil className="h-[18px] w-[18px] shrink-0 text-hig-ink-secondary" />
            </PressableButton>

            <div className="flex min-w-[140px] shrink-0 flex-col items-end gap-1 xl:min-w-[200px]">
              <span
                className={`font-mono text-[36px] font-bold leading-none tracking-[-0.03em] hig-tabular xl:text-[48px] ${
                  robotSafe
                    ? "text-hig-ok"
                    : robotError
                      ? "text-hig-err"
                      : robotTransferring
                        ? "text-hig-active"
                        : "text-hig-ink-tertiary"
                }`}
              >
                {aggregatePct}%
              </span>
              <span
                className={`text-right font-mono text-[13px] font-medium leading-tight hig-tabular xl:text-[14px] ${
                  robotSafe
                    ? "text-hig-ok-text"
                    : robotError
                      ? "text-hig-err-text"
                      : robotTransferring
                        ? "text-hig-active-text"
                        : "text-hig-ink-tertiary"
                }`}
              >
                {throughputText}
              </span>
            </div>
          </div>

          {/* Concentric 12px Robot Power Verdict Plane */}
          <div
            className={`flex flex-col gap-3.5 rounded-hig-tile px-6 py-5 ${
              robotSafe
                ? "hig-verdict-ok"
                : robotError
                  ? "hig-verdict-err"
                  : robotTransferring
                    ? "hig-verdict-active"
                    : "border border-hig-sep-hairline bg-hig-inset"
            }`}
          >
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-3">
                {robotSafe ? (
                  <CircleCheck className="h-7 w-7 shrink-0 text-hig-ok-ink" />
                ) : robotError ? (
                  <CircleAlert className="h-7 w-7 shrink-0 text-hig-err" />
                ) : (
                  <Download
                    className={`h-7 w-7 shrink-0 ${
                      robotTransferring ? "text-hig-active" : "text-hig-ink-tertiary"
                    }`}
                  />
                )}
                <h2
                  className={`text-[28px] font-bold leading-tight tracking-[-0.02em] ${
                    robotSafe ? "font-bold text-hig-ok-ink" : "text-hig-ink-primary"
                  }`}
                >
                  {robotSafe
                    ? "Safe to power off robot"
                    : robotError
                      ? "Check robot offload"
                      : robotTransferring
                        ? "Hold robot power"
                        : "Ready for robot offload"}
                </h2>
              </div>

              <span
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-3 py-1.5 font-mono text-[12px] font-bold tracking-[0.05em] hig-tabular ${
                  robotSafe
                    ? "bg-[rgba(0,0,0,0.16)] text-hig-ok-ink"
                    : robotError
                      ? "bg-hig-alert text-hig-ink-primary"
                      : robotTransferring
                        ? "bg-hig-active text-hig-ink-inverse"
                        : "bg-hig-control text-hig-ink-secondary"
                }`}
              >
                {(robotSafe || robotError || robotTransferring) && (
                  <span
                    className="hig-lamp"
                    data-state={robotSafe ? "safe" : robotError ? "error" : "hold"}
                    aria-hidden
                  />
                )}
                <span>
                  {robotSafe
                    ? "VERIFIED"
                    : robotError
                      ? "FAULT"
                      : robotTransferring
                        ? "OFFLOADING"
                        : "STANDBY"}
                </span>
              </span>
            </div>

            <p
              className={`text-[16px] font-medium ${
                robotSafe
                  ? "text-hig-ok-ink/90"
                  : robotError
                    ? "text-hig-err-text"
                    : robotTransferring
                      ? "text-hig-active-text"
                      : "text-hig-ink-secondary"
              }`}
            >
              {powerDetail}
            </p>

            <SpringProgressTrack
              pct={aggregatePct}
              colorClass={
                robotSafe
                  ? "bg-ink"
                  : robotError
                    ? "bg-hig-alert"
                    : robotTransferring
                      ? "bg-hig-active"
                      : "bg-track"
              }
              trackClass={robotSafe ? "bg-[rgba(0,0,0,0.16)]" : "bg-track"}
              heightClass="h-3"
            />
          </div>
        </section>

        {/* Robot & Limelights Breakdown Card */}
        <section
          aria-label="Robot and Limelight channels"
          className="flex min-h-[240px] flex-1 flex-col justify-between overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass px-6 pt-6 pb-4 xl:min-h-[320px]"
        >
          <div className="flex min-h-0 flex-col gap-2">
            <div className="flex items-center justify-between pb-2">
              <h2 className="text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
                Robot &amp; Limelights
              </h2>
              <span
                className={`inline-flex items-center rounded-full border px-3 py-[5px] font-mono text-[13px] font-semibold hig-tabular ${
                  verifiedCount === totalChannels && robotDevices.length > 0
                    ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                    : "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                }`}
              >
                {verifiedCount} of {robotDevices.length} verified
              </span>
            </div>

            <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
              {robotDevices.length > 0 ? (
                robotDevices.map((dev, idx) => (
                  <ChannelRow
                    key={dev.id}
                    device={dev}
                    showDivider={idx < robotDevices.length - 1}
                  />
                ))
              ) : (
                <div className="flex flex-1 items-center justify-center rounded-hig-tile bg-hig-inset p-6 text-[15px] text-hig-ink-secondary">
                  Waiting for roboRIO and Limelight telemetry channels…
                </div>
              )}
            </div>
          </div>

          <PressableButton
            onClick={onOpenBrowseLogs}
            data-testid="browse-roborio-logs"
            className="mt-2 flex h-[52px] w-full shrink-0 items-center justify-between rounded-hig-control bg-hig-surface-raised px-5 hig-hover-surface"
          >
            <span className="flex items-center gap-2.5 text-[16px] font-semibold text-hig-ink-primary">
              <FolderOpen className="h-5 w-5 text-hig-ink-secondary" />
              <span>Browse roboRIO logs</span>
            </span>
            <ChevronRight className="h-5 w-5 text-hig-ink-tertiary" />
          </PressableButton>
        </section>
      </div>

      {/* Right Column: Field Video + Debrief Tablets (~44% / 520px proportion) */}
      <div className="flex min-w-0 flex-1 flex-col gap-5">
        {/* Field Video Card */}
        <section
          aria-label="Field video handoff"
          className="flex shrink-0 flex-col gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
        >
          <div
            className={`flex flex-col gap-2.5 rounded-hig-tile px-6 py-5 ${
              mediaSafe
                ? "hig-verdict-ok"
                : mediaError
                  ? "hig-verdict-err"
                  : mediaTransferring
                    ? "hig-verdict-active"
                    : "border border-hig-sep-hairline bg-hig-inset"
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <span
                className={`text-[15px] font-bold ${
                  mediaSafe ? "text-hig-ok-ink" : "text-hig-ink-secondary"
                }`}
              >
                Field video
              </span>
              <span
                className={`inline-flex items-center rounded-full px-2.5 py-1 font-mono text-[13px] font-bold hig-tabular ${
                  mediaSafe
                    ? "bg-[rgba(0,0,0,0.16)] text-hig-ok-ink"
                    : mediaError
                      ? "bg-hig-alert text-hig-ink-primary"
                      : mediaTransferring
                        ? "bg-hig-active text-hig-ink-inverse"
                        : "bg-hig-control text-hig-ink-secondary"
                }`}
              >
                {(mediaSafe || mediaError || mediaTransferring) && (
                  <span
                    className="hig-lamp mr-1.5"
                    data-state={mediaSafe ? "safe" : mediaError ? "error" : "hold"}
                    aria-hidden
                  />
                )}
                {mediaSafe
                  ? `${formatBytes(mediaDevice?.bytes_total || mediaDevice?.bytes_done || 0)} verified`
                  : mediaError
                    ? "Fault"
                    : mediaTransferring
                      ? `${Math.round(mediaDevice?.progress_pct ?? 0)}% copying`
                      : "Awaiting tablet"}
              </span>
            </div>

            <div className="flex items-center gap-3">
              {mediaSafe ? (
                <CircleCheck className="h-[30px] w-[30px] shrink-0 text-hig-ok-ink" />
              ) : mediaError ? (
                <CircleAlert className="h-[30px] w-[30px] shrink-0 text-hig-err" />
              ) : (
                <Download
                  className={`h-7 w-7 shrink-0 ${
                    mediaTransferring ? "text-hig-active" : "text-hig-ink-tertiary"
                  }`}
                />
              )}
              <h2
                className={`text-[28px] font-bold leading-tight tracking-[-0.02em] ${
                  mediaSafe ? "text-hig-ok-ink" : "text-hig-ink-primary"
                }`}
              >
                {mediaSafe
                  ? "Unplug media tablet"
                  : mediaTransferring
                    ? "Hold media tablet"
                    : mediaError
                      ? "Media copy fault"
                      : "Connect media tablet"}
              </h2>
            </div>

            <p
              className={`text-[15px] font-medium ${
                mediaSafe
                  ? "text-hig-ok-ink/90"
                  : mediaTransferring
                    ? "text-hig-active-text"
                    : mediaError
                      ? "text-hig-err-text"
                      : "text-hig-ink-tertiary"
              }`}
            >
              {mediaSafe
                ? mediaDevice?.detail || "Android tablet clip saved to cart storage."
                : mediaDevice?.detail ||
                  "Plug in Android tablet (ADB), SD card, or USB-C drive to auto-copy."}
            </p>

            {mediaTransferring && mediaDevice && (
              <div className="pt-1">
                <SpringProgressTrack
                  pct={mediaDevice.progress_pct}
                  colorClass="bg-hig-active"
                />
              </div>
            )}
          </div>

          <PressableButton
            onClick={onOpenPickMedia}
            data-testid="import-video-manual"
            className="flex h-[52px] w-full items-center justify-between rounded-hig-tile bg-hig-surface-raised px-5 hig-hover-surface"
          >
            <span className="flex items-center gap-2.5 text-[16px] font-semibold text-hig-ink-primary">
              <Upload className="h-5 w-5 text-hig-ink-secondary" />
              <span>Import video manually</span>
            </span>
            <ChevronRight className="h-5 w-5 text-hig-ink-tertiary" />
          </PressableButton>
        </section>

        {/* Debrief Tablets Card */}
        <section
          aria-label="Debrief tablets"
          className="flex min-h-[240px] flex-1 flex-col gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3 xl:min-h-[320px]"
        >
          <div className="flex items-center justify-between gap-2 px-3 pt-2 pb-1">
            <h2 className="shrink-0 text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
              Debrief tablets
            </h2>
            <span
              className={`min-w-0 truncate font-mono text-[14px] font-semibold hig-tabular ${
                errorDebriefCount > 0
                  ? "text-hig-err-text"
                  : readyDebriefCount > 0
                    ? "text-hig-ok-text"
                    : "text-hig-ink-tertiary"
              }`}
            >
              {debriefSummary}
            </span>
          </div>

          <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
            {debriefDevices.length > 0 ? (
              debriefDevices.map((dev) => (
                <DebriefTile key={dev.device_id} device={dev} />
              ))
            ) : (
              <div className="flex flex-1 flex-col items-center justify-center gap-2 rounded-hig-tile bg-hig-inset p-6 text-center">
                <Tablet className="h-8 w-8 text-hig-ink-disabled" />
                <div className="text-[16px] font-semibold text-hig-ink-primary">
                  Dock debrief tablets to sync
                </div>
                <p className="max-w-xs text-[14px] text-hig-ink-tertiary">
                  Connect debrief tablets via USB-C Ethernet + PD for instant match review.
                </p>
              </div>
            )}
          </div>
        </section>
      </div>
      </div>
    </div>
  );
});
