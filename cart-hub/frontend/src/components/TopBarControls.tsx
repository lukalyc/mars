import {
  ArrowUp,
  Check,
  Laptop,
  Minus,
  RefreshCw,
  Server,
  Settings,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import type { ReactNode } from "react";
import { PressableButton } from "./PressableButton";
import { UsbGlyph } from "./UsbGlyph";
import { formatMatchDisplayLabel } from "../utils";

export type UsbVisualState = "ready" | "syncing" | "error" | "missing" | "ejected" | "disabled";
export type PitVisualState = "online" | "pending" | "offline" | "disabled";
export type DsVisualState = "ready" | "syncing" | "error" | "connected" | "none";

export function isDsSyncing(
  status:
    | {
        ds_status?: "idle" | "syncing" | "ready" | "error" | "disconnected";
        ds_batch_in_progress?: boolean;
        ds_pending_files?: number;
      }
    | null
    | undefined
): boolean {
  if (!status) return false;
  return (
    status.ds_status === "syncing" ||
    Boolean(status.ds_batch_in_progress) ||
    (status.ds_pending_files ?? 0) > 0
  );
}

interface UsbShuttleButtonProps {
  state: UsbVisualState;
  remainingFiles?: number;
  progressPct?: number;
  errorDetail?: string;
  onClick?: () => void;
  ariaExpanded?: boolean;
}

interface UsbStyleSpec {
  frame: string;
  glyph: string;
  badgeBg: string;
  badgeInk: string;
  badgeContent: ReactNode;
  label: string;
  tip: string;
}

function getUsbStyles(
  state: UsbVisualState,
  remainingFiles = 0,
  progressPct = 0,
  errorDetail?: string
): UsbStyleSpec {
  const styles: Record<UsbVisualState, UsbStyleSpec> = {
    ready: {
      frame: "border border-hig-ok-border bg-hig-ok-surface",
      glyph: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badgeContent: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "USB shuttle ready to pull. Tap for safe eject.",
      tip: "USB shuttle safe to unplug.",
    },
    syncing: {
      frame: "border border-hig-active-border bg-hig-active-surface",
      glyph: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badgeContent: remainingFiles > 0 ? String(remainingFiles) : "…",
      label: `USB shuttle syncing ${remainingFiles} files (${Math.round(progressPct)}%).`,
      tip: "Mirroring to USB shuttle.",
    },
    error: {
      frame: "border border-hig-err-border bg-hig-err-surface",
      glyph: "text-hig-err",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badgeContent: "!",
      label: errorDetail || "USB shuttle error. Check drive space or swap shuttle SSD.",
      tip: errorDetail || "USB shuttle error.",
    },
    missing: {
      frame: "border border-hig-err-border bg-hig-err-surface",
      glyph: "text-hig-err",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badgeContent: <X className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "No USB shuttle detected. Plug in drive to resume mirroring.",
      tip: "No USB shuttle connected.",
    },
    ejected: {
      frame: "border border-hig-sep-strong bg-hig-control",
      glyph: "text-hig-brand",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badgeContent: <ArrowUp className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "USB shuttle cleanly unmounted. Safe to unplug.",
      tip: "USB shuttle unmounted.",
    },
    disabled: {
      frame: " bg-hig-inset",
      glyph: "text-hig-ink-disabled opacity-65",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badgeContent: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "USB shuttle mirroring disabled.",
      tip: "Shuttle mirroring off.",
    },
  };
  return styles[state];
}

function UsbShuttleBadge({
  state,
  remainingFiles = 0,
  progressPct = 0,
  errorDetail,
}: Pick<UsbShuttleButtonProps, "state" | "remainingFiles" | "progressPct" | "errorDetail">) {
  const clampedPct = Math.min(100, Math.max(4, progressPct));
  const s = getUsbStyles(state, remainingFiles, progressPct, errorDetail);

  return (
    <span
      aria-hidden="true"
      className={`relative inline-block h-[52px] w-[72px] shrink-0 rounded-hig-control shadow-none! ${s.frame}`}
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
          <span
            className="block h-full w-full origin-left rounded-full bg-hig-active transition-transform duration-200 ease-out motion-reduce:transition-none"
            style={{ transform: `scaleX(${(clampedPct / 100).toFixed(4)})` }}
          />
        </span>
      )}

      <span
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badgeContent}
      </span>
    </span>
  );
}

export function UsbShuttleButton({
  state,
  remainingFiles = 0,
  progressPct = 0,
  errorDetail,
  onClick,
  ariaExpanded,
}: UsbShuttleButtonProps) {
  const clampedPct = Math.min(100, Math.max(4, progressPct));
  const s = getUsbStyles(state, remainingFiles, progressPct, errorDetail);

  return (
    <PressableButton
      onClick={onClick}
      disabled={state === "disabled"}
      aria-label={s.label}
      aria-expanded={ariaExpanded}
      data-testid={`usb-shuttle-${state}`}
      data-tip={s.tip}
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
          <span
            className="block h-full w-full origin-left rounded-full bg-hig-active transition-transform duration-200 ease-out motion-reduce:transition-none"
            style={{ transform: `scaleX(${(clampedPct / 100).toFixed(4)})` }}
          />
        </span>
      )}

      <span
        aria-hidden="true"
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badgeContent}
      </span>
    </PressableButton>
  );
}

interface PitStatusButtonProps {
  state: PitVisualState;
  pendingCount?: number;
  onClick?: () => void;
}

interface PitStyleSpec {
  frame: string;
  icon: string;
  badgeBg: string;
  badgeInk: string;
  badgeContent: ReactNode;
  label: string;
  tip: string;
}

function getPitStyles(state: PitVisualState, pendingCount = 1): PitStyleSpec {
  const styles: Record<PitVisualState, PitStyleSpec> = {
    online: {
      frame: "border border-hig-ok-border bg-hig-surface-raised",
      icon: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badgeContent: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Pit PC Ethernet link online and synced.",
      tip: "Pit PC connected.",
    },
    pending: {
      frame: "border border-hig-warn-border bg-hig-warn-surface",
      icon: "text-hig-warn",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badgeContent: String(Math.max(1, pendingCount)),
      label: `Pit PC Ethernet warning: ${pendingCount} match pending sync.`,
      tip: `Pit PC connected · ${pendingCount} matches pending.`,
    },
    offline: {
      frame: "border border-hig-err-border bg-hig-err-surface",
      icon: "text-hig-err",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badgeContent: <X className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: "Pit PC Ethernet link offline.",
      tip: "Pit PC disconnected.",
    },
    disabled: {
      frame: " bg-hig-inset",
      icon: "text-hig-ink-disabled",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-tertiary",
      badgeContent: <Minus className="h-[10px] w-[10px]" strokeWidth={3} />,
      label: "Pit PC uplink disabled.",
      tip: "Pit uplink disabled.",
    },
  };
  return styles[state];
}

function PitStatusBadge({
  state,
  pendingCount = 1,
}: Pick<PitStatusButtonProps, "state" | "pendingCount">) {
  const s = getPitStyles(state, pendingCount);

  return (
    <span
      aria-hidden="true"
      className={`relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control shadow-none! ${s.frame}`}
    >
      <Server className={`h-[22px] w-[22px] -translate-x-0.5 translate-y-0.5 ${s.icon}`} />
      <span
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badgeContent}
      </span>
    </span>
  );
}

export function PitStatusButton({
  state,
  pendingCount = 1,
  onClick,
}: PitStatusButtonProps) {
  const s = getPitStyles(state, pendingCount);

  return (
    <PressableButton
      onClick={onClick}
      disabled={state === "disabled"}
      aria-label={s.label}
      data-testid={`pit-uplink-${state}`}
      data-tip={s.tip}
      className={`hig-tip hig-tip-end relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
    >
      <Server className={`h-[22px] w-[22px] -translate-x-0.5 translate-y-0.5 ${s.icon}`} />
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badgeContent}
      </span>
    </PressableButton>
  );
}

interface DsStatusButtonProps {
  state: DsVisualState;
  count?: number;
  pendingFiles?: number;
  ariaExpanded?: boolean;
  onClick?: () => void;
}

interface DsStyleSpec {
  frame: string;
  icon: string;
  badgeBg: string;
  badgeInk: string;
  badgeContent: ReactNode;
  label: string;
  tip: string;
}

function getDsStyles(
  state: DsVisualState,
  count = 0,
  pendingFiles = 0
): DsStyleSpec {
  const styles: Record<DsVisualState, DsStyleSpec> = {
    ready: {
      frame: "border border-hig-ok-border bg-hig-ok-surface",
      icon: "text-hig-ok",
      badgeBg: "bg-hig-ok",
      badgeInk: "text-hig-ok-ink",
      badgeContent: <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: `Driver Station connected and safe to unplug (${count} log${count === 1 ? "" : "s"} synced).`,
      tip: "Driver Station safe to unplug.",
    },
    syncing: {
      frame: "border border-hig-active-border bg-hig-active-surface",
      icon: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badgeContent: pendingFiles > 0 ? String(pendingFiles) : "…",
      label:
        pendingFiles > 0
          ? `Syncing Driver Station logs (${pendingFiles} pending). Hold unplug.`
          : "Syncing Driver Station logs. Hold unplug.",
      tip:
        pendingFiles > 0
          ? `Syncing DS logs · ${pendingFiles} pending.`
          : "Syncing DS logs.",
    },
    error: {
      frame: "border border-hig-err-border bg-hig-err-surface",
      icon: "text-hig-err",
      badgeBg: "bg-hig-alert",
      badgeInk: "text-hig-ink-primary",
      badgeContent: "!",
      label: "Driver Station sync error. Tap for details.",
      tip: "Driver Station sync error.",
    },
    connected: {
      frame: "border border-hig-active-border bg-hig-active-surface",
      icon: "text-hig-active",
      badgeBg: "bg-hig-active",
      badgeInk: "text-hig-ink-inverse",
      badgeContent:
        count > 0 ? String(count) : <Check className="h-[11px] w-[11px]" strokeWidth={3.2} />,
      label: `Driver Station connected (${count} log${count === 1 ? "" : "s"} synced).`,
      tip: "Driver Station connected.",
    },
    none: {
      frame: "bg-hig-inset",
      icon: "text-hig-ink-disabled",
      badgeBg: "bg-hig-control",
      badgeInk: "text-hig-ink-secondary",
      badgeContent: 0,
      label: "No Driver Station laptops connected.",
      tip: "No Driver Station connected.",
    },
  };
  return styles[state];
}

function DsStatusBadge({
  state,
  count = 0,
  pendingFiles = 0,
}: Pick<DsStatusButtonProps, "state" | "count" | "pendingFiles">) {
  const s = getDsStyles(state, count, pendingFiles);
  return (
    <span
      aria-hidden="true"
      className={`relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control shadow-none! ${s.frame}`}
    >
      <Laptop
        className={`h-[22px] w-[22px] -translate-x-0.5 ${
          state === "syncing" ? "translate-y-0" : "translate-y-0.5"
        } ${s.icon}`}
      />
      {state === "syncing" && (
        <span className="pointer-events-none absolute bottom-[5px] left-[8px] h-[3px] w-[44px] overflow-hidden rounded-full bg-hig-inset">
          <span className="block h-full w-2/3 animate-pulse rounded-full bg-hig-active motion-reduce:animate-none" />
        </span>
      )}
      <span
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badgeContent}
      </span>
    </span>
  );
}

export function DsStatusButton({
  state,
  count = 0,
  pendingFiles = 0,
  ariaExpanded,
  onClick,
}: DsStatusButtonProps) {
  const s = getDsStyles(state, count, pendingFiles);
  return (
    <PressableButton
      onClick={onClick}
      aria-expanded={ariaExpanded}
      data-tip={s.tip}
      aria-label={s.label}
      data-testid={`ds-status-${state}`}
      className={`hig-tip hig-tip-end relative flex h-[52px] w-[60px] shrink-0 items-center justify-center rounded-hig-control ${s.frame}`}
    >
      <Laptop
        className={`h-[22px] w-[22px] -translate-x-0.5 ${
          state === "syncing" ? "translate-y-0" : "translate-y-0.5"
        } ${s.icon}`}
      />
      {state === "syncing" && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute bottom-[5px] left-[8px] h-[3px] w-[44px] overflow-hidden rounded-full bg-hig-inset"
        >
          <span className="block h-full w-2/3 animate-pulse rounded-full bg-hig-active motion-reduce:animate-none" />
        </span>
      )}
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute top-[4px] right-[4px] flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-hig-topbar px-0.5 font-mono text-[11px] font-bold leading-none hig-tabular ${s.badgeBg} ${s.badgeInk}`}
      >
        {s.badgeContent}
      </span>
    </PressableButton>
  );
}

interface ChimeToggleButtonProps {
  enabled: boolean;
  onClick?: () => void;
}

export function ChimeToggleButton({ enabled, onClick }: ChimeToggleButtonProps) {
  return (
    <PressableButton
      role="switch"
      aria-checked={enabled}
      aria-label={enabled ? "Completion chimes on. Tap to mute." : "Completion chimes muted. Tap to enable."}
      onClick={onClick}
      data-testid={`chime-${enabled ? "on" : "muted"}`}
      data-tip={enabled ? "Chimes on." : "Chimes muted."}
      className={`hig-tip hig-tip-end flex h-[52px] w-[52px] shrink-0 items-center justify-center rounded-hig-control ${
        enabled
          ? "border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          : " bg-hig-inset text-hig-ink-disabled"
      }`}
    >
      {enabled ? (
        <Volume2 className="h-[22px] w-[22px]" />
      ) : (
        <VolumeX className="h-[22px] w-[22px]" />
      )}
    </PressableButton>
  );
}

interface SystemCogButtonProps {
  active: boolean;
  hasUpdate?: boolean;
  onClick?: () => void;
}

export function SystemCogButton({ active, hasUpdate = false, onClick }: SystemCogButtonProps) {
  return (
    <PressableButton
      aria-label={hasUpdate ? "System and settings — software update available" : "System and settings"}
      aria-pressed={active}
      onClick={onClick}
      data-testid={`system-cog-${active ? "active" : "default"}`}
      data-tip={hasUpdate ? "System & settings · update available." : "System & settings."}
      className={`hig-tip hig-tip-end relative flex h-[52px] w-[52px] shrink-0 items-center justify-center rounded-hig-control border ${
        active
          ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
          : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-secondary hig-hover-surface"
      }`}
    >
      <Settings className="h-[22px] w-[22px]" />
      {hasUpdate && !active && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-[6px] right-[6px] h-3 w-3 rounded-full border-2 border-hig-topbar bg-hig-active"
        />
      )}
    </PressableButton>
  );
}

interface UsbFeedbackOverlayProps {
  state: UsbVisualState;
  matchCount: number;
  remainingFiles?: number;
  progressPct?: number;
  etaText?: string;
  errorDetail?: string;
  onEject: () => void;
  onRescan: () => void;
  onDismiss: () => void;
}

/**
 * Origin-aware contextual USB feedback popover.
 * Anchored top-right beneath the USB shuttle control with zero permanent clutter.
 */
export function UsbFeedbackOverlay({
  state,
  matchCount,
  remainingFiles = 0,
  progressPct = 0,
  etaText = "",
  errorDetail,
  onEject,
  onRescan,
  onDismiss,
}: UsbFeedbackOverlayProps) {
  const clampedPct = Math.min(100, Math.max(0, progressPct));

  if (state === "ejected") {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-[512px] max-w-[calc(100vw-32px)] items-center justify-between gap-4 rounded-hig-tile border border-hig-ok-border bg-hig-ok-surface px-4 py-3"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <UsbShuttleBadge state="ejected" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              Safe to pull USB shuttle
            </div>
            <div className="text-[13px] text-hig-ok-text hig-tabular">
              {matchCount} matches verified · Drive unmounted
            </div>
          </div>
        </div>
        <PressableButton
          onClick={onDismiss}
          data-testid="toast-eject-dismiss"
          className="flex h-12 shrink-0 items-center justify-center rounded-hig-control bg-hig-ok px-[18px] text-[14px] font-bold text-hig-ok-ink"
        >
          Dismiss
        </PressableButton>
      </div>
    );
  }

  if (state === "syncing") {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hig-popover-top-right flex w-[512px] max-w-[calc(100vw-32px)] flex-col gap-3 rounded-hig-tile border border-hig-active-border bg-hig-active-surface px-4 py-3"
      >
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3.5">
            <UsbShuttleBadge
              state="syncing"
              remainingFiles={remainingFiles}
              progressPct={progressPct}
            />
            <div className="min-w-0">
              <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
                {remainingFiles > 0
                  ? `Mirroring ${remainingFiles} file${remainingFiles === 1 ? "" : "s"} to USB shuttle`
                  : "Mirroring to USB shuttle"}
              </div>
              <div className="text-[13px] text-hig-active-text hig-tabular">
                Hold unplug until the check appears{etaText ? ` · ${etaText}` : ""}
              </div>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <span className="shrink-0 font-mono text-[22px] font-bold text-hig-active hig-tabular">
              {Math.round(progressPct)}%
            </span>
            <PressableButton
              onClick={onDismiss}
              aria-label="Dismiss USB status"
              className="flex h-12 w-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-active-border bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
            >
              <X className="h-5 w-5" />
            </PressableButton>
          </div>
        </div>
        <div className="h-2 w-full overflow-hidden rounded-full bg-hig-inset">
          <div
            className="h-full w-full origin-left rounded-full bg-hig-active transition-transform duration-200 ease-out motion-reduce:transition-none"
            style={{ transform: `scaleX(${(clampedPct / 100).toFixed(4)})` }}
          />
        </div>
      </div>
    );
  }

  if (state === "error") {
    const isFull = Boolean(errorDetail && errorDetail.toLowerCase().includes("full"));
    return (
      <div
        role="alert"
        className="hig-popover-top-right flex w-[512px] max-w-[calc(100vw-32px)] items-center justify-between gap-4 rounded-hig-tile border border-hig-err-border bg-hig-err-surface px-4 py-3"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <UsbShuttleBadge state="error" errorDetail={errorDetail} />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              {errorDetail || "USB shuttle error"}
            </div>
            <div className="text-[13px] text-hig-err-text">
              {isFull
                ? "Swap or free space on FRC_SHUTTLE drive · Cart NVMe still recording"
                : "Check USB shuttle drive · Cart NVMe still recording"}
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <PressableButton
            onClick={onRescan}
            data-testid="toast-usb-rescan"
            className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            Rescan
          </PressableButton>
          <PressableButton
            onClick={onDismiss}
            aria-label="Dismiss USB status"
            className="flex h-12 w-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>
      </div>
    );
  }

  if (state === "missing") {
    return (
      <div
        role="alert"
        className="hig-popover-top-right flex w-[512px] max-w-[calc(100vw-32px)] items-center justify-between gap-4 rounded-hig-tile border border-hig-err-border bg-hig-err-surface px-4 py-3"
      >
        <div className="flex min-w-0 items-center gap-3.5">
          <UsbShuttleBadge state="missing" />
          <div className="min-w-0">
            <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
              No USB shuttle detected
            </div>
            <div className="text-[13px] text-hig-err-text">
              Plug in drive to resume mirroring
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <PressableButton
            onClick={onRescan}
            data-testid="toast-usb-rescan"
            className="flex h-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-[18px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            Rescan
          </PressableButton>
          <PressableButton
            onClick={onDismiss}
            aria-label="Dismiss USB status"
            className="flex h-12 w-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>
      </div>
    );
  }

  // Ready state popover: one-tap safe eject
  return (
    <div
      role="dialog"
      aria-label="USB shuttle controls"
      className="hig-popover-top-right flex w-[512px] max-w-[calc(100vw-32px)] items-center justify-between gap-4 rounded-hig-tile border border-hig-ok-border bg-hig-ok-surface px-4 py-3"
    >
      <div className="flex min-w-0 items-center gap-3.5">
        <UsbShuttleBadge state="ready" />
        <div className="min-w-0">
          <div className="text-[16px] font-bold leading-snug text-hig-ink-primary">
            USB shuttle mirrored &amp; ready
          </div>
          <div className="text-[13px] text-hig-ok-text hig-tabular">
            {matchCount} matches verified · Tap eject before pulling
          </div>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <PressableButton
          onClick={onEject}
          data-testid="toast-usb-eject"
          className="flex h-12 items-center justify-center rounded-hig-control bg-hig-ok px-[18px] text-[14px] font-bold text-hig-ok-ink"
        >
          Eject USB
        </PressableButton>
        <PressableButton
          onClick={onDismiss}
          aria-label="Dismiss USB status"
          className="flex h-12 w-12 shrink-0 items-center justify-center rounded-hig-control border border-hig-ok-border bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
        >
          <X className="h-5 w-5" />
        </PressableButton>
      </div>
    </div>
  );
}

interface PitFeedbackOverlayProps {
  connected: boolean;
  statusText: string;
  pendingCount: number;
  lastSyncAt?: string | null;
  rechecking?: boolean;
  onRecheck: () => void;
  onDismiss: () => void;
}

/**
 * Contextual Pit PC Ethernet popover anchored top-right beneath the Pit status button.
 */
export function PitFeedbackOverlay({
  connected,
  statusText,
  pendingCount,
  lastSyncAt,
  rechecking = false,
  onRecheck,
  onDismiss,
}: PitFeedbackOverlayProps) {
  const visualState: PitVisualState = !connected
    ? "offline"
    : pendingCount > 0
      ? "pending"
      : "online";

  const surfaceClass =
    visualState === "online"
      ? "border-hig-ok-border bg-hig-ok-surface"
      : visualState === "pending"
        ? "border-hig-warn-border bg-hig-warn-surface"
        : "border-hig-err-border bg-hig-err-surface";

  const subTextClass =
    visualState === "online"
      ? "text-hig-ok-text"
      : visualState === "pending"
        ? "text-hig-warn-text"
        : "text-hig-err-text";

  const formattedSync = lastSyncAt
    ? new Date(lastSyncAt).toLocaleTimeString([], {
        hour: "numeric",
        minute: "2-digit",
      })
    : "Never";

  return (
    <div
      role="dialog"
      aria-label="Pit PC connection status"
      className={`hig-popover-top-right flex w-[512px] max-w-[calc(100vw-32px)] items-center justify-between gap-4 rounded-hig-tile border px-4 py-3 ${surfaceClass}`}
    >
      <div className="flex min-w-0 items-center gap-3.5">
        <PitStatusBadge state={visualState} pendingCount={pendingCount} />
        <div className="min-w-0">
          <div className="truncate text-[16px] font-bold leading-snug text-hig-ink-primary">
            {statusText}
          </div>
          <div className={`text-[13px] hig-tabular ${subTextClass}`}>
            {pendingCount} pending · Last sync: {formattedSync}
          </div>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <PressableButton
          onClick={onRecheck}
          disabled={rechecking}
          data-testid="toast-pit-recheck"
          className="flex h-12 items-center gap-2 rounded-hig-control border border-hig-sep-strong bg-hig-surface-raised px-[16px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface disabled:opacity-60"
        >
          <RefreshCw
            className={`h-4 w-4 text-hig-ink-secondary ${
              rechecking ? "animate-spin" : ""
            }`}
          />
          <span>Recheck Pit</span>
        </PressableButton>
        <PressableButton
          onClick={onDismiss}
          aria-label="Dismiss Pit status"
          className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-hig-control border bg-hig-surface-raised text-hig-ink-primary hig-hover-surface ${
            visualState === "online"
              ? "border-hig-ok-border"
              : visualState === "pending"
                ? "border-hig-warn-border"
                : "border-hig-err-border"
          }`}
        >
          <X className="h-5 w-5" />
        </PressableButton>
      </div>
    </div>
  );
}

interface DsFeedbackOverlayProps {
  state: DsVisualState;
  connected: boolean;
  logsIngested: number;
  pendingFiles?: number;
  batchInProgress?: boolean;
  latestFmsMatch?: string | null;
  onOpenSystem?: () => void;
  onDismiss: () => void;
}

/**
 * Contextual Driver Station popover anchored top-right beneath the DS status button.
 */
export function DsFeedbackOverlay({
  state,
  connected,
  logsIngested,
  pendingFiles = 0,
  batchInProgress = false,
  latestFmsMatch = null,
  onOpenSystem,
  onDismiss,
}: DsFeedbackOverlayProps) {
  const isError = state === "error";
  const isSyncing =
    connected &&
    !isError &&
    (state === "syncing" || batchInProgress || pendingFiles > 0);
  const isSafeToUnplug = connected && !isSyncing && !isError && state === "ready";
  const isNeutralConnected = connected && !isSyncing && !isError && !isSafeToUnplug;

  const badgeState: DsVisualState = !connected
    ? "none"
    : isError
      ? "error"
      : isSyncing
        ? "syncing"
        : isSafeToUnplug
          ? "ready"
          : "connected";

  const surfaceClass = isSafeToUnplug
    ? "border-hig-ok-border bg-hig-ok-surface"
    : isSyncing || isNeutralConnected
      ? "border-hig-active-border bg-hig-active-surface"
      : isError
        ? "border-hig-err-border bg-hig-err-surface"
        : "border-hig-sep-hairline bg-hig-inset";

  const subTextClass = isSafeToUnplug
    ? "text-hig-ok-text"
    : isSyncing || isNeutralConnected
      ? "text-hig-active-text"
      : isError
        ? "text-hig-err-text"
        : "text-hig-ink-secondary";

  const title = isSyncing
    ? "Syncing DS logs — hold unplug"
    : isSafeToUnplug
      ? "Safe to unplug Driver Station"
      : isError
        ? "Driver Station sync error"
        : isNeutralConnected
          ? "Driver Station connected"
          : "No Driver Station connected";

  const detailParts: string[] = [];
  if (isSyncing && pendingFiles > 0) {
    detailParts.push(`${pendingFiles} pending`);
  }
  if (isError) {
    detailParts.push("Check DS pusher or upload at /ds");
  }
  if (latestFmsMatch) {
    detailParts.push(`Last FMS match: ${formatMatchDisplayLabel(latestFmsMatch)}`);
  }
  detailParts.push(`${logsIngested} log${logsIngested === 1 ? "" : "s"} synced`);

  return (
    <div
      role={isError ? "alert" : "status"}
      aria-live={isError ? "assertive" : "polite"}
      data-testid="ds-feedback-overlay"
      className={`hig-popover-top-right flex w-[512px] max-w-[calc(100vw-32px)] items-center justify-between gap-4 rounded-hig-tile border px-4 py-3 ${surfaceClass}`}
    >
      <div className="flex min-w-0 items-center gap-3.5">
        <DsStatusBadge
          state={badgeState}
          count={logsIngested}
          pendingFiles={pendingFiles}
        />
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-[16px] font-bold leading-snug text-hig-ink-primary">
            {(isSafeToUnplug || isSyncing || isError) && (
              <span
                className="hig-lamp"
                data-state={isSafeToUnplug ? "safe" : isSyncing ? "hold" : "error"}
                aria-hidden
              />
            )}
            <span className="truncate">{title}</span>
          </div>
          <div className={`truncate text-[13px] hig-tabular ${subTextClass}`}>
            {detailParts.join(" · ")}
          </div>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        {onOpenSystem && (
          <PressableButton
            onClick={onOpenSystem}
            data-testid="toast-ds-system"
            className="flex h-12 items-center justify-center rounded-hig-control border border-hig-sep-strong bg-hig-surface-raised px-[14px] text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            System
          </PressableButton>
        )}
        <PressableButton
          onClick={onDismiss}
          aria-label="Dismiss Driver Station status"
          className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-hig-control border bg-hig-surface-raised text-hig-ink-primary hig-hover-surface ${
            isSafeToUnplug
              ? "border-hig-ok-border"
              : isSyncing || isNeutralConnected
                ? "border-hig-active-border"
                : isError
                  ? "border-hig-err-border"
                  : "border-hig-sep-subtle"
          }`}
        >
          <X className="h-5 w-5" />
        </PressableButton>
      </div>
    </div>
  );
}
