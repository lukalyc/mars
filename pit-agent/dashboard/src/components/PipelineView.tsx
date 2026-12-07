import {
  AlertTriangle,
  ArrowLeft,
  ArrowUpCircle,
  Check,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CloudUpload,
  Cpu,
  Download,
  Film,
  HardDrive,
  Laptop,
  Lock,
  Network,
  RefreshCw,
} from "lucide-react";
import { SPRING_PRESETS, PressableButton, useSpringValue } from "../motion/spring";
import type { PitLiveStatus, PitUpdateSnapshot } from "../types";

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
  onApplyCartUpdate: () => void;
  onApplyAllUpdates: () => void;
  onBackToMatches: () => void;
  syncingCart?: boolean;
  scanningShuttle?: boolean;
  checkingUpdates?: boolean;
}

function SpringBar({ pct, colorClass }: { pct: number; colorClass: string }) {
  const animated = useSpringValue(
    Math.min(100, Math.max(0, pct)),
    SPRING_PRESETS.meter
  );
  return (
    <div className="h-2.5 w-full overflow-hidden rounded-full bg-hig-inset">
      <div
        className={`h-full rounded-full ${colorClass}`}
        style={{ width: `${animated.toFixed(1)}%` }}
      />
    </div>
  );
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
  onApplyCartUpdate,
  onApplyAllUpdates,
  onBackToMatches,
  syncingCart = false,
  scanningShuttle = false,
  checkingUpdates = false,
}: PipelineViewProps) {
  const cartOnline = Boolean(status?.cart_connected);
  const shuttleSafe = Boolean(status?.shuttle_safe_to_remove);
  const shuttleSyncing = Boolean(status?.shuttle_syncing);
  const ffmpegEnabled = status?.ffmpeg_enabled !== false;
  const ffmpegAvailable = Boolean(status?.ffmpeg_available);
  const ffmpegActive = Boolean(status?.ffmpeg_active_file);
  const driveFault = (status?.upload_failed_count ?? 0) > 0;
  const driveUploading = Boolean(status?.upload_active_file);
  const rcloneAvailable = Boolean(status?.rclone_available);

  return (
    <div className="flex min-h-full w-full flex-col gap-5 p-6">
      {/* Header Row */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
            Sync &amp; transcode pipeline
          </h1>
          <p className="text-[15px] text-hig-ink-secondary hig-tabular">
            Windows 11 Pit Station · 10.1.18.240 · Local archive{" "}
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
                cartOnline
                  ? "border-hig-ok-border bg-hig-ok-surface"
                  : "border-hig-sep-hairline bg-hig-inset"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <Network
                    className={`h-[22px] w-[22px] ${
                      cartOnline ? "text-hig-ok" : "text-hig-ink-tertiary"
                    }`}
                  />
                  <h2 className="text-[20px] font-bold tracking-[-0.015em] text-hig-ink-primary">
                    Cart Ethernet uplink
                  </h2>
                </div>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 font-mono text-[12px] font-bold ${
                    cartOnline
                      ? "bg-hig-ok text-hig-ok-ink"
                      : "bg-hig-control text-hig-ink-secondary"
                  }`}
                >
                  {cartOnline && <Check className="h-3 w-3" strokeWidth={3.2} />}
                  <span>{cartOnline ? "ONLINE" : "WAITING"}</span>
                </span>
              </div>

              <p
                className={`text-[15px] ${
                  cartOnline ? "text-hig-ok-text" : "text-hig-ink-secondary"
                }`}
              >
                {status?.cart_detail ||
                  "Waiting for Cart Hub on Pit Ethernet (10.1.18.250:8080)"}
              </p>
            </div>

            <div className="flex items-center gap-3">
              <input
                type="text"
                value={manualCartUrl}
                onChange={(e) => onManualCartUrlChange(e.target.value)}
                placeholder="Optional Cart URL override (default 10.1.18.250:8080)"
                aria-label="Optional Cart URL override"
                className="h-[52px] min-w-0 flex-1 rounded-hig-control border border-hig-sep-subtle bg-ink px-4 font-mono text-[13px] text-hig-ink-primary placeholder:text-hig-ink-tertiary outline-none focus:border-hig-active"
              />
              <PressableButton
                onClick={onSyncCart}
                className="flex h-[52px] shrink-0 items-center justify-center gap-2 rounded-hig-control hig-btn-secondary px-[22px] text-[15px]"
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
                shuttleSafe
                  ? "hig-verdict-ok"
                  : shuttleSyncing
                    ? "hig-verdict-active"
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
                    shuttleSafe
                      ? "bg-[rgba(0,0,0,0.16)] text-hig-ok-ink"
                      : shuttleSyncing
                        ? "bg-hig-active text-hig-ink-inverse"
                        : "bg-hig-control text-hig-ink-secondary"
                  }`}
                >
                  {(shuttleSafe || shuttleSyncing) && (
                    <span className="hig-lamp" data-state={shuttleSafe ? "safe" : "hold"} aria-hidden />
                  )}
                  {status?.shuttle_mount
                    ? `${status.shuttle_mount} · ${status.matches_total} matches`
                    : "Not inserted"}
                </span>
              </div>

              <div className="flex items-center gap-3">
                {shuttleSafe ? (
                  <CircleCheck className="h-8 w-8 shrink-0 text-hig-ok-ink" />
                ) : shuttleSyncing ? (
                  <HardDrive className="h-8 w-8 shrink-0 text-hig-active" />
                ) : (
                  <HardDrive className="h-8 w-8 shrink-0 text-hig-ink-disabled" />
                )}
                <h2
                  className={`text-[30px] font-bold leading-tight tracking-[-0.02em] ${
                    shuttleSafe ? "text-hig-ok-ink" : "text-hig-ink-primary"
                  }`}
                >
                  {shuttleSafe
                    ? "Safe to remove shuttle"
                    : shuttleSyncing
                      ? "Copying from shuttle…"
                      : "Insert FRC_SHUTTLE to import"}
                </h2>
              </div>

              <p
                className={`text-[15px] font-medium ${
                  shuttleSafe
                    ? "text-hig-ok-ink/90"
                    : shuttleSyncing
                      ? "text-hig-active-text"
                      : "text-hig-ink-tertiary"
                }`}
              >
                {status?.shuttle_detail ||
                  "Plug in detachable exFAT shuttle drive if Pit Ethernet is unavailable."}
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

        {/* Right Column: Transcode & Google Shared Drive */}
        <div className="flex flex-col gap-5">
          {/* Limelight -> MP4 Transcode Card */}
          <section
            aria-label="Limelight to MP4 transcoder"
            className="flex shrink-0 flex-col gap-3 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
          >
            <div className="flex items-center justify-between gap-2 px-3 pt-2 pb-1">
              <div className="flex items-center gap-2.5">
                <Film className="h-5 w-5 text-hig-active" />
                <h2 className="text-[20px] font-semibold tracking-[-0.015em] text-hig-ink-primary">
                  Limelight → MP4 transcode
                </h2>
              </div>
              <span
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 font-mono text-[12px] font-bold ${
                  !ffmpegEnabled || ffmpegAvailable
                    ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                    : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                }`}
              >
                {!ffmpegEnabled || ffmpegAvailable ? (
                  <Check className="h-3 w-3 text-hig-ok" strokeWidth={3.2} />
                ) : (
                  <AlertTriangle className="h-3 w-3 text-hig-warn" />
                )}
                <span>
                  {!ffmpegEnabled
                    ? "On Cart Hub"
                    : ffmpegAvailable
                      ? "FFmpeg ready"
                      : "No FFmpeg"}
                </span>
              </span>
            </div>

            <div
              className={`flex flex-col gap-3 rounded-hig-tile px-6 py-5 ${
                ffmpegActive
                  ? "hig-verdict-active border border-hig-active-border"
                  : "border border-hig-sep-hairline bg-hig-inset"
              }`}
            >
              <div className="flex items-center justify-between gap-3">
                <div className="flex min-w-0 flex-col gap-1">
                  <span className="truncate font-mono text-[16px] font-bold text-hig-ink-primary">
                    {!ffmpegEnabled
                      ? "Converted on Cart Hub"
                      : status?.ffmpeg_active_file
                        ? `${status.ffmpeg_active_file} → .mp4`
                        : "Transcode queue idle"}
                  </span>
                  <span
                    className={`text-[14px] hig-tabular ${
                      ffmpegActive ? "text-hig-active-text" : "text-hig-ink-tertiary"
                    }`}
                  >
                    {!ffmpegEnabled
                      ? "Limelight rewind clips are transcoded to .mp4 on the Cart PC for driver debrief tablets."
                      : ffmpegActive
                        ? `Converting MJPEG clip to H.264 for web playback · ${status?.ffmpeg_pending_count ?? 0} clip queued`
                        : `${status?.ffmpeg_pending_count ?? 0} clips queued for H.264 web conversion`}
                  </span>
                </div>
                {ffmpegActive && (
                  <span className="shrink-0 font-mono text-[32px] font-bold leading-none text-hig-active hig-tabular">
                    64%
                  </span>
                )}
              </div>

              <SpringBar
                pct={ffmpegActive ? 64 : 0}
                colorClass={ffmpegActive ? "bg-hig-active" : "bg-hig-control"}
              />
            </div>
          </section>

          {/* Google Shared Drive Sync Card */}
          <section
            aria-label="Google Shared Drive sync"
            className="flex min-h-[280px] flex-1 flex-col justify-between gap-4 overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
          >
            <div className="flex flex-col gap-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <CloudUpload
                    className={`h-[22px] w-[22px] ${
                      driveFault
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
                    !rcloneAvailable
                      ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                      : driveFault
                        ? "border-hig-err-border bg-hig-err-surface text-hig-err-text"
                        : driveUploading
                          ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                          : "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                  }`}
                >
                  {driveFault && <CircleAlert className="h-3.5 w-3.5 text-hig-err" />}
                  <span>
                    {!rcloneAvailable
                      ? "NO RCLONE"
                      : driveFault
                        ? "ATTENTION"
                        : driveUploading
                          ? "SYNCING · rclone"
                          : "SYNCED"}
                  </span>
                </span>
              </div>

              <div className="flex flex-col gap-2.5 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-5 py-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-mono text-[15px] font-semibold text-hig-ink-primary">
                    {status?.upload_active_file
                      ? `Uploading ${status.upload_active_file}`
                      : "All synced bundles uploaded"}
                  </span>
                  <span className="shrink-0 font-mono text-[13px] font-semibold text-hig-active-text hig-tabular">
                    {status?.upload_pending_count ?? 0} pending ·{" "}
                    {status?.upload_failed_count ?? 0} failed
                  </span>
                </div>

                <SpringBar
                  pct={driveUploading ? 72 : driveFault ? 100 : 100}
                  colorClass={
                    driveFault
                      ? "bg-hig-alert"
                      : driveUploading
                        ? "bg-hig-active"
                        : "bg-hig-ok"
                  }
                />

                {status?.upload_last_error && (
                  <p className="truncate font-mono text-[12px] text-hig-err-text">
                    {status.upload_last_error}
                  </p>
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

            <PressableButton
              onClick={onRetryUploads}
              className="flex h-[52px] w-full shrink-0 items-center justify-center gap-2.5 rounded-hig-control bg-hig-surface-raised text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
            >
              <RefreshCw className="h-[18px] w-[18px] text-hig-ink-secondary" />
              <span>Retry pending uploads</span>
            </PressableButton>
          </section>
        </div>
      </div>

      {/* Software & OTA Updates Card (Pit + Connected Cart) */}
      <section
        aria-label="Software and OTA updates"
        className="flex shrink-0 flex-col gap-4 rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-6 shadow-hig-card"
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
                  : "Pit checks GitHub Releases over internet and pushes verified updates to Cart over Ethernet"}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            {updates?.pit_update_available &&
              updates?.cart_update_available &&
              updates?.cart_connected && (
                <PressableButton
                  onClick={onApplyAllUpdates}
                  className="flex h-11 items-center gap-2 rounded-hig-control bg-hig-brand px-4 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
                >
                  <Download className="h-4 w-4" />
                  <span>Update Cart &amp; Pit</span>
                </PressableButton>
              )}
            <PressableButton
              onClick={onCheckUpdates}
              disabled={checkingUpdates}
              className="flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary shadow-hig-control hig-hover-surface"
            >
              <RefreshCw className={`h-4 w-4 ${checkingUpdates ? "animate-spin" : ""}`} />
              <span>{checkingUpdates ? "Checking…" : "Check for updates"}</span>
            </PressableButton>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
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
            {updates?.cart_connected && updates.cart_update_available ? (
              <PressableButton
                onClick={onApplyCartUpdate}
                className="flex h-10 shrink-0 items-center gap-1.5 rounded-hig-control bg-hig-brand px-4 text-[13px] font-bold text-hig-ink-inverse"
              >
                <Download className="h-3.5 w-3.5" />
                <span>Update Cart</span>
              </PressableButton>
            ) : updates?.cart_connected ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-hig-ok-border bg-hig-ok-surface px-3 py-1 font-mono text-[12px] font-bold text-hig-ok-text">
                <Check className="h-3 w-3 text-hig-ok" strokeWidth={3} />
                Up to date
              </span>
            ) : (
              <span className="rounded-full bg-hig-control px-3 py-1 font-mono text-[12px] font-semibold text-hig-ink-tertiary">
                Offline
              </span>
            )}
          </div>
        </div>

        {(updates?.detail || updates?.error) && (
          <p
            className={`font-mono text-[12px] ${
              updates.error ? "text-hig-err-text" : "text-hig-ink-secondary"
            }`}
          >
            {updates.error || updates.detail}
          </p>
        )}
      </section>
    </div>
  );
}
