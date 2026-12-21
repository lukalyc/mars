import {
  ArrowLeft,
  Camera,
  ChevronRight,
  Film,
  Folder,
  FolderOpen,
  HardDrive,
  RefreshCw,
  SortAsc,
  Video,
  type LucideIcon,
} from "lucide-react";
import { formatBytes } from "../api";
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

function MatchPreviewTile({ match }: { match: DebriefMatchItem }) {
  const previewSource = pickMatchPreviewSource(match);
  const { thumbnailUrl } = useVideoThumbnail(previewSource);

  return (
    <div className="relative aspect-video w-28 shrink-0 overflow-hidden rounded-md border border-[#2e323d] bg-[#0b0c0f] sm:w-36">
      {thumbnailUrl ? (
        <>
          <img
            data-testid="match-video-thumbnail"
            src={thumbnailUrl}
            alt=""
            className="h-full w-full object-cover"
          />
          <span className="absolute bottom-1 left-1 rounded border border-white/15 bg-black/80 px-1.5 py-0.5 text-[11px] font-bold leading-none text-white">
            {formatMatchDisplayLabel(match.display_name, match.season_year, match.match_type, match.match_number)}
          </span>
        </>
      ) : (
        <div className="flex h-full w-full items-center justify-center bg-[#1c1f26] px-2">
          <span className="text-[18px] font-bold text-white">
            {formatMatchDisplayLabel(match.display_name, match.season_year, match.match_type, match.match_number)}
          </span>
        </div>
      )}
    </div>
  );
}

function SourcePreviewTile({ source, icon: Icon }: { source: VideoSourceEntry; icon: LucideIcon }) {
  const { thumbnailUrl } = useVideoThumbnail(source.playable ? source : null);

  return (
    <div className="relative aspect-video w-36 shrink-0 overflow-hidden rounded-md border border-[#2e323d] bg-[#0b0c0f] sm:w-44">
      {source.playable && thumbnailUrl ? (
        <img
          data-testid="source-video-thumbnail"
          src={thumbnailUrl}
          alt=""
          className="h-full w-full object-cover"
        />
      ) : (
        <div className="flex h-full w-full items-center justify-center bg-[#1c1f26]">
          <Icon className="h-6 w-6 text-[#d4d8e0]" />
        </div>
      )}
    </div>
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

  const dotColor =
    health?.link_state === "docked_syncing"
      ? "bg-white"
      : health?.link_state === "docked_ready"
        ? "bg-[#22c55e]"
        : health?.link_state === "error"
          ? "bg-[#ff5a6e]"
          : "bg-[#6b7280]";

  const groupedSources = selectedMatch ? groupVideos(selectedMatch.videos) : null;

  return (
    <div
      data-testid="folder-browser"
      className="flex h-dvh flex-col bg-[#0b0c0f] text-[#f5f5f5]"
    >
      {/* Top Bar */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b-2 border-[#c8102e] bg-[#12141a] px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          {(selectedEvent || selectedMatch) && (
            <button
              type="button"
              data-testid="browser-back-btn"
              onClick={() => {
                if (selectedMatch) onSelectMatch(null);
                else if (selectedEvent) onSelectEvent(null);
              }}
              className="touch-btn mr-1 flex min-h-[48px] items-center gap-2 rounded-md border border-[#2e323d] bg-[#1c1f26] px-3.5 text-[15px] font-semibold text-white hover:bg-[#262a34]"
            >
              <ArrowLeft className="h-5 w-5" />
              <span>Back</span>
            </button>
          )}

          <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              data-testid="crumb-root"
              onClick={() => {
                onSelectMatch(null);
                onSelectEvent(null);
              }}
              className={`touch-btn flex min-h-[48px] items-center gap-2 rounded-md px-3 text-[16px] font-bold ${
                !selectedEvent
                  ? "bg-[#262a34] text-white"
                  : "text-[#d4d8e0] hover:bg-[#1c1f26]"
              }`}
            >
              <Folder className="h-5 w-5 text-[#d4d8e0]" />
              <span>Events</span>
            </button>

            {selectedEvent && (
              <>
                <ChevronRight className="h-4 w-4 text-[#9aa0ad]" />
                <button
                  type="button"
                  data-testid="crumb-event"
                  onClick={() => onSelectMatch(null)}
                  className={`touch-btn flex min-h-[48px] items-center rounded-md px-3 text-[16px] font-bold ${
                    !selectedMatch
                      ? "bg-[#262a34] text-white"
                      : "text-[#d4d8e0] hover:bg-[#1c1f26]"
                  }`}
                >
                  {selectedEvent}
                </button>
              </>
            )}

            {selectedMatch && (
              <>
                <ChevronRight className="h-4 w-4 text-[#9aa0ad]" />
                <span
                  data-testid="crumb-match"
                  className="flex min-h-[48px] items-center rounded-md bg-white px-3.5 text-[16px] font-bold text-[#0b0c0f]"
                >
                  {formatMatchDisplayLabel(selectedMatch.display_name, selectedMatch.season_year, selectedMatch.match_type, selectedMatch.match_number)}
                </span>
              </>
            )}
          </nav>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          {selectedEvent && !selectedMatch && (
            <button
              type="button"
              data-testid="sort-toggle-btn"
              onClick={onToggleSort}
              className="touch-btn flex min-h-[48px] items-center gap-2 rounded-md border border-[#2e323d] bg-[#1c1f26] px-3.5 text-[14px] font-semibold text-white hover:bg-[#262a34]"
            >
              <SortAsc className="h-4 w-4 text-[#d4d8e0]" />
              <span>{matchSort === "newest" ? "Newest First" : "Match Order"}</span>
            </button>
          )}

          <button
            type="button"
            data-testid="sync-now-btn"
            disabled={syncing}
            onClick={onSyncNow}
            aria-label="Sync from Cart now"
            className="touch-btn flex min-h-[48px] items-center gap-2 rounded-md border border-[#2e323d] bg-[#1c1f26] px-3.5 text-[14px] font-semibold text-white hover:bg-[#262a34] disabled:opacity-60"
          >
            <RefreshCw className={`h-4 w-4 text-[#d4d8e0] ${syncing ? "animate-spin" : ""}`} />
            <span>{syncing ? "Syncing..." : "Sync"}</span>
          </button>

          <div
            data-testid="link-status-pill"
            className="flex min-h-[48px] items-center gap-2 rounded-md border border-[#2e323d] bg-[#1c1f26] px-3.5 py-2 text-[13px] font-medium text-[#d4d8e0]"
          >
            <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${dotColor}`} />
            <span>{syncLabel}</span>
            {freeGb && (
              <span className="tabular-time border-l border-[#2e323d] pl-2.5 text-[#9aa0ad]">
                {freeGb}
              </span>
            )}
          </div>
        </div>
      </header>

      {/* Main Folder Scroll Surface */}
      <main className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        {error && (
          <div className="mb-4 rounded-lg border border-[#ff5a6e]/40 bg-[#ff5a6e]/10 px-4 py-3 text-[15px] font-medium text-[#ff5a6e]">
            {error}
          </div>
        )}
        {!error && health?.last_error && (
          <div
            data-testid="sync-error-banner"
            className="mb-4 rounded-lg border border-[#ff5a6e]/40 bg-[#ff5a6e]/10 px-4 py-3 text-[15px] font-medium text-[#ff5a6e]"
          >
            {health.last_error}
          </div>
        )}

        {/* Level 1: Events Folder List */}
        {!selectedEvent && (
          <section className="mx-auto flex max-w-4xl flex-col gap-3">
            {events.length === 0 && !loading ? (
              <div className="flex flex-col items-center justify-center gap-3 rounded-lg border border-[#272a33] bg-[#12141a] px-6 py-16 text-center">
                <HardDrive className="h-10 w-10 text-[#6b7280]" />
                <p className="text-[20px] font-bold text-white">No match videos stored yet</p>
                <p className="max-w-md text-[15px] text-[#9aa0ad]">
                  Plug into the Cart Hub over USB-C Ethernet after a match to sync video automatically.
                </p>
              </div>
            ) : (
              events.map((ev) => {
                const isActive = ev.event_dir === activeEventDir;
                return (
                  <button
                    key={ev.event_dir}
                    type="button"
                    data-testid={`event-folder-${ev.event_dir}`}
                    onClick={() => onSelectEvent(ev.event_dir)}
                    className="touch-btn flex min-h-[76px] w-full items-center justify-between gap-4 rounded-lg border border-[#272a33] bg-[#15171c] px-5 py-4 text-left hover:border-[#4b5162] hover:bg-[#1c1f26]"
                  >
                    <div className="flex items-center gap-4">
                      <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-md border border-[#2e323d] bg-[#1c1f26]">
                        <FolderOpen className="h-6 w-6 text-[#d4d8e0]" />
                      </div>
                      <div className="flex flex-col">
                        <div className="flex items-center gap-2.5">
                          <span className="text-[20px] font-bold text-white">{ev.event_dir}</span>
                          {isActive && (
                            <span className="rounded bg-[#c8102e] px-2 py-0.5 text-[11px] font-bold uppercase tracking-wide text-white">
                              Active
                            </span>
                          )}
                        </div>
                        <span className="text-[14px] text-[#9aa0ad]">
                          {ev.match_count} {ev.match_count === 1 ? "match" : "matches"} ·{" "}
                          {ev.video_count} {ev.video_count === 1 ? "video" : "videos"} ·{" "}
                          {formatBytes(ev.total_bytes)}
                        </span>
                      </div>
                    </div>
                    <ChevronRight className="h-6 w-6 shrink-0 text-[#9aa0ad]" />
                  </button>
                );
              })
            )}
          </section>
        )}

        {/* Level 2: Match Folders Inside Event */}
        {selectedEvent && !selectedMatch && (
          <section className="mx-auto flex max-w-4xl flex-col gap-3">
            {matches.length === 0 && !loading ? (
              <div className="rounded-lg border border-[#272a33] bg-[#12141a] px-6 py-14 text-center">
                <p className="text-[18px] font-semibold text-white">No matches synced for {selectedEvent}</p>
              </div>
            ) : (
              matches.map((m) => (
                <button
                  key={m.bundle_id}
                  type="button"
                  data-testid={`match-folder-${m.display_name}`}
                  onClick={() => onSelectMatch(m)}
                  className="touch-btn flex min-h-[72px] w-full items-center justify-between gap-4 rounded-lg border border-[#272a33] bg-[#15171c] px-5 py-3.5 text-left hover:border-[#4b5162] hover:bg-[#1c1f26]"
                >
                  <div className="flex items-center gap-4">
                    <MatchPreviewTile match={m} />
                    <div className="flex flex-col gap-1">
                      <span className="text-[18px] font-bold text-white">
                        {formatMatchDisplayLabel(m.display_name, m.season_year, m.match_type, m.match_number)}
                      </span>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {m.videos.map((v) => (
                          <span
                            key={v.relative_path}
                            className="rounded bg-[#232730] px-2 py-0.5 text-[12px] font-medium text-[#d4d8e0]"
                          >
                            {v.source_label}
                          </span>
                        ))}
                        {m.video_count === 0 && (
                          <span className="text-[13px] text-[#9aa0ad]">No video clips yet</span>
                        )}
                      </div>
                    </div>
                  </div>
                  <ChevronRight className="h-6 w-6 shrink-0 text-[#9aa0ad]" />
                </button>
              ))
            )}
          </section>
        )}

        {/* Level 3: Video Sources Inside Match (Field Video, Limelight Video, Other Video) */}
        {selectedMatch && groupedSources && (
          <section className="mx-auto flex max-w-4xl flex-col gap-5">
            {(
              [
                { title: "Field Video", items: groupedSources.field, icon: Video },
                { title: "Limelight Video", items: groupedSources.limelight, icon: Camera },
                { title: "Other Video", items: groupedSources.other, icon: Film },
              ] as const
            )
              .filter((group) => group.items.length > 0)
              .map((group) => {
                const Icon = group.icon;
                return (
                  <div key={group.title} className="flex flex-col gap-2.5">
                    <h2 className="px-1 text-[13px] font-bold tracking-wider text-[#9aa0ad] uppercase">
                      {group.title}
                    </h2>
                    {group.items.map((src) => (
                      <button
                        key={src.relative_path}
                        type="button"
                        data-testid="video-source-card"
                        data-source-label={src.source_label}
                        disabled={!src.playable}
                        onClick={() => {
                          if (src.playable) onPlayVideo(selectedMatch, src);
                        }}
                        className={`touch-btn flex min-h-[72px] w-full items-center justify-between gap-4 rounded-lg border px-5 py-4 text-left ${
                          src.playable
                            ? "border-[#272a33] bg-[#15171c] hover:border-[#4b5162] hover:bg-[#1c1f26]"
                            : "cursor-not-allowed border-[#232730] bg-[#12141a] opacity-70"
                        }`}
                      >
                        <div className="flex items-center gap-4">
                          <SourcePreviewTile source={src} icon={Icon} />
                          <div className="flex flex-col">
                            <span className="text-[18px] font-bold text-white">
                              {src.source_label}
                            </span>
                            <span className="tabular-time text-[13px] text-[#9aa0ad]">
                              {src.filename} · {formatBytes(src.size_bytes)}
                            </span>
                          </div>
                        </div>

                        {src.playable ? (
                          <span className="rounded-md bg-white px-4 py-1.5 text-[13px] font-bold text-[#0b0c0f]">
                            Play
                          </span>
                        ) : (
                          <span className="rounded bg-[#232730] px-3 py-1.5 text-[12px] font-medium text-[#d4d8e0]">
                            {src.is_avi_only
                              ? isDocked
                                ? "Converting on Cart..."
                                : "RAW AVI · Needs Cart MP4"
                              : "Unsupported"}
                          </span>
                        )}
                      </button>
                    ))}
                  </div>
                );
              })}

            {selectedMatch.videos.length === 0 && (
              <div className="rounded-lg border border-[#272a33] bg-[#12141a] px-6 py-14 text-center">
                <p className="text-[18px] font-semibold text-white">
                  No video clips in {formatMatchDisplayLabel(selectedMatch.display_name, selectedMatch.season_year, selectedMatch.match_type, selectedMatch.match_number)}
                </p>
              </div>
            )}

            {selectedMatch.has_robot_logs && (
              <div className="rounded-lg border border-[#272a33] bg-[#12141a] px-4 py-3 text-[13px] text-[#9aa0ad]">
                Robot logs (`.wpilog` / `.hoot`) are saved locally in{" "}
                <span className="font-mono text-[#d4d8e0]">
                  {health?.archive_root ?? "C:\\FRC_DebriefData"}
                  \{selectedMatch.event_dir}\{selectedMatch.display_name}
                </span>{" "}
                for optional review in AdvantageScope.
                {selectedMatch.videos.some((v) => (v.title_card_seconds ?? 0) > 0) && (
                  <> (Field video starts with a 1s title card — first live frame is at 00:01 in AdvantageScope.)</>
                )}
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  );
}
