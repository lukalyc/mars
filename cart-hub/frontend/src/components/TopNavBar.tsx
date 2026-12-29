import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Activity, ChevronDown, FolderArchive } from "lucide-react";
import { PressableButton } from "./PressableButton";
import {
  ChimeToggleButton,
  DsStatusButton,
  PitStatusButton,
  SystemCogButton,
  UsbShuttleButton,
  type DsVisualState,
  type PitVisualState,
  type UsbVisualState,
} from "./TopBarControls";

export type CartViewTab = "live" | "archive" | "system";

interface TopNavBarProps {
  activeTab: CartViewTab;
  onSelectTab: (tab: CartViewTab) => void;
  teamNumber: number;
  eventCode: string;
  onEventClick?: () => void;
  matchCount: number;
  usbState: UsbVisualState;
  usbRemainingFiles: number;
  usbProgressPct: number;
  usbErrorDetail?: string;
  usbPopoverOpen: boolean;
  onUsbClick: () => void;
  pitState: PitVisualState;
  pitPendingCount: number;
  onPitClick: () => void;
  dsState: DsVisualState;
  dsCount: number;
  dsPendingFiles?: number;
  dsPopoverOpen?: boolean;
  onDsClick: () => void;
  chimesEnabled: boolean;
  onChimesToggle: () => void;
  hasUpdate?: boolean;
  onSystemToggle: () => void;
}

export const TopNavBar = memo(function TopNavBar({
  activeTab,
  onSelectTab,
  teamNumber,
  eventCode,
  onEventClick,
  matchCount,
  usbState,
  usbRemainingFiles,
  usbProgressPct,
  usbErrorDetail,
  usbPopoverOpen,
  onUsbClick,
  pitState,
  pitPendingCount,
  onPitClick,
  dsState,
  dsCount,
  dsPendingFiles = 0,
  dsPopoverOpen = false,
  onDsClick,
  chimesEnabled,
  onChimesToggle,
  hasUpdate = false,
  onSystemToggle,
}: TopNavBarProps) {
  const liveRef = useRef<HTMLButtonElement>(null);
  const archiveRef = useRef<HTMLButtonElement>(null);
  const [pillRect, setPillRect] = useState<{ left: number; width: number } | null>(null);

  const measureActivePill = useCallback(() => {
    const activeEl =
      activeTab === "live"
        ? liveRef.current
        : activeTab === "archive"
          ? archiveRef.current
          : null;
    if (activeEl) {
      const nextLeft = activeEl.offsetLeft;
      const nextWidth = activeEl.offsetWidth;
      setPillRect((prev) =>
        prev && prev.left === nextLeft && prev.width === nextWidth
          ? prev
          : { left: nextLeft, width: nextWidth }
      );
    }
  }, [activeTab]);

  useLayoutEffect(() => {
    measureActivePill();
  }, [measureActivePill, matchCount]);

  useEffect(() => {
    const fonts = (document as Document & { fonts?: FontFaceSet }).fonts;
    if (fonts?.ready) {
      fonts.ready.then(measureActivePill);
    }
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(measureActivePill)
        : null;
    if (ro && liveRef.current) ro.observe(liveRef.current);
    if (ro && archiveRef.current) ro.observe(archiveRef.current);
    return () => ro?.disconnect();
  }, [measureActivePill]);

  const pillVisible = (activeTab === "live" || activeTab === "archive") && pillRect !== null;

  return (
    <header className="relative z-30 flex h-[80px] w-full shrink-0 items-center justify-between hig-header px-6">
      {/* Left: Team 118 mark, Event Code, Segmented Live/Archive Navigation */}
      <div className="flex items-center gap-4">
        <div
          className="flex h-[52px] shrink-0 items-center justify-center"
          aria-label={`Team ${teamNumber}`}
        >
          {teamNumber === 118 ? (
            <span className="hig-team-mark h-[28px] w-[55px]" aria-hidden />
          ) : (
            <span className="font-mono text-[24px] font-bold text-hig-ink-primary hig-tabular">
              {teamNumber}
            </span>
          )}
        </div>

        <PressableButton
          onClick={onEventClick}
          data-testid="top-event-btn"
          aria-label={`Active event ${eventCode}. Tap to switch`}
          className="flex h-[44px] items-center gap-1.5 rounded-hig-control border border-hig-sep-hairline bg-hig-surface-raised px-3.5 font-mono text-[15px] font-bold tracking-[0.025em] text-hig-ink-primary hig-hover-surface hig-tabular"
        >
          <span>{eventCode}</span>
          <ChevronDown className="h-4 w-4 text-hig-ink-tertiary" />
        </PressableButton>

        <div className="h-7 w-px shrink-0 bg-hig-sep-subtle" aria-hidden="true" />

        <nav
          aria-label="Primary Cart Views"
          role="tablist"
          className="relative flex h-[56px] items-center gap-1 rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1"
        >
          {/* Interruptible spring-gliding active segment pill (concentric 16px well -> 12px pill) */}
          <span
            aria-hidden="true"
            className="pointer-events-none absolute top-1 bottom-1 rounded-hig-control bg-hig-brand transition-[transform,width,opacity] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
            style={{
              transform: `translate3d(${pillRect?.left ?? 4}px, 0, 0)`,
              width: `${pillRect?.width ?? 108}px`,
              opacity: pillVisible ? 1 : 0,
              left: 0,
            }}
          />

          <PressableButton
            ref={liveRef}
            role="tab"
            aria-selected={activeTab === "live"}
            data-testid="nav-tab-live"
            pressedScale={0.975}
            onClick={() => onSelectTab("live")}
            className={`relative z-10 flex h-12 items-center gap-2 rounded-hig-control px-[22px] text-[16px] font-semibold ${
              activeTab === "live"
                ? "text-hig-ink-inverse"
                : "text-hig-ink-secondary"
            }`}
          >
            <Activity className="h-5 w-5 shrink-0" />
            <span>Live</span>
          </PressableButton>

          <PressableButton
            ref={archiveRef}
            role="tab"
            aria-selected={activeTab === "archive"}
            data-testid="nav-tab-archive"
            pressedScale={0.975}
            onClick={() => onSelectTab("archive")}
            className={`relative z-10 flex h-12 items-center gap-2.5 rounded-hig-control pl-5 pr-[18px] text-[16px] font-semibold ${
              activeTab === "archive"
                ? "text-hig-ink-inverse"
                : "text-hig-ink-secondary"
            }`}
          >
            <FolderArchive className="h-5 w-5 shrink-0" />
            <span>Archive</span>
            <span
              className={`inline-flex min-w-[32px] items-center justify-center rounded-full px-2 py-[3px] font-mono text-[13px] font-bold leading-none hig-tabular ${
                activeTab === "archive"
                  ? "bg-[rgba(0,0,0,0.12)] text-hig-ink-inverse"
                  : "bg-hig-control text-hig-ink-primary"
              }`}
            >
              {matchCount}
            </span>
          </PressableButton>
        </nav>
      </div>

      {/* Right: Abstracted Top-Bar Status & Utility Controls */}
      <div className="flex items-center gap-3">
        <UsbShuttleButton
          state={usbState}
          remainingFiles={usbRemainingFiles}
          progressPct={usbProgressPct}
          errorDetail={usbErrorDetail}
          ariaExpanded={usbPopoverOpen}
          onClick={onUsbClick}
        />
        <PitStatusButton
          state={pitState}
          pendingCount={pitPendingCount}
          onClick={onPitClick}
        />
        <DsStatusButton
          state={dsState}
          count={dsCount}
          pendingFiles={dsPendingFiles}
          ariaExpanded={dsPopoverOpen}
          onClick={onDsClick}
        />
        <div className="h-7 w-px shrink-0 bg-hig-sep-subtle" aria-hidden="true" />
        <ChimeToggleButton enabled={chimesEnabled} onClick={onChimesToggle} />
        <SystemCogButton
          active={activeTab === "system"}
          hasUpdate={hasUpdate}
          onClick={onSystemToggle}
        />
      </div>
    </header>
  );
});
