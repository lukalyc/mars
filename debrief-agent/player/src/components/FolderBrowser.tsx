import type { CSSProperties } from "react";
import { ArrowLeft, ArrowUpDown, ChevronRight, Play, RefreshCw, X } from "lucide-react";
import { formatBytes, formatTimeTenths } from "../api";
import { useVideoThumbnail } from "../thumbnails";
import {
  formatMatchDisplayLabel,
  type DebriefEventItem,
  type DebriefHealth,
  type DebriefMatchItem,
  type VideoSourceEntry,
} from "../types";

interface FolderBrowserProps {
  health: DebriefHealth | null;
  events: DebriefEventItem[];
  activeEventDir: string | null;
  selectedEvent: string | null;
  matches: DebriefMatchItem[];
  selectedMatch: DebriefMatchItem | null;
  matchSort: "newest" | "match";
  loading: boolean;
  syncing: boolean;
  error: string | null;
  dismissedSyncError: string | null;
  onDismissError: () => void;
  onDismissSyncError: (message: string) => void;
  onSelectEvent: (eventDir: string | null) => void;
  onSelectMatch: (match: DebriefMatchItem | null) => void;
  onToggleSort: () => void;
  onSyncNow: () => void;
  onPlayVideo: (match: DebriefMatchItem, source: VideoSourceEntry) => void;
}

function groupVideos(videos: VideoSourceEntry[]) {
  const field = videos.filter((v) => v.source_group === "field");
  const limelight = videos.filter((v) => v.source_group === "limelight");
  const other = videos.filter((v) => v.source_group === "other");
  return { field, limelight, other };
}

function pickMatchPreviewSource(match: DebriefMatchItem): VideoSourceEntry | null {
  const fieldPlayable = match.videos.find((v) => v.playable && v.source_group === "field");
  if (fieldPlayable) return fieldPlayable;
  return match.videos.find((v) => v.playable) ?? null;
}

function matchLabel(match: DebriefMatchItem): string {
  return formatMatchDisplayLabel(
    match.display_name,
    match.season_year,
    match.match_type,
    match.match_number
  );
}

/** Test runs (`include_test_runs`) have long timestamped names that belong in the caption instead. */
function fitsBalloon(match: DebriefMatchItem): boolean {
  return matchLabel(match).length <= 5;
}

function formatDay(iso: string): string {
  return new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" });
}

function formatDayTime(iso: string): string {
  return new Date(iso).toLocaleString([], {
    weekday: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

/** Stagger position for draw-in animations, capped so long lists never feel slow. */
function drawOrder(index: number): CSSProperties {
  return { "--i": Math.min(index, 8) } as CSSProperties;
}

/** Bright stroke that traces a frame's outline once as it is drawn, then fades into the border. */
function FrameTrace() {
  return (
    <svg className="frame-trace" aria-hidden>
      <rect width="100%" height="100%" pathLength={1} />
    </svg>
  );
}

function MatchView({ match }: { match: DebriefMatchItem }) {
  const { thumbnailUrl } = useVideoThumbnail(pickMatchPreviewSource(match));
  return (
    <div className="view-frame line-thin">
      {thumbnailUrl ? (
        <img data-testid="match-video-thumbnail" src={thumbnailUrl} alt="" />
      ) : (
        <div className="view-void" />
      )}
      <FrameTrace />
    </div>
  );
}

function SourceCard({
  source,
  index,
  main,
  isDocked,
  onPlay,
}: {
  source: VideoSourceEntry;
  index: number;
  main: boolean;
  isDocked: boolean;
  onPlay: () => void;
}) {
  const { thumbnailUrl } = useVideoThumbnail(source.playable ? source : null);
  const unavailable = source.is_avi_only
    ? isDocked
      ? "Converting on Cart..."
      : "RAW AVI · Needs Cart MP4"
    : "Unsupported";

  return (
    <button
      type="button"
      data-testid="video-source-card"
      data-source-label={source.source_label}
      disabled={!source.playable}
      onClick={onPlay}
      style={drawOrder(index)}
      className={`touch-btn ${main ? "source-main" : "source-aux"}`}
    >
      <div
        className={`view-frame ${
          !source.playable ? "line-hidden" : main ? "line-object" : "line-thin"
        }`}
      >
        {source.playable && thumbnailUrl ? (
          <img data-testid="source-video-thumbnail" src={thumbnailUrl} alt="" />
        ) : (
          <div className="view-void" />
        )}
        {source.playable && <FrameTrace />}
      </div>
      {main && source.duration_seconds != null && source.duration_seconds > 0 && (
        <div className="dimension tabular-time">
          <i />
          <span>{formatTimeTenths(source.duration_seconds)}</span>
          <i />
        </div>
      )}
      <div className="source-info">
        <div className="min-w-0">
          <div className={main ? "text-[20px]" : "text-[17px]"}>{source.source_label}</div>
          <div className="literal mt-1 text-[14px] break-all text-(--ink-3)">
            {source.filename} · {formatBytes(source.size_bytes)}
          </div>
        </div>
        {source.playable ? (
          <span className="play-tag">
            <Play className="h-4 w-4 fill-current" />
            Play
          </span>
        ) : (
          <span className="text-[14px] text-(--ink-2)">{unavailable}</span>
        )}
      </div>
    </button>
  );
}

/** Wiring diagram for the empty state: shows how to get the first match onto this laptop. */
function DockDiagram() {
  return (
    <svg
      viewBox="0 0 520 170"
      className="w-full max-w-[520px]"
      fill="none"
      stroke="currentColor"
      shapeRendering="geometricPrecision"
      role="img"
      aria-label="Cart Hub connected to this laptop by a USB-C Ethernet cable"
    >
      <path d="M20.5 28.5H150.5V120.5H20.5ZM356.5 38.5H500.5V110.5H356.5ZM340.5 110.5H516.5V116.5H340.5ZM150.5 74.5H356.5" />
      <path opacity="0.5" d="M30.5 38.5H140.5V110.5H30.5ZM364.5 46.5H492.5V102.5H364.5Z" />
      <g stroke="var(--cyan)">
        <path d="M250.5 74.5L268.5 50.5H284.5" />
        <path d="M85.5 16.5V132.5M428.5 26.5V126.5" strokeDasharray="14 4 3 4" />
      </g>
      <circle cx="250.5" cy="74.5" r="3" fill="var(--cyan)" stroke="none" />
      <circle className="cable-pulse" cx="150.5" cy="74.5" r="4" fill="var(--amber)" stroke="none" />
      <g fill="currentColor" stroke="none" fontSize="13" textAnchor="middle">
        <text x="85" y="152">Cart Hub</text>
        <text x="428" y="152">This laptop</text>
        <text x="268" y="38">USB-C Ethernet</text>
      </g>
    </svg>
  );
}

export function FolderBrowser({
  health,
  events,
  activeEventDir,
  selectedEvent,
  matches,
  selectedMatch,
  matchSort,
  loading,
  syncing,
  error,
  dismissedSyncError,
  onDismissError,
  onDismissSyncError,
  onSelectEvent,
  onSelectMatch,
  onToggleSort,
  onSyncNow,
  onPlayVideo,
}: FolderBrowserProps) {
  const freeGb =
    health?.disk_free_bytes != null
      ? `${(health.disk_free_bytes / (1024 * 1024 * 1024)).toFixed(0)} GB free`
      : null;

  const isDocked =
    health?.link_state === "docked_syncing" || health?.link_state === "docked_ready";

  const syncLabel =
    health?.link_state === "docked_syncing"
      ? "Syncing"
      : health?.link_state === "docked_ready"
        ? "Online"
        : health?.link_state === "error"
          ? "Sync Error"
          : "Offline";

  const linkState = health?.link_state ?? "undocked";
  const visibleSyncError =
    health?.last_error && health.last_error !== dismissedSyncError ? health.last_error : null;
  const groupedSources = selectedMatch ? groupVideos(selectedMatch.videos) : null;
  const hasFieldVideo = Boolean(groupedSources && groupedSources.field.length > 0);
  const hasAuxVideo = Boolean(
    groupedSources && groupedSources.limelight.length + groupedSources.other.length > 0
  );

  const renderGroup = (title: string, items: VideoSourceEntry[], main: boolean) =>
    items.length > 0 && selectedMatch ? (
      <section key={title} className="source-group">
        <h2>{title}</h2>
        {items.map((src, index) => (
          <SourceCard
            key={src.relative_path}
            source={src}
            index={index}
            main={main}
            isDocked={isDocked}
            onPlay={() => onPlayVideo(selectedMatch, src)}
          />
        ))}
      </section>
    ) : null;

  return (
    <div data-testid="folder-browser" className="sheet">
      <header className="sheet-head">
        <div className="flex flex-wrap items-center gap-4">
          {selectedEvent && (
            <button
              type="button"
              data-testid="browser-back-btn"
              onClick={() => {
                if (selectedMatch) onSelectMatch(null);
                else onSelectEvent(null);
              }}
              className="touch-btn bp-btn line-object"
            >
              <ArrowLeft className="h-5 w-5" strokeWidth={1.6} />
              Back
            </button>
          )}

          <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1">
            <button
              type="button"
              data-testid="crumb-root"
              onClick={() => {
                onSelectMatch(null);
                onSelectEvent(null);
              }}
              className={`touch-btn crumb ${selectedEvent ? "" : "crumb-current"}`}
            >
              Events
            </button>
            {selectedEvent && (
              <>
                <span aria-hidden className="text-[17px] text-(--ink-3)">/</span>
                <button
                  type="button"
                  data-testid="crumb-event"
                  onClick={() => onSelectMatch(null)}
                  className={`touch-btn crumb ${selectedMatch ? "" : "crumb-current"}`}
                >
                  {selectedEvent}
                </button>
              </>
            )}
            {selectedMatch && (
              <>
                <span aria-hidden className="text-[17px] text-(--ink-3)">/</span>
                <span data-testid="crumb-match" className="crumb crumb-current">
                  {matchLabel(selectedMatch)}
                </span>
              </>
            )}
          </nav>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          {selectedEvent && !selectedMatch && (
            <button
              type="button"
              data-testid="sort-toggle-btn"
              onClick={onToggleSort}
              className="touch-btn bp-btn line-thin"
            >
              <ArrowUpDown className="h-4 w-4" strokeWidth={1.6} />
              {matchSort === "newest" ? "Newest First" : "Match Order"}
            </button>
          )}
          <button
            type="button"
            data-testid="sync-now-btn"
            disabled={syncing}
            onClick={onSyncNow}
            aria-label="Sync from Cart now"
            className="touch-btn bp-btn line-thin"
          >
            <RefreshCw
              className={`h-4 w-4 ${syncing ? "animate-spin" : ""}`}
              strokeWidth={1.6}
            />
            {syncing ? "Syncing..." : "Sync"}
          </button>
        </div>
      </header>

      <main className="sheet-body">
        {error && (
          <div role="alert" className="redline literal flex items-center justify-between gap-4">
            <span className="min-w-0 wrap-anywhere">{error}</span>
            <button
              type="button"
              aria-label="Dismiss error"
              onClick={onDismissError}
              className="touch-btn bp-btn line-thin w-12 shrink-0 !px-0"
            >
              <X className="h-5 w-5" strokeWidth={1.6} />
            </button>
          </div>
        )}
        {!error && visibleSyncError && (
          <div
            role="alert"
            data-testid="sync-error-banner"
            className="redline literal flex items-center justify-between gap-4"
          >
            <span className="min-w-0 wrap-anywhere">{visibleSyncError}</span>
            <button
              type="button"
              aria-label="Dismiss error"
              onClick={() => onDismissSyncError(visibleSyncError)}
              className="touch-btn bp-btn line-thin w-12 shrink-0 !px-0"
            >
              <X className="h-5 w-5" strokeWidth={1.6} />
            </button>
          </div>
        )}

        {/* Level 1: events, laid out as a drawing index */}
        {!selectedEvent &&
          (events.length === 0 && !loading ? (
            <div className="flex flex-col items-center gap-5 px-6 py-14 text-center">
              <DockDiagram />
              <p className="text-[20px]">No match videos stored yet</p>
              <p className="literal max-w-md text-[17px] text-(--ink-2)">
                Plug into the Cart Hub over USB-C Ethernet after a match to sync video automatically.
              </p>
            </div>
          ) : (
            events.length > 0 && (
              <section>
                <div className="index-row index-head" aria-hidden>
                  <span>Event</span>
                  <span className="index-num">Matches</span>
                  <span className="index-num">Videos</span>
                  <span className="index-num index-wide">Size</span>
                  <span className="index-num index-wide">Last match</span>
                  <span />
                </div>
                {events.map((ev, index) => (
                  <button
                    key={ev.event_dir}
                    type="button"
                    data-testid={`event-folder-${ev.event_dir}`}
                    onClick={() => onSelectEvent(ev.event_dir)}
                    aria-label={`${ev.event_dir}${ev.event_dir === activeEventDir ? ", active" : ""}, ${ev.match_count} matches, ${ev.video_count} videos`}
                    style={drawOrder(index)}
                    className="touch-btn index-row"
                  >
                    <span className="flex min-w-0 items-center gap-4">
                      <span className="truncate text-[21px]">{ev.event_dir}</span>
                      {ev.event_dir === activeEventDir && (
                        <span className="border border-(--amber) text-(--amber) px-2 py-1 text-[12px] leading-none">Active</span>
                      )}
                    </span>
                    <span className="index-num">{ev.match_count}</span>
                    <span className="index-num">{ev.video_count}</span>
                    <span className="index-num index-wide">{formatBytes(ev.total_bytes)}</span>
                    <span className="index-num index-wide">{formatDay(ev.latest_match_at)}</span>
                    <ChevronRight className="h-6 w-6" strokeWidth={1.4} />
                  </button>
                ))}
              </section>
            )
          ))}

        {/* Level 2: matches, each a view called out by a numbered balloon */}
        {selectedEvent &&
          !selectedMatch &&
          (matches.length === 0 && !loading ? (
            <p className="py-16 text-center text-[18px]">No matches synced for {selectedEvent}</p>
          ) : (
            <section className="view-grid">
              {matches.map((m, index) => (
                <button
                  key={m.bundle_id}
                  type="button"
                  data-testid={`match-folder-${m.display_name}`}
                  onClick={() => onSelectMatch(m)}
                  style={drawOrder(index)}
                  className="touch-btn text-left"
                >
                  <MatchView match={m} />
                  <div className="match-caption">
                    <span className="balloon">
                      <svg aria-hidden viewBox="0 0 56 56">
                        <circle cx="28" cy="28" r="27.5" pathLength={1} />
                      </svg>
                      {fitsBalloon(m) ? matchLabel(m) : "Test"}
                    </span>
                    <div className="min-w-0 pt-1">
                      {!fitsBalloon(m) && (
                        <div className="literal mb-1 text-[15px] wrap-anywhere">{matchLabel(m)}</div>
                      )}
                      <div className="text-[15px]">{formatDayTime(m.created_at)}</div>
                      <div className="mt-1.5 text-[13px] leading-relaxed text-(--ink-3)">
                        {m.videos.length > 0
                          ? m.videos.map((v) => v.source_label).join(", ")
                          : "No video clips yet"}
                      </div>
                    </div>
                  </div>
                </button>
              ))}
            </section>
          ))}

        {/* Level 3: field video as the main view, other cameras as auxiliary views */}
        {selectedMatch && groupedSources && (
          <>
            <div className="source-sheet" data-split={hasFieldVideo && hasAuxVideo}>
              {renderGroup("Field Video", groupedSources.field, true)}
              {hasAuxVideo && (
                <div className="flex flex-col gap-10">
                  {renderGroup("Limelight Video", groupedSources.limelight, false)}
                  {renderGroup("Other Video", groupedSources.other, false)}
                </div>
              )}
            </div>

            {selectedMatch.videos.length === 0 && (
              <p className="py-16 text-center text-[18px]">
                No video clips in {matchLabel(selectedMatch)}
              </p>
            )}

            {selectedMatch.has_robot_logs && (
              <p className="mt-10 max-w-[75ch] px-2 text-[14px] literal leading-relaxed text-(--ink-3)">
                Note: robot logs (.wpilog / .hoot) are saved locally in{" "}
                <span className="wrap-anywhere text-(--ink-2)">
                  {health?.archive_root ?? "C:\\FRC_DebriefData"}
                  \{selectedMatch.event_dir}\{selectedMatch.display_name}
                </span>{" "}
                for optional review in AdvantageScope.
                {selectedMatch.videos.some((v) => (v.title_card_seconds ?? 0) > 0) && (
                  <> Field video starts with a 1s title card, so the first live frame is at 00:01.</>
                )}
              </p>
            )}
          </>
        )}
      </main>

      <footer
        className="title-block"
        data-syncing={syncing || linkState === "docked_syncing"}
      >
        <div className="title-cell">
          <small>Team 118 MARS</small>
          <span>Match Debrief</span>
        </div>
        {health && (
          <div className="title-cell">
            <small>Laptop</small>
            <span>{health.label}</span>
          </div>
        )}
        {freeGb && (
          <div className="title-cell tabular-time">
            <small>Storage</small>
            <span>{freeGb}</span>
          </div>
        )}
        <div data-testid="link-status-pill" className="title-cell min-w-[150px]">
          <small>Cart link</small>
          <span
            className={`flex items-center gap-2.5 ${linkState === "error" ? "text-(--redline)" : ""}`}
          >
            <span className="lamp" data-state={linkState} />
            {syncLabel}
          </span>
        </div>
      </footer>
    </div>
  );
}
