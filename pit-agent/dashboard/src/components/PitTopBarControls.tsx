import type { ReactNode } from "react";
import {
  AlertTriangle,
  ArrowUpCircle,
  Check,
  CloudUpload,
  Cpu,
  Download,
  Film,
  Laptop,
  Minus,
  Network,
  RefreshCw,
  Timer,
  X,
} from "lucide-react";
import { APPLE_SPRINGS, PressableButton, useSpringValue } from "../motion/spring";
import type { PitUpdateSnapshot } from "../types";
import { UsbGlyph } from "./UsbGlyph";

export type PitCartVisualState = "online" | "syncing" | "waiting" | "disabled";
export type PitShuttleVisualState = "safe_to_remove" | "syncing" | "missing" | "disabled";
export type PitFfmpegVisualState = "ready" | "transcoding" | "missing" | "disabled";
export type PitDriveVisualState = "synced" | "uploading" | "attention" | "disabled";
export type PitUpdateVisualState = "up_to_date" | "available" | "busy" | "error";

interface PitCartLinkButtonProps {
  state: PitCartVisualState;
  count?: number;
  onClick?: () => void;
}

export function PitCartLinkButton({
  state,
  count = 2,
  onClick,
}: PitCartLinkButtonProps) {
  const styles: Record<
    PitCartVisualState,
    { frame: string; icon: string; badgeBg: string; badgeInk: string; badge: ReactNode; label: string }
  > = {
    online: {
      frame: "border-[1.5px] border-hig-ok-border bg-hig-surface-raised shadow-hig-control",
      icon: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badge: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Cart Ethernet link online",
    },
    syncing: {
      frame: "border-[1.5px] border-hig-active-border bg-hig-active-surface shadow-hig-control",
      icon: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badge: String(Math.max(1, count)),
      label: `Cart Ethernet syncing ${count} bundles`,
    },
    waiting: {
      frame: "border-[1.5px] border-hig-warn-border bg-hig-warn-surface shadow-hig-control",
      icon: "text-hig-warn",
      badgeBg: "bg-hig-warn",
      badgeInk: "text-hig-ink-inverse",
      badge: <Timer className="h-[11px] w-[11px]" strokeWidth={2.8} />,
      label: "Waiting for Cart Ethernet connection",
    },
    disabled: {
      frame: "border-[1.5px] border-dashed border-hig-sep-subtle bg-hig-inset",
      icon: "text-hig-ink-disabled",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badge: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "Cart Ethernet disabled",
    },
  };
  const s = styles[state];

  return (
    <PressableButton
      onClick={onClick}
      disabled={state === "disabled"}
      aria-label={s.label}
      data-testid={`pit-cart-${state}`}
      className={`relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
    >
      <Network
        className={`h-[22px] w-[22px] -translate-x-0.5 ${
          state === "syncing" ? "-translate-y-0.5" : "translate-y-0.5"
        } ${s.icon}`}
      />
      {state === "syncing" && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute bottom-[5px] left-[8px] h-[3px] w-[44px] overflow-hidden rounded-full bg-hig-inset"
        >
          <span className="block h-full w-[64%] rounded-full bg-hig-active" />
        </span>
      )}
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badge}
      </span>
    </PressableButton>
  );
}

interface PitShuttleButtonProps {
  state: PitShuttleVisualState;
  remainingCount?: number;
  onClick?: () => void;
}

export function PitShuttleButton({
  state,
  remainingCount = 3,
  onClick,
}: PitShuttleButtonProps) {
  const styles: Record<
    PitShuttleVisualState,
    { frame: string; glyph: string; badgeBg: string; badgeInk: string; badge: ReactNode; label: string }
  > = {
    safe_to_remove: {
      frame: "border-[1.5px] border-hig-ok-border bg-hig-ok-surface shadow-hig-control",
      glyph: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badge: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "USB shuttle safe to remove",
    },
    syncing: {
      frame: "border-[1.5px] border-hig-active-border bg-hig-active-surface shadow-hig-control",
      glyph: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badge: String(Math.max(1, remainingCount)),
      label: `Copying ${remainingCount} bundles from USB shuttle`,
    },
    missing: {
      frame: "border-[1.5px] border-hig-err-border bg-hig-err-surface shadow-hig-control",
      glyph: "text-hig-err",
      badgeBg: "bg-hig-err",
      badgeInk: "text-hig-ink-primary",
      badge: <X className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Shuttle SSD fault or missing",
    },
    disabled: {
      frame: "border-[1.5px] border-dashed border-hig-sep-subtle bg-hig-inset",
      glyph: "text-hig-ink-disabled opacity-65",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badge: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "No USB shuttle inserted",
    },
  };
  const s = styles[state];

  return (
    <PressableButton
      onClick={onClick}
      disabled={state === "disabled"}
      aria-label={s.label}
      data-testid={`pit-shuttle-${state}`}
      className={`relative h-[52px] w-[72px] shrink-0 rounded-hig-control ${s.frame}`}
    >
      <span
        className={`pointer-events-none absolute left-[13px] ${
          state === "syncing" ? "top-[12px]" : "top-[14px]"
        }`}
      >
        <UsbGlyph colorClass={s.glyph} showSlash={state === "missing"} />
      </span>
      {state === "syncing" && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute bottom-[5px] left-[10px] h-[3px] w-[52px] overflow-hidden rounded-full bg-hig-inset"
        >
          <span className="block h-full w-[66%] rounded-full bg-hig-active" />
        </span>
      )}
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badge}
      </span>
    </PressableButton>
  );
}

interface PitFfmpegButtonProps {
  state: PitFfmpegVisualState;
  queuedCount?: number;
  onClick?: () => void;
}

export function PitFfmpegButton({
  state,
  queuedCount = 1,
  onClick,
}: PitFfmpegButtonProps) {
  const styles: Record<
    PitFfmpegVisualState,
    { frame: string; icon: string; badgeBg: string; badgeInk: string; badge: ReactNode; label: string }
  > = {
    ready: {
      frame: "border-[1.5px] border-hig-ok-border bg-hig-surface-raised shadow-hig-control",
      icon: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badge: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "FFmpeg transcoder ready",
    },
    transcoding: {
      frame: "border-[1.5px] border-hig-active-border bg-hig-active-surface shadow-hig-control",
      icon: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badge: String(Math.max(1, queuedCount)),
      label: `FFmpeg converting (${queuedCount} queued)`,
    },
    missing: {
      frame: "border-[1.5px] border-hig-warn-border bg-hig-warn-surface shadow-hig-control",
      icon: "text-hig-warn",
      badgeBg: "bg-hig-warn",
      badgeInk: "text-hig-ink-inverse",
      badge: <AlertTriangle className="h-[11px] w-[11px]" strokeWidth={2.8} />,
      label: "FFmpeg binary not installed",
    },
    disabled: {
      frame: "border-[1.5px] border-dashed border-hig-sep-subtle bg-hig-inset",
      icon: "text-hig-ink-disabled",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badge: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "FFmpeg transcoder idle",
    },
  };
  const s = styles[state];

  return (
    <PressableButton
      onClick={onClick}
      disabled={state === "disabled"}
      aria-label={s.label}
      data-testid={`pit-ffmpeg-${state}`}
      className={`relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
    >
      <Film
        className={`h-[22px] w-[22px] -translate-x-0.5 ${
          state === "transcoding" ? "-translate-y-0.5" : "translate-y-0.5"
        } ${s.icon}`}
      />
      {state === "transcoding" && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute bottom-[5px] left-[8px] h-[3px] w-[44px] overflow-hidden rounded-full bg-hig-inset"
        >
          <span className="block h-full w-[64%] rounded-full bg-hig-active" />
        </span>
      )}
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badge}
      </span>
    </PressableButton>
  );
}

interface PitDriveSyncButtonProps {
  state: PitDriveVisualState;
  pendingCount?: number;
  onClick?: () => void;
}

export function PitDriveSyncButton({
  state,
  pendingCount = 1,
  onClick,
}: PitDriveSyncButtonProps) {
  const styles: Record<
    PitDriveVisualState,
    { frame: string; icon: string; badgeBg: string; badgeInk: string; badge: ReactNode; label: string }
  > = {
    synced: {
      frame: "border-[1.5px] border-hig-ok-border bg-hig-surface-raised shadow-hig-control",
      icon: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badge: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Google Shared Drive synced",
    },
    uploading: {
      frame: "border-[1.5px] border-hig-active-border bg-hig-active-surface shadow-hig-control",
      icon: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badge: String(Math.max(1, pendingCount)),
      label: `Uploading to Google Shared Drive (${pendingCount} pending)`,
    },
    attention: {
      frame: "border-[1.5px] border-hig-err-border bg-hig-err-surface shadow-hig-control",
      icon: "text-hig-err",
      badgeBg: "bg-hig-err",
      badgeInk: "text-hig-ink-primary",
      badge: <X className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Google Drive upload fault",
    },
    disabled: {
      frame: "border-[1.5px] border-dashed border-hig-sep-subtle bg-hig-inset",
      icon: "text-hig-ink-disabled",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badge: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "Google Drive offline (no rclone)",
    },
  };
  const s = styles[state];

  return (
    <PressableButton
      onClick={onClick}
      disabled={state === "disabled"}
      aria-label={s.label}
      data-testid={`pit-drive-${state}`}
      className={`relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
    >
      <CloudUpload
        className={`h-[22px] w-[22px] -translate-x-0.5 ${
          state === "uploading" ? "-translate-y-0.5" : "translate-y-0.5"
        } ${s.icon}`}
      />
      {state === "uploading" && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute bottom-[5px] left-[8px] h-[3px] w-[44px] overflow-hidden rounded-full bg-hig-inset"
        >
          <span className="block h-full w-[70%] rounded-full bg-hig-active" />
        </span>
      )}
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badge}
      </span>
    </PressableButton>
  );
}

export function PitUpdateButton({
  state,
  count = 0,
  dismissed = false,
  onClick,
}: {
  state: PitUpdateVisualState;
  count?: number;
  dismissed?: boolean;
  onClick?: () => void;
}) {
  const showAvailableAccent = state === "available" && !dismissed && count > 0;
  const frame =
    state === "error"
      ? "border-[1.5px] border-hig-err-border bg-hig-err-surface shadow-hig-control"
      : state === "busy" || showAvailableAccent
        ? "border-[1.5px] border-hig-active-border bg-hig-active-surface shadow-hig-control"
        : "border border-hig-sep-subtle bg-hig-surface-raised shadow-hig-control hig-hover-surface";

  const iconClass =
    state === "error"
      ? "text-hig-err"
      : state === "busy" || showAvailableAccent
        ? "text-hig-active"
        : "text-hig-ink-secondary";

  const label =
    state === "busy"
      ? "Updating software"
      : state === "error"
        ? "Software update error"
        : showAvailableAccent
          ? `Software update available (${count} device${count > 1 ? "s" : ""})`
          : "Software updates";

  return (
    <PressableButton
      onClick={onClick}
      aria-label={label}
      data-testid={`pit-update-${state}`}
      className={`relative flex h-[52px] w-[56px] shrink-0 items-center justify-center rounded-hig-control ${frame}`}
    >
      {state === "busy" ? (
        <RefreshCw className={`h-[20px] w-[20px] animate-spin ${iconClass}`} />
      ) : (
        <ArrowUpCircle className={`h-[21px] w-[21px] ${iconClass}`} />
      )}
      {showAvailableAccent && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar bg-hig-active px-0.5 font-mono text-[11px] font-bold leading-none text-hig-ink-inverse hig-tabular"
        >
          {count}
        </span>
      )}
      {state === "error" && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar bg-hig-err px-0.5 font-mono text-[11px] font-bold leading-none text-hig-ink-primary"
        >
          <X className="h-[11px] w-[11px]" strokeWidth={3.2} />
        </span>
      )}
    </PressableButton>
  );
}

export type PitOverlayKind = "shuttle_safe" | "drive_uploading" | "drive_fault" | "updates";

interface PitFeedbackOverlayProps {
  kind: PitOverlayKind;
  matchCount?: number;
  activeFile?: string;
  pendingCount?: number;
  failedCount?: number;
  progressPct?: number;
  updates?: PitUpdateSnapshot | null;
  checkingUpdates?: boolean;
  onCheckUpdates?: () => void;
  onApplyPitUpdate?: () => void;
  onApplyCartUpdate?: () => void;
  onApplyAllUpdates?: () => void;
  onDismissUpdates?: () => void;
  onDismiss?: () => void;
  onRetry?: () => void;
}

export function PitFeedbackOverlay({
  kind,
  matchCount = 14,
  activeFile = "P15_field.mp4",
  pendingCount = 1,
  failedCount = 0,
  progressPct = 72,
  updates,
  checkingUpdates = false,
  onCheckUpdates,
  onApplyPitUpdate,
  onApplyCartUpdate,
  onApplyAllUpdates,
  onDismissUpdates,
  onDismiss,
  onRetry,
}: PitFeedbackOverlayProps) {
  const animatedPct = useSpringValue(
    Math.min(100, Math.max(0, progressPct)),
    APPLE_SPRINGS.meter
  );

  if (kind === "updates") {
    const busy =
      updates?.state === "downloading" ||
      updates?.state === "transferring" ||
      updates?.state === "installing" ||
      updates?.state === "restarting";
    const pitNeeds = Boolean(updates?.pit_update_available);
    const cartNeeds = Boolean(updates?.cart_update_available);
    const bothNeed = pitNeeds && cartNeeds && Boolean(updates?.cart_connected);

    return (
      <div
        role="dialog"
        aria-label="Software updates"
        className="hig-popover-top-right flex w-full flex-col gap-3.5 rounded-hig-tile border-[1.5px] border-hig-sep-subtle bg-hig-surface p-4 shadow-hig-overlay"
      >
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              Software updates
            </div>
            <div className="text-[13px] text-hig-ink-secondary hig-tabular">
              {updates?.latest_version
                ? `Latest release v${updates.latest_version}${
                    updates.latest_asset_size_mb ? ` · ${updates.latest_asset_size_mb} MB` : ""
                  }`
                : updates?.detail || "Checks GitHub Releases over Pit internet"}
            </div>
          </div>

          <PressableButton
            onClick={onCheckUpdates}
            disabled={checkingUpdates || busy}
            className="flex h-10 shrink-0 items-center gap-1.5 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${checkingUpdates ? "animate-spin" : ""}`} />
            <span>Check</span>
          </PressableButton>
        </div>

        {/* Pit Station Row */}
        <div className="flex items-center justify-between gap-3 rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-3.5 py-3">
          <div className="flex min-w-0 items-center gap-3">
            <Laptop className="h-5 w-5 shrink-0 text-hig-ink-secondary" />
            <div className="min-w-0">
              <div className="text-[14px] font-semibold text-hig-ink-primary">Pit Station</div>
              <div className="font-mono text-[12px] text-hig-ink-tertiary hig-tabular">
                v{updates?.pit_version ?? "0.0.0"}
                {pitNeeds && updates?.latest_version ? ` → v${updates.latest_version}` : " · Up to date"}
              </div>
            </div>
          </div>
          {pitNeeds ? (
            <PressableButton
              onClick={onApplyPitUpdate}
              disabled={busy}
              className="flex h-9 shrink-0 items-center gap-1.5 rounded-hig-control bg-hig-active px-3.5 text-[13px] font-bold text-hig-ink-inverse"
            >
              <Download className="h-3.5 w-3.5" />
              <span>Update Pit</span>
            </PressableButton>
          ) : (
            <span className="inline-flex items-center gap-1 rounded-full border border-hig-ok-border bg-hig-ok-surface px-2.5 py-1 font-mono text-[11px] font-bold text-hig-ok-text">
              <Check className="h-3 w-3 text-hig-ok" strokeWidth={3} />
              Current
            </span>
          )}
        </div>

        {/* Cart Hub Row */}
        <div className="flex items-center justify-between gap-3 rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-3.5 py-3">
          <div className="flex min-w-0 items-center gap-3">
            <Cpu className="h-5 w-5 shrink-0 text-hig-ink-secondary" />
            <div className="min-w-0">
              <div className="text-[14px] font-semibold text-hig-ink-primary">Cart Hub</div>
              <div className="font-mono text-[12px] text-hig-ink-tertiary hig-tabular">
                {!updates?.cart_connected
                  ? "Connect Cart Ethernet to update"
                  : `v${updates.cart_version ?? "0.0.0"}${
                      cartNeeds && updates.latest_version
                        ? ` → v${updates.latest_version}`
                        : " · Up to date"
                    }`}
              </div>
            </div>
          </div>
          {updates?.cart_connected && cartNeeds ? (
            <PressableButton
              onClick={onApplyCartUpdate}
              disabled={busy}
              className="flex h-9 shrink-0 items-center gap-1.5 rounded-hig-control bg-hig-brand px-3.5 text-[13px] font-bold text-hig-ink-inverse"
            >
              <Download className="h-3.5 w-3.5" />
              <span>Update Cart</span>
            </PressableButton>
          ) : updates?.cart_connected ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-hig-ok-border bg-hig-ok-surface px-2.5 py-1 font-mono text-[11px] font-bold text-hig-ok-text">
              <Check className="h-3 w-3 text-hig-ok" strokeWidth={3} />
              Current
            </span>
          ) : (
            <span className="rounded-full bg-hig-control px-2.5 py-1 font-mono text-[11px] font-semibold text-hig-ink-tertiary">
              Offline
            </span>
          )}
        </div>

        {(updates?.detail || updates?.error) && (
          <p
            className={`text-[12px] ${
              updates?.error ? "text-hig-err-text" : "text-hig-ink-secondary"
            }`}
          >
            {updates.error || updates.detail}
          </p>
        )}

        <div className="flex items-center justify-between gap-2 pt-0.5">
          {bothNeed ? (
            <PressableButton
              onClick={onApplyAllUpdates}
              disabled={busy}
              className="flex h-10 flex-1 items-center justify-center gap-1.5 rounded-hig-control bg-hig-brand px-4 text-[13px] font-bold text-hig-ink-inverse"
            >
              <Download className="h-4 w-4" />
              <span>Update Cart &amp; Pit</span>
            </PressableButton>
          ) : (
            <span className="text-[12px] text-hig-ink-tertiary">
              {updates?.cart_connected
                ? "Cart updates over Pit Ethernet"
                : "Pit updates directly via GitHub Releases"}
            </span>
          )}
          <PressableButton
            onClick={pitNeeds || cartNeeds ? onDismissUpdates : onDismiss}
            className="flex h-10 shrink-0 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-secondary hig-hover-surface"
          >
            {pitNeeds || cartNeeds ? "Later" : "Close"}
          </PressableButton>
        </div>
      </div>
    );
  }

  if (kind === "shuttle_safe") {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-full items-center justify-between gap-4 rounded-hig-tile border-[1.5px] border-hig-ok-border bg-hig-ok-surface px-4 py-3.5 shadow-hig-overlay"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <PitShuttleButton state="safe_to_remove" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              Safe to remove FRC_SHUTTLE
            </div>
            <div className="text-[13px] text-hig-ok-text hig-tabular">
              {matchCount} matches verified on Pit NVMe · Return to cart
            </div>
          </div>
        </div>
        <PressableButton
          onClick={onDismiss}
          className="flex h-12 shrink-0 items-center justify-center rounded-hig-control bg-hig-ok px-[18px] text-[14px] font-bold text-hig-ok-ink"
        >
          Dismiss
        </PressableButton>
      </div>
    );
  }

  if (kind === "drive_uploading") {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-full flex-col gap-3 rounded-hig-tile border-[1.5px] border-hig-active-border bg-hig-active-surface px-4 py-3.5 shadow-hig-overlay"
      >
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3.5">
            <PitDriveSyncButton state="uploading" pendingCount={pendingCount} />
            <div className="min-w-0">
              <div className="truncate text-[16px] font-bold leading-snug text-hig-ink-primary">
                Uploading {activeFile} to Shared Drive
              </div>
              <div className="text-[13px] text-hig-active-text hig-tabular">
                rclone · {pendingCount} pending · {failedCount} failed · ~12s left
              </div>
            </div>
          </div>
          <span className="shrink-0 font-mono text-[22px] font-bold text-hig-active hig-tabular">
            {Math.round(progressPct)}%
          </span>
        </div>
        <div className="h-2 w-full overflow-hidden rounded-full bg-hig-inset">
          <div
            className="h-full rounded-full bg-hig-active"
            style={{ width: `${animatedPct.toFixed(1)}%` }}
          />
        </div>
      </div>
    );
  }

  return (
    <div
      role="alert"
      className="hig-popover-top-right flex w-full items-center justify-between gap-4 rounded-hig-tile border-[1.5px] border-hig-err-border bg-hig-err-surface px-4 py-3.5 shadow-hig-overlay"
    >
      <div className="flex min-w-0 items-center gap-3.5">
        <PitDriveSyncButton state="attention" />
        <div className="min-w-0">
          <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
            Google Drive upload paused (offline)
          </div>
          <div className="text-[13px] text-hig-err-text hig-tabular">
            {Math.max(1, pendingCount + failedCount)} files queued locally · Will retry automatically
          </div>
        </div>
      </div>
      <PressableButton
        onClick={onRetry}
        className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
      >
        Retry now
      </PressableButton>
    </div>
  );
}
