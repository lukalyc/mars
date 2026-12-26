import { AlertCircle, ChevronRight, RefreshCw, Search, X } from "lucide-react";
import { PressableButton } from "../motion/spring";
import type { PortalMatchSummary } from "../types";
import { formatMatchDisplayLabel } from "../utils/portalHelpers";

export interface MatchSidebarProps {
  drawerOpen: boolean;
  onCloseDrawer: () => void;
  search: string;
  onSearchChange: (value: string) => void;
  eventsError: string | null;
  matchesError: string | null;
  onRetryEvents: () => void;
  onRetryMatches: () => void;
  matches: PortalMatchSummary[];
  selectedMatch: PortalMatchSummary | null;
  onSelectMatch: (match: PortalMatchSummary) => void;
  loadingMatches: boolean;
  selectedEvent: string;
}

export function MatchSidebar({
  drawerOpen,
  onCloseDrawer,
  search,
  onSearchChange,
  eventsError,
  matchesError,
  onRetryEvents,
  onRetryMatches,
  matches,
  selectedMatch,
  onSelectMatch,
  loadingMatches,
  selectedEvent,
}: MatchSidebarProps) {
  return (
    <aside
      className={`${
        drawerOpen
          ? "fixed inset-0 z-50 flex bg-hig-scrim lg:static lg:bg-transparent"
          : "hidden lg:flex"
      } w-full shrink-0 lg:w-[340px]`}
    >
      <div className="hig-drawer-panel flex h-full w-[340px] flex-col border-r border-hig-sep-hairline bg-hig-surface p-4">
        <div className="mb-3 flex items-center gap-2">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute top-3.5 left-3.5 h-4 w-4 text-hig-ink-tertiary" />
            <input
              value={search}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Filter matches (Q42, F1, E14…)"
              aria-label="Filter matches"
              className={`h-11 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-inset pl-10 text-[14px] text-hig-ink-primary outline-none focus:border-hig-active ${
                search.length > 0 ? "pr-10" : "pr-3"
              }`}
            />
            {search.length > 0 && (
              <button
                type="button"
                onClick={() => onSearchChange("")}
                aria-label="Clear search"
                title="Clear search"
                className="hig-pressable absolute top-1.5 right-1.5 flex h-8 w-8 items-center justify-center rounded-hig-sm text-hig-ink-tertiary hover:text-hig-ink-primary"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
          <PressableButton
            onClick={onCloseDrawer}
            aria-label="Close match drawer"
            className="flex h-11 w-11 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary lg:hidden"
          >
            <X className="h-4 w-4" />
          </PressableButton>
        </div>

        {eventsError && (
          <div
            role="alert"
            className="mb-3 rounded-hig-tile border border-hig-err-border bg-hig-err-surface p-3 text-[13px] text-hig-err-text"
          >
            <div className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="min-w-0 flex-1">
                <p className="font-semibold">{eventsError}</p>
                <PressableButton
                  onClick={onRetryEvents}
                  className="mt-2 inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-err-border bg-hig-surface px-3 text-[12px] font-semibold text-hig-ink-primary"
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  <span>Retry</span>
                </PressableButton>
              </div>
            </div>
          </div>
        )}

        {matchesError && (
          <div
            role="alert"
            className="mb-3 rounded-hig-tile border border-hig-err-border bg-hig-err-surface p-3 text-[13px] text-hig-err-text"
          >
            <div className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="min-w-0 flex-1">
                <p className="font-semibold">{matchesError}</p>
                <PressableButton
                  onClick={onRetryMatches}
                  className="mt-2 inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-err-border bg-hig-surface px-3 text-[12px] font-semibold text-hig-ink-primary"
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  <span>Retry</span>
                </PressableButton>
              </div>
            </div>
          </div>
        )}

        <div className="flex-1 space-y-2 overflow-y-auto pr-1">
          {matches.map((m) => {
            const isSelected = selectedMatch?.bundle_id === m.bundle_id;
            const logCount = m.files.filter((f) => f.category === "robot_log").length;
            const hootCount = m.files.filter((f) => f.category === "hoot_log").length;
            const dsCount = m.files.filter((f) => f.category === "ds_log").length;
            const videoCount = m.files.filter((f) => f.category === "field_video").length;
            const llCount = m.files.filter((f) => f.category === "limelight_video").length;
            return (
              <PressableButton
                key={m.bundle_id}
                pressedScale={0.985}
                aria-pressed={isSelected}
                onClick={() => onSelectMatch(m)}
                className={`flex w-full items-center gap-3 rounded-hig-tile border p-3.5 text-left ${
                  isSelected
                    ? "border-hig-sep-strong bg-hig-surface-raised shadow-hig-control"
                    : "border-hig-sep-hairline bg-hig-inset/70 hig-hover-row"
                }`}
              >
                {isSelected && (
                  <span
                    aria-hidden="true"
                    className="h-10 w-1 shrink-0 rounded-full bg-hig-brand"
                  />
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[16px] font-extrabold text-hig-ink-primary hig-tabular">
                      {formatMatchDisplayLabel(m)}
                    </span>
                    <span className="font-mono text-[12px] font-semibold text-hig-ink-tertiary hig-tabular">
                      {m.event_code}
                    </span>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px] font-semibold hig-tabular">
                    {logCount > 0 && (
                      <span className="rounded-full border border-hig-ok-border bg-hig-ok-surface px-2 py-0.5 text-hig-ok-text">
                        {logCount} wpilog
                      </span>
                    )}
                    {hootCount > 0 && (
                      <span className="rounded-full border border-hig-warn-border bg-hig-warn-surface px-2 py-0.5 text-hig-warn-text">
                        {hootCount} hoot
                      </span>
                    )}
                    {dsCount > 0 && (
                      <span className="rounded-full border border-hig-sep-subtle bg-hig-control px-2 py-0.5 text-hig-ink-secondary">
                        {dsCount} DS
                      </span>
                    )}
                    {videoCount > 0 && (
                      <span className="rounded-full border border-hig-active-border bg-hig-active-surface px-2 py-0.5 text-hig-active-text">
                        Field video
                      </span>
                    )}
                    {llCount > 0 && (
                      <span className="rounded-full border border-hig-sep-subtle bg-hig-surface-raised px-2 py-0.5 text-hig-ink-primary">
                        {llCount} LL
                      </span>
                    )}
                  </div>
                </div>
                <ChevronRight
                  className={`h-4 w-4 shrink-0 ${
                    isSelected ? "text-hig-brand" : "text-hig-ink-tertiary"
                  }`}
                />
              </PressableButton>
            );
          })}
          {matches.length === 0 && !loadingMatches && !matchesError && (
            <div className="py-10 text-center text-[14px] text-hig-ink-tertiary">
              No matches found in {selectedEvent || "archive"}.
            </div>
          )}
        </div>
      </div>
      <div aria-hidden="true" className="flex-1 lg:hidden" onClick={onCloseDrawer} />
    </aside>
  );
}
