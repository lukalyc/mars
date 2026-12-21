import { ArrowLeft, ArrowUpDown, ChevronRight, Play, RefreshCw } from "lucide-react";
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

const ZONES_X = ["8", "7", "6", "5", "4", "3", "2", "1"];
const ZONES_Y = ["F", "E", "D", "C", "B", "A"];

/** Zone references printed around the drawing border. */
function SheetZones() {
  return (
    <div aria-hidden className="contents">
      <div className="zones zones-x top-0">{ZONES_X.map((z) => <span key={z}>{z}</span>)}</div>
      <div className="zones zones-x bottom-0">{ZONES_X.map((z) => <span key={z}>{z}</span>)}</div>
      <div className="zones zones-y left-0">{ZONES_Y.map((z) => <span key={z}>{z}</span>)}</div>
      <div className="zones zones-y right-0">{ZONES_Y.map((z) => <span key={z}>{z}</span>)}</div>
    </div>
  );
}

function MatchView({ match }: { match: DebriefMatchItem }) {
  const { thumbnailUrl } = useVideoThumbnail(pickMatchPreviewSource(match));
  return (
    <div className="view-frame sketch-thin">
      {thumbnailUrl ? (
        <img data-testid="match-video-thumbnail" src={thumbnailUrl} alt="" />
      ) : (
        <div className="view-void" />
      )}
    </div>
  );
}

function SourceCard({
  source,
  main,
  isDocked,
  onPlay,
}: {
  source: VideoSourceEntry;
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
      className={`touch-btn ${main ? "source-main" : "source-aux"}`}
    >
      <div
        className={`view-frame ${
          !source.playable ? "sketch-hidden" : main ? "sketch-thick" : "sketch-thin"
        }`}
      >
        {source.playable && thumbnailUrl ? (
          <img data-testid="source-video-thumbnail" src={thumbnailUrl} alt="" />
        ) : (
          <div className="view-void" />
        )}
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
          <div className={main ? "text-[26px]" : "text-[21px]"}>{source.source_label}</div>
          <div className="text-[15px] break-all text-(--ink-3)">
            {source.filename} · {formatBytes(source.size_bytes)}
          </div>
        </div>
        {source.playable ? (
          <span className="play-tag">
            <Play className="h-4 w-4 fill-current" />
            Play
          </span>
        ) : (
          <span className="text-[16px] text-(--ink-2)">{unavailable}</span>
        )}
      </div>
    </button>
  );
}

/** Wiring sketch for the empty state: shows how to get the first match onto this laptop. */
function DockSketch() {
  return (
    <svg
      viewBox="0 0 520 170"
      className="w-full max-w-[520px]"
      fill="none"
      stroke="currentColor"
      strokeLinecap="round"
      role="img"
      aria-label="Cart Hub connected to this laptop by a USB-C Ethernet cable"
    >
      <g strokeWidth="2">
        <path d="M18 31Q80 29 152 30M150 26Q151 80 150 124M154 120Q90 121 16 120M20 124Q19 70 20 27" />
        <path d="M352 41Q430 39 504 40M500 36Q501 80 500 114M504 110Q430 111 351 110M356 114Q355 70 356 37" />
        <path d="M340 124Q430 122 516 124" />
        <path d="M150 76C200 76 200 98 250 98S310 76 356 76" />
      </g>
      <g strokeWidth="1" opacity="0.65">
        <path d="M32 44H138V106H32ZM368 52H488V99H368Z" />
        <path d="M250 92L268 52H292" />
      </g>
      <g fill="currentColor" stroke="none" fontSize="17" textAnchor="middle">
        <text x="85" y="150">Cart Hub</text>
        <text x="428" y="150">This laptop</text>
        <text x="280" y="42">USB-C Ethernet</text>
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
  const groupedSources = selectedMatch ? groupVideos(selectedMatch.videos) : null;
  const hasFieldVideo = Boolean(groupedSources && groupedSources.field.length > 0);
  const hasAuxVideo = Boolean(
    groupedSources && groupedSources.limelight.length + groupedSources.other.length > 0
  );

  const renderGroup = (title: string, items: VideoSourceEntry[], main: boolean) =>
    items.length > 0 && selectedMatch ? (
      <section key={title} className="source-group">
        <h2>{title}</h2>
        {items.map((src) => (
          <SourceCard
            key={src.relative_path}
            source={src}
            main={main}
            isDocked={isDocked}
            onPlay={() => onPlayVideo(selectedMatch, src)}
          />
        ))}
      </section>
    ) : null;

  return (
    <div data-testid="folder-browser" className="sheet">
      <SheetZones />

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
              className="touch-btn bp-btn sketch-thick"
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
                <span aria-hidden className="text-[22px] text-(--ink-3)">/</span>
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
                <span aria-hidden className="text-[22px] text-(--ink-3)">/</span>
                <span data-testid="crumb-match" className="crumb crumb-current">
                  {matchLabel(selectedMatch)}
                </span>
              </>
            )}
          </nav>
        </div>

        <div className="flex flex-wrap items-center gap-7">
          {selectedEvent && !selectedMatch && (
            <button
              type="button"
              data-testid="sort-toggle-btn"
              onClick={onToggleSort}
              className="touch-btn bp-btn sketch-thin"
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
            className="touch-btn bp-btn sketch-thin"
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
        {error && <div className="redline">{error}</div>}
        {!error && health?.last_error && (
          <div data-testid="sync-error-banner" className="redline">
            {health.last_error}
          </div>
        )}

        {/* Level 1: events, laid out as a drawing index */}
        {!selectedEvent &&
          (events.length === 0 && !loading ? (
            <div className="flex flex-col items-center gap-5 px-6 py-14 text-center">
              <DockSketch />
              <p className="text-[26px]">No match videos stored yet</p>
              <p className="max-w-md text-[18px] text-(--ink-2)">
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
                {events.map((ev) => (
                  <button
                    key={ev.event_dir}
                    type="button"
                    data-testid={`event-folder-${ev.event_dir}`}
                    onClick={() => onSelectEvent(ev.event_dir)}
                    aria-label={`${ev.event_dir}, ${ev.match_count} matches, ${ev.video_count} videos`}
                    className="touch-btn index-row"
                  >
                    <span className="flex min-w-0 items-center gap-4">
                      <span className="truncate text-[28px]">{ev.event_dir}</span>
                      {ev.event_dir === activeEventDir && (
                        <span className="bp-solid px-2.5 py-1.5 text-[15px] leading-none">Active</span>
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
            <p className="py-16 text-center text-[24px]">No matches synced for {selectedEvent}</p>
          ) : (
            <section className="view-grid">
              {matches.map((m) => (
                <button
                  key={m.bundle_id}
                  type="button"
                  data-testid={`match-folder-${m.display_name}`}
                  onClick={() => onSelectMatch(m)}
                  className="touch-btn text-left"
                >
                  <MatchView match={m} />
                  <div className="match-caption">
                    <span className="balloon">{matchLabel(m)}</span>
                    <div className="min-w-0 pt-1">
                      <div className="text-[19px]">{formatDayTime(m.created_at)}</div>
                      <div className="mt-1 text-[16px] leading-snug text-(--ink-2)">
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
              <p className="py-16 text-center text-[24px]">
                No video clips in {matchLabel(selectedMatch)}
              </p>
            )}

            {selectedMatch.has_robot_logs && (
              <p className="mt-10 max-w-[75ch] px-2 text-[16px] leading-relaxed text-(--ink-3)">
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

      <footer className="title-block">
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
