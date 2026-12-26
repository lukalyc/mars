import type { ReactNode } from "react";
import {
  ArrowUpCircle,
  Check,
  CloudUpload,
  Cpu,
  Download,
  Laptop,
  Minus,
  Network,
  RefreshCw,
  Settings,
  Timer,
  X,
} from "lucide-react";
import { PressableButton } from "../motion/spring";
import type { PitUpdateSnapshot } from "../types";
import { PitUpdateSteps } from "./PitUpdateSteps";
import { UsbGlyph } from "./UsbGlyph";

export type PitCartVisualState = "online" | "syncing" | "waiting" | "disabled";
export type PitShuttleVisualState = "safe_to_remove" | "syncing" | "missing" | "disabled";
export type PitDriveVisualState = "synced" | "uploading" | "attention" | "disabled";
export type PitUpdateVisualState = "up_to_date" | "available" | "busy" | "error";

interface PitCartLinkButtonProps {
  state: PitCartVisualState;
  count?: number;
  onClick?: () => void;
}

export function PitCartLinkButton({
  state,
  count = 0,
  onClick,
}: PitCartLinkButtonProps) {
  const styles: Record<
    PitCartVisualState,
    { frame: string; icon: string; badgeBg: string; badgeInk: string; badge: ReactNode; label: string }
  > = {
    online: {
      frame: "border border-hig-ok-border bg-hig-surface-raised",
      icon: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badge: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Cart Ethernet link online",
    },
    syncing: {
      frame: "border border-hig-active-border bg-hig-active-surface",
      icon: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badge: count > 0 ? String(count) : "…",
      label: count > 0 ? `Cart Ethernet syncing ${count} bundles` : "Cart Ethernet syncing",
    },
    waiting: {
      frame: "border border-hig-warn-border bg-hig-warn-surface",
      icon: "text-hig-warn",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badge: <Timer className="h-[11px] w-[11px]" strokeWidth={2.8} />,
      label: "Waiting for Cart Ethernet connection",
    },
    disabled: {
      frame: " bg-hig-inset",
      icon: "text-hig-ink-disabled",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badge: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "Cart Ethernet disabled",
    },
  };
  const s = styles[state];
  const tip = {
    online: "Cart connected.",
    syncing: "Syncing with Cart.",
    waiting: "Cart disconnected.",
    disabled: "Cart link disabled.",
  }[state];

  return (
    <PressableButton
      onClick={onClick}
      aria-label={s.label}
      data-tip={tip}
      data-testid={`pit-cart-${state}`}
      className={`hig-tip hig-tip-end relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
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
          <span className="block h-full w-full animate-pulse rounded-full bg-hig-active" />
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

function getShuttleVisualStyles(
  state: PitShuttleVisualState,
  remainingCount = 0
): {
  frame: string;
  glyph: string;
  badgeBg: string;
  badgeInk: string;
  badge: ReactNode;
  label: string;
} {
  const styles: Record<
    PitShuttleVisualState,
    { frame: string; glyph: string; badgeBg: string; badgeInk: string; badge: ReactNode; label: string }
  > = {
    safe_to_remove: {
      frame: "border border-hig-ok-border bg-hig-ok-surface",
      glyph: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badge: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "USB shuttle safe to remove",
    },
    syncing: {
      frame: "border border-hig-active-border bg-hig-active-surface",
      glyph: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badge: remainingCount > 0 ? String(remainingCount) : "…",
      label: remainingCount > 0 ? `Copying ${remainingCount} bundles from USB shuttle` : "Copying from USB shuttle",
    },
    missing: {
      frame: "border border-hig-err-border bg-hig-err-surface",
      glyph: "text-hig-err",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badge: <X className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Shuttle SSD fault or missing",
    },
    disabled: {
      frame: " bg-hig-inset",
      glyph: "text-hig-ink-disabled opacity-65",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badge: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "No USB shuttle inserted",
    },
  };
  return styles[state];
}

function PitShuttleBadge({
  state,
  remainingCount = 0,
}: {
  state: PitShuttleVisualState;
  remainingCount?: number;
}) {
  const s = getShuttleVisualStyles(state, remainingCount);
  return (
    <span
      aria-hidden="true"
      className={`relative inline-block h-[52px] w-[72px] shrink-0 rounded-hig-control ${s.frame}`}
    >
      <span
        className={`pointer-events-none absolute left-[13px] ${
          state === "syncing" ? "top-[12px]" : "top-[14px]"
        }`}
      >
        <UsbGlyph colorClass={s.glyph} showSlash={state === "missing"} />
      </span>
      {state === "syncing" && (
        <span className="pointer-events-none absolute bottom-[5px] left-[10px] h-[3px] w-[52px] overflow-hidden rounded-full bg-hig-inset">
          <span className="block h-full w-full animate-pulse rounded-full bg-hig-active" />
        </span>
      )}
      <span
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badge}
      </span>
    </span>
  );
}

export function PitShuttleButton({
  state,
  remainingCount = 0,
  onClick,
}: PitShuttleButtonProps) {
  const s = getShuttleVisualStyles(state, remainingCount);
  const tip = {
    safe_to_remove: "Shuttle safe to remove.",
    syncing: "Copying from shuttle.",
    missing: "Shuttle fault or unplugged.",
    disabled: "No shuttle inserted.",
  }[state];

  return (
    <PressableButton
      onClick={onClick}
      aria-label={s.label}
      data-tip={tip}
      data-testid={`pit-shuttle-${state}`}
      className={`hig-tip hig-tip-end relative h-[52px] w-[72px] shrink-0 rounded-hig-control ${s.frame}`}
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
          <span className="block h-full w-full animate-pulse rounded-full bg-hig-active" />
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
  uploadPct?: number | null;
  onClick?: () => void;
}

function getDriveVisualStyles(
  state: PitDriveVisualState,
  pendingCount = 0
): {
  frame: string;
  icon: string;
  badgeBg: string;
  badgeInk: string;
  badge: ReactNode;
  label: string;
} {
  const styles: Record<
    PitDriveVisualState,
    { frame: string; icon: string; badgeBg: string; badgeInk: string; badge: ReactNode; label: string }
  > = {
    synced: {
      frame: "border border-hig-ok-border bg-hig-surface-raised",
      icon: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badge: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Google Shared Drive synced",
    },
    uploading: {
      frame: "border border-hig-active-border bg-hig-active-surface",
      icon: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badge: pendingCount > 0 ? String(pendingCount) : "…",
      label: `Uploading to Google Shared Drive (${pendingCount} pending)`,
    },
    attention: {
      frame: "border border-hig-err-border bg-hig-err-surface",
      icon: "text-hig-err",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badge: <X className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Google Drive upload fault",
    },
    disabled: {
      frame: " bg-hig-inset",
      icon: "text-hig-ink-disabled",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badge: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "Google Drive offline (no rclone)",
    },
  };
  return styles[state];
}

function PitDriveBadge({
  state,
  pendingCount = 0,
  uploadPct = null,
}: {
  state: PitDriveVisualState;
  pendingCount?: number;
  uploadPct?: number | null;
}) {
  const s = getDriveVisualStyles(state, pendingCount);
  return (
    <span
      aria-hidden="true"
      className={`relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
    >
      <CloudUpload
        className={`h-[22px] w-[22px] -translate-x-0.5 ${
          state === "uploading" ? "-translate-y-0.5" : "translate-y-0.5"
        } ${s.icon}`}
      />
      {state === "uploading" && (
        <span className="pointer-events-none absolute bottom-[5px] left-[8px] h-[3px] w-[44px] overflow-hidden rounded-full bg-hig-inset">
          {uploadPct != null ? (
            <span
              className="block h-full w-full origin-left rounded-full bg-hig-active transition-transform duration-200 ease-out motion-reduce:transition-none"
              style={{ transform: `scaleX(${(Math.max(4, Math.min(100, uploadPct)) / 100).toFixed(4)})` }}
            />
          ) : (
            <span className="block h-full w-full animate-pulse rounded-full bg-hig-active" />
          )}
        </span>
      )}
      <span
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badge}
      </span>
    </span>
  );
}

export function PitDriveSyncButton({
  state,
  pendingCount = 0,
  uploadPct = null,
  onClick,
}: PitDriveSyncButtonProps) {
  const s = getDriveVisualStyles(state, pendingCount);
  const tip = {
    synced: "Google Drive synced.",
    uploading: "Uploading to Google Drive.",
    attention: "Upload fault.",
    disabled: "Google Drive offline.",
  }[state];

  return (
    <PressableButton
      onClick={onClick}
      aria-label={s.label}
      data-tip={tip}
      data-testid={`pit-drive-${state}`}
      className={`hig-tip hig-tip-end relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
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
          {uploadPct != null ? (
            <span
              className="block h-full w-full origin-left rounded-full bg-hig-active transition-transform duration-200 ease-out motion-reduce:transition-none"
              style={{ transform: `scaleX(${(Math.max(4, Math.min(100, uploadPct)) / 100).toFixed(4)})` }}
            />
          ) : (
            <span className="block h-full w-full animate-pulse rounded-full bg-hig-active" />
          )}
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

  const tip =
    state === "busy"
      ? "Updating software."
      : state === "error"
        ? "Update failed."
        : state === "available"
          ? `Update available (${count}).`
          : "Software up to date.";

  return (
    <PressableButton
      onClick={onClick}
      aria-label={label}
      data-tip={tip}
      data-testid={`pit-update-${state}`}
      className={`hig-tip hig-tip-end relative flex h-[52px] w-[56px] shrink-0 items-center justify-center rounded-hig-control ${frame}`}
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
          className="pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar bg-hig-alert px-0.5 font-mono text-[11px] font-bold leading-none text-hig-ink-primary"
        >
          <X className="h-[11px] w-[11px]" strokeWidth={3.2} />
        </span>
      )}
    </PressableButton>
  );
}

export function PitSettingsButton({ onClick }: { onClick?: () => void }) {
  return (
    <PressableButton
      onClick={onClick}
      aria-label="Pit Settings"
      data-tip="Settings."
      data-testid="pit-open-settings"
      className="hig-tip hig-tip-end relative flex h-[52px] w-[52px] shrink-0 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised shadow-hig-control hig-hover-surface"
    >
      <Settings className="h-[21px] w-[21px] text-hig-ink-secondary" />
    </PressableButton>
  );
}

export type PitOverlayKind =
  | "shuttle_safe"
  | "shuttle_syncing"
  | "shuttle_idle"
  | "drive_synced"
  | "drive_uploading"
  | "drive_fault"
  | "drive_disabled"
  | "updates";

interface PitFeedbackOverlayProps {
  kind: PitOverlayKind;
  matchCount?: number;
  shuttleDetail?: string;
  scanningShuttle?: boolean;
  onScanShuttle?: () => void;
  activeFile?: string;
  pendingCount?: number;
  completedCount?: number;
  failedCount?: number;
  uploadPct?: number | null;
  uploadLastError?: string | null;
  rcloneEnabled?: boolean;
  updates?: PitUpdateSnapshot | null;
  checkingUpdates?: boolean;
  recheckingDrive?: boolean;
  onCheckUpdates?: () => void;
  onRecheckDrive?: () => void;
  onOpenSettings?: () => void;
  onApplyPitUpdate?: () => void;
  onDismissUpdates?: () => void;
  onDismiss?: () => void;
  onRetry?: () => void;
}

export function PitFeedbackOverlay({
  kind,
  matchCount = 0,
  shuttleDetail = "",
  scanningShuttle = false,
  onScanShuttle,
  activeFile = "",
  pendingCount = 0,
  completedCount = 0,
  failedCount = 0,
  uploadPct = null,
  uploadLastError = null,
  rcloneEnabled,
  updates,
  checkingUpdates = false,
  recheckingDrive = false,
  onCheckUpdates,
  onRecheckDrive,
  onOpenSettings,
  onApplyPitUpdate,
  onDismissUpdates,
  onDismiss,
  onRetry,
}: PitFeedbackOverlayProps) {
  if (kind === "updates") {
    const busy =
      ["checking", "downloading", "transferring", "installing", "restarting"].includes(
        updates?.state ?? ""
      ) ||
      ["requested", "transferring", "downloading", "installing", "restarting"].includes(
        updates?.cart_update_state ?? ""
      );
    const pitNeeds = Boolean(updates?.pit_update_available);
    const cartNeeds = Boolean(updates?.cart_update_available);
    const cartBusy = [
      "requested",
      "transferring",
      "downloading",
      "installing",
      "restarting",
    ].includes(updates?.cart_update_state ?? "");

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
                : updates?.detail || "Not checked yet"}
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
          {updates?.cart_connected && cartBusy ? (
            <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-hig-active-border bg-hig-active-surface px-2.5 py-1 font-mono text-[11px] font-bold text-hig-active-text">
              Updating…
            </span>
          ) : updates?.cart_connected && cartNeeds ? (
            <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-hig-warn-border bg-hig-warn-surface px-2.5 py-1 font-mono text-[11px] font-bold text-hig-warn-text">
              Start on Cart
            </span>
          ) : updates?.cart_connected ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-hig-ok-border bg-hig-ok-surface px-2.5 py-1 font-mono text-[11px] font-bold text-hig-ok-text">
              <Check className="h-3 w-3 text-hig-ok" strokeWidth={3} />
              Current
            </span>
          ) : (
            <span className="rounded-full bg-hig-control px-2.5 py-1 font-mono text-[11px] font-semibold text-hig-ink-secondary">
              Offline
            </span>
          )}
        </div>

        {updates && <PitUpdateSteps updates={updates} />}

        <div className="flex items-center justify-between gap-2 pt-0.5">
          <span className="text-[12px] text-hig-ink-tertiary">
            {updates?.cart_connected && cartNeeds
              ? "Start Cart updates from the Cart touchscreen"
              : updates?.cart_connected
                ? "Cart updates are started on the Cart touchscreen"
                : "Pit updates directly via GitHub Releases"}
          </span>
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
        className="hig-popover-top-right flex w-full items-center justify-between gap-4 rounded-hig-tile border border-hig-ok-border bg-hig-ok-surface px-4 py-3.5"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <PitShuttleBadge state="safe_to_remove" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              Safe to remove FRC_SHUTTLE
            </div>
            <div className="text-[13px] text-hig-ok-text hig-tabular">
              {matchCount} matches verified on Pit NVMe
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

  if (kind === "shuttle_syncing") {
    return (
      <div
        role="alert"
        className="hig-popover-top-right flex w-full items-center justify-between gap-4 rounded-hig-tile border border-hig-warn-border bg-hig-warn-surface px-4 py-3.5"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <PitShuttleBadge state="syncing" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              Do not remove FRC_SHUTTLE
            </div>
            <div className="text-[13px] text-hig-warn-text">
              {shuttleDetail || "Copying and verifying match bundles on Pit NVMe…"}
            </div>
          </div>
        </div>
        <PressableButton
          onClick={onDismiss}
          className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-warn-border bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
        >
          Dismiss
        </PressableButton>
      </div>
    );
  }

  if (kind === "shuttle_idle") {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-full items-center justify-between gap-4 rounded-hig-tile border border-hig-sep-subtle bg-hig-surface px-4 py-3.5"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <PitShuttleBadge state="disabled" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              No FRC_SHUTTLE inserted
            </div>
            <div className="text-[13px] text-hig-ink-secondary">
              {shuttleDetail ||
                "Insert the detachable exFAT shuttle drive to import bundles offline."}
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {onScanShuttle && (
            <PressableButton
              onClick={onScanShuttle}
              disabled={scanningShuttle}
              className="flex h-12 shrink-0 items-center justify-center gap-1.5 rounded-hig-control bg-hig-active px-[18px] text-[14px] font-bold text-hig-ink-inverse"
            >
              <RefreshCw className={`h-4 w-4 ${scanningShuttle ? "animate-spin" : ""}`} />
              <span>{scanningShuttle ? "Scanning…" : "Scan shuttle"}</span>
            </PressableButton>
          )}
          <PressableButton
            onClick={onDismiss}
            className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            Dismiss
          </PressableButton>
        </div>
      </div>
    );
  }

  if (kind === "drive_synced") {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-full items-center justify-between gap-4 rounded-hig-tile border border-hig-ok-border bg-hig-ok-surface px-4 py-3.5"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <PitDriveBadge state="synced" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              Google Shared Drive synced
            </div>
            <div className="text-[13px] text-hig-ok-text hig-tabular">
              {completedCount > 0
                ? `${completedCount} files uploaded · All queued bundles up to date`
                : "All queued bundles up to date"}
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

  if (kind === "drive_disabled") {
    const disabledInSettings = rcloneEnabled === false;
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-full flex-col gap-3 rounded-hig-tile border border-hig-sep-subtle bg-hig-surface px-4 py-3.5"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <PitDriveBadge state="disabled" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              {disabledInSettings
                ? "Google Shared Drive disabled"
                : "Google Shared Drive offline"}
            </div>
            <div className="text-[13px] text-hig-ink-secondary">
              {disabledInSettings
                ? "Disabled in Settings — enable Google Shared Drive auto-upload to resume."
                : "rclone missing or not configured on this Pit Station."}
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {onOpenSettings && (
            <PressableButton
              onClick={onOpenSettings}
              data-testid="drive-overlay-open-settings"
              className="flex h-12 shrink-0 items-center justify-center gap-1.5 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
            >
              <Settings className="h-4 w-4 text-hig-ink-secondary" />
              <span>Open Settings</span>
            </PressableButton>
          )}
          {onRecheckDrive && (
            <PressableButton
              onClick={onRecheckDrive}
              disabled={recheckingDrive}
              className="flex h-12 shrink-0 items-center justify-center gap-1.5 rounded-hig-control bg-hig-active px-[18px] text-[14px] font-bold text-hig-ink-inverse"
            >
              <RefreshCw className={`h-4 w-4 ${recheckingDrive ? "animate-spin" : ""}`} />
              <span>Recheck rclone</span>
            </PressableButton>
          )}
          <PressableButton
            onClick={onDismiss}
            className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            Dismiss
          </PressableButton>
        </div>
      </div>
    );
  }

  if (kind === "drive_uploading") {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-full flex-col gap-3 rounded-hig-tile border border-hig-active-border bg-hig-active-surface px-4 py-3.5"
      >
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3.5">
            <PitDriveBadge state="uploading" pendingCount={pendingCount} uploadPct={uploadPct} />
            <div className="min-w-0">
              <div className="truncate text-[16px] font-bold leading-snug text-hig-ink-primary">
                {activeFile
                  ? `Uploading ${activeFile} to Shared Drive`
                  : "Uploading to Shared Drive"}
              </div>
              <div className="text-[13px] text-hig-active-text hig-tabular">
                {uploadPct != null ? `${Math.round(uploadPct)}% · ` : ""}
                {pendingCount} pending · {failedCount} failed
              </div>
            </div>
          </div>
          <PressableButton
            onClick={onDismiss}
            aria-label="Dismiss"
            className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-active-border bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            Dismiss
          </PressableButton>
        </div>
      </div>
    );
  }

  return (
    <div
      role="alert"
      className="hig-popover-top-right flex w-full items-center justify-between gap-4 rounded-hig-tile border border-hig-err-border bg-hig-err-surface px-4 py-3.5"
    >
      <div className="flex min-w-0 flex-1 items-center gap-3.5">
        <PitDriveBadge state="attention" />
        <div className="min-w-0 flex-1">
          <div
            title={uploadLastError ?? undefined}
            className="line-clamp-3 break-words font-mono text-[14px] font-bold leading-snug text-hig-ink-primary"
          >
            {uploadLastError || "Google Drive upload paused"}
          </div>
          <div className="text-[13px] text-hig-err-text hig-tabular">
            {pendingCount + failedCount} files queued locally · Will retry automatically
          </div>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <PressableButton
          onClick={onRetry}
          className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
        >
          Retry now
        </PressableButton>
        <PressableButton
          onClick={onDismiss}
          aria-label="Dismiss"
          className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
        >
          Dismiss
        </PressableButton>
      </div>
    </div>
  );
}
