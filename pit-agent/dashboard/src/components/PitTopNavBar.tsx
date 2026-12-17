import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Activity, ChevronDown, FolderArchive } from "lucide-react";
import { PressableButton } from "../motion/spring";
import {
  PitCartLinkButton,
  PitDriveSyncButton,
  PitSettingsButton,
  PitShuttleButton,
  PitUpdateButton,
  type PitCartVisualState,
  type PitDriveVisualState,
  type PitShuttleVisualState,
  type PitUpdateVisualState,
} from "./PitTopBarControls";

export type PitViewTab = "matches" | "pipeline";

interface PitTopNavBarProps {
  activeTab: PitViewTab;
  onSelectTab: (tab: PitViewTab) => void;
  teamNumber: number;
  eventCode: string;
  onEventClick?: () => void;
  matchCount: number;
  cartState: PitCartVisualState;
  shuttleState: PitShuttleVisualState;
  driveState: PitDriveVisualState;
  drivePendingCount: number;
  driveUploadPct?: number | null;
  updateState?: PitUpdateVisualState;
  updateCount?: number;
  updateDismissed?: boolean;
  onCartClick: () => void;
  onShuttleClick: () => void;
  onDriveClick: () => void;
  onUpdateClick?: () => void;
  onSettingsClick?: () => void;
}

export const PitTopNavBar = memo(function PitTopNavBar({
  activeTab,
  onSelectTab,
  teamNumber,
  eventCode,
  onEventClick,
  matchCount,
  cartState,
  shuttleState,
  driveState,
  drivePendingCount,
  driveUploadPct = null,
  updateState = "up_to_date",
  updateCount = 0,
  updateDismissed = false,
  onCartClick,
  onShuttleClick,
  onDriveClick,
  onUpdateClick,
  onSettingsClick,
}: PitTopNavBarProps) {
  const matchesRef = useRef<HTMLButtonElement>(null);
  const pipelineRef = useRef<HTMLButtonElement>(null);
  const [pillRect, setPillRect] = useState<{ left: number; width: number } | null>(null);

  const measureActivePill = useCallback(() => {
    const activeEl =
      activeTab === "matches" ? matchesRef.current : pipelineRef.current;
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
    if (fonts?.ready) fonts.ready.then(measureActivePill);
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(measureActivePill)
        : null;
    if (ro && matchesRef.current) ro.observe(matchesRef.current);
    if (ro && pipelineRef.current) ro.observe(pipelineRef.current);
    return () => ro?.disconnect();
  }, [measureActivePill]);

  return (
    <header className="relative z-30 flex h-[80px] w-full shrink-0 items-center justify-between hig-header px-6">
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
          data-testid="pit-top-event-btn"
          aria-label={`Active event ${eventCode}. Click to switch`}
          className="flex h-[44px] items-center gap-1.5 rounded-hig-control border border-hig-sep-hairline bg-hig-surface-raised px-3.5 font-mono text-[14px] font-bold tracking-[0.025em] text-hig-ink-primary hig-hover-surface hig-tabular"
        >
          <span>PIT · {eventCode}</span>
          <ChevronDown className="h-4 w-4 text-hig-ink-tertiary" />
        </PressableButton>

        <div className="h-7 w-px shrink-0 bg-hig-sep-subtle" aria-hidden="true" />

        <nav
          aria-label="Pit Station Views"
          role="tablist"
          className="relative flex h-[56px] items-center gap-1 rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1"
        >
          {pillRect && (
            <span
              aria-hidden="true"
              className="pointer-events-none absolute top-1 bottom-1 left-0 rounded-hig-control bg-hig-brand transition-[transform,width] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
              style={{
                transform: `translate3d(${pillRect.left}px, 0, 0)`,
                width: `${pillRect.width}px`,
              }}
            />
          )}

          <PressableButton
            ref={matchesRef}
            role="tab"
            aria-selected={activeTab === "matches"}
            data-testid="pit-nav-matches"
            pressedScale={0.975}
            onClick={() => onSelectTab("matches")}
            className={`relative z-10 flex h-12 items-center gap-2.5 rounded-hig-control pl-5 pr-[18px] text-[16px] font-semibold ${
              activeTab === "matches"
                ? "text-hig-ink-inverse"
                : "text-hig-ink-secondary"
            }`}
          >
            <FolderArchive className="h-5 w-5 shrink-0" />
            <span>Matches</span>
            <span
              className={`inline-flex min-w-[32px] items-center justify-center rounded-full px-2 py-[3px] font-mono text-[13px] font-bold leading-none hig-tabular ${
                activeTab === "matches"
                  ? "bg-[rgba(0,0,0,0.12)] text-hig-ink-inverse"
                  : "bg-hig-control text-hig-ink-primary"
              }`}
            >
              {matchCount}
            </span>
          </PressableButton>

          <PressableButton
            ref={pipelineRef}
            role="tab"
            aria-selected={activeTab === "pipeline"}
            data-testid="pit-nav-pipeline"
            pressedScale={0.975}
            onClick={() => onSelectTab("pipeline")}
            className={`relative z-10 flex h-12 items-center gap-2 rounded-hig-control px-[22px] text-[16px] font-semibold ${
              activeTab === "pipeline"
                ? "text-hig-ink-inverse"
                : "text-hig-ink-secondary"
            }`}
          >
            <Activity className="h-5 w-5 shrink-0" />
            <span>Pipeline</span>
          </PressableButton>
        </nav>
      </div>

      <div className="flex items-center gap-3">
        <PitCartLinkButton state={cartState} onClick={onCartClick} />
        <PitShuttleButton state={shuttleState} onClick={onShuttleClick} />
        <div className="h-7 w-px shrink-0 bg-hig-sep-subtle" aria-hidden="true" />
        <PitDriveSyncButton
          state={driveState}
          pendingCount={drivePendingCount}
          uploadPct={driveUploadPct}
          onClick={onDriveClick}
        />
        <PitUpdateButton
          state={updateState}
          count={updateCount}
          dismissed={updateDismissed}
          onClick={onUpdateClick}
        />
        {onSettingsClick && <PitSettingsButton onClick={onSettingsClick} />}
      </div>
    </header>
  );
});
