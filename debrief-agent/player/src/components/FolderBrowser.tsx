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
import type {
  DebriefEventItem,
  DebriefHealth,
  DebriefMatchItem,
  VideoSourceEntry,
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
  onRefresh: () => void;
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
    <div className="relative aspect-video w-28 shrink-0 overflow-hidden rounded-xl border border-[#2e2e2e] bg-[#0a0a0a] sm:w-36">
      {thumbnailUrl ? (
        <>
          <img
            data-testid="match-video-thumbnail"
            src={thumbnailUrl}
            alt=""
            className="h-full w-full object-cover"
          />
          <span className="absolute bottom-1 left-1 rounded-md bg-black/80 px-1.5 py-0.5 text-[11px] font-bold leading-none text-[#d4a017]">
            {match.display_name}
          </span>
        </>
      ) : (
        <div className="flex h-full w-full items-center justify-center bg-[#1f1f1f] px-2">
          <span className="text-[18px] font-bold text-[#d4a017]">{match.display_name}</span>
        </div>
      )}
    </div>
  );
}

function SourcePreviewTile({ source, icon: Icon }: { source: VideoSourceEntry; icon: LucideIcon }) {
  const { thumbnailUrl } = useVideoThumbnail(source.playable ? source : null);

  return (
    <div className="relative aspect-video w-36 shrink-0 overflow-hidden rounded-xl border border-[#2e2e2e] bg-[#0a0a0a] sm:w-44">
      {source.playable && thumbnailUrl ? (
        <img
          data-testid="source-video-thumbnail"
          src={thumbnailUrl}
          alt=""
          className="h-full w-full object-cover"
        />
      ) : (
        <div className="flex h-full w-full items-center justify-center bg-[#1f1f1f]">
          <Icon className="h-6 w-6 text-[#d4a017]" />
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
  onRefresh,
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
      ? "Syncing from Cart"
      : health?.link_state === "docked_ready"
        ? "Cart Connected · Synced"
        : health?.link_state === "error"
          ? "Sync Error"
          : "Offline · Local Video";

  const dotColor =
    health?.link_state === "docked_syncing"
      ? "bg-[#d4a017]"
      : health?.link_state === "docked_ready"
        ? "bg-[#1fa34a]"
        : health?.link_state === "error"
          ? "bg-[#ff5a6e]"
          : "bg-[#6b6b6b]";

  const groupedSources = selectedMatch ? groupVideos(selectedMatch.videos) : null;

  return (
    <div
      data-testid="folder-browser"
      className="flex h-dvh flex-col bg-[#0a0a0a] text-[#f5f5f5]"
    >
      {/* Top Bar */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-[#262626] bg-[#141414] px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          {(selectedEvent || selectedMatch) && (
            <button
              type="button"
              data-testid="browser-back-btn"
              onClick={() => {
                if (selectedMatch) onSelectMatch(null);
                else if (selectedEvent) onSelectEvent(null);
              }}
              className="touch-btn mr-1 flex min-h-[48px] items-center gap-2 rounded-xl border border-[#333333] bg-[#1e1e1e] px-3.5 text-[15px] font-semibold text-white hover:bg-[#292929]"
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
              className={`touch-btn flex min-h-[48px] items-center gap-2 rounded-xl px-3 text-[16px] font-bold ${
                !selectedEvent
                  ? "bg-[#262626] text-white"
                  : "text-[#d4d4d4] hover:bg-[#1e1e1e]"
              }`}
            >
              <Folder className="h-5 w-5 text-[#d4a017]" />
              <span>Events</span>
            </button>

            {selectedEvent && (
              <>
                <ChevronRight className="h-4 w-4 text-[#9e9e9e]" />
                <button
                  type="button"
                  data-testid="crumb-event"
                  onClick={() => onSelectMatch(null)}
                  className={`touch-btn flex min-h-[48px] items-center rounded-xl px-3 text-[16px] font-bold ${
                    !selectedMatch
                      ? "bg-[#262626] text-white"
                      : "text-[#d4d4d4] hover:bg-[#1e1e1e]"
                  }`}
                >
                  {selectedEvent}
                </button>
              </>
            )}

            {selectedMatch && (
              <>
                <ChevronRight className="h-4 w-4 text-[#9e9e9e]" />
                <span
                  data-testid="crumb-match"
                  className="flex min-h-[48px] items-center rounded-xl bg-[#d4a017] px-3.5 text-[16px] font-bold text-[#0a0a0a]"
                >
                  {selectedMatch.display_name}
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
              className="touch-btn flex min-h-[48px] items-center gap-2 rounded-xl border border-[#333333] bg-[#1e1e1e] px-3.5 text-[14px] font-semibold text-white hover:bg-[#292929]"
            >
              <SortAsc className="h-4 w-4 text-[#d4a017]" />
              <span>{matchSort === "newest" ? "Newest First" : "Match Order"}</span>
            </button>
          )}

          <button
            type="button"
            data-testid="sync-now-btn"
            disabled={syncing}
            onClick={onSyncNow}
            aria-label="Sync from Cart now"
            className="touch-btn flex min-h-[48px] items-center gap-2 rounded-xl border border-[#333333] bg-[#1e1e1e] px-3.5 text-[14px] font-semibold text-white hover:bg-[#292929] disabled:opacity-60"
          >
            <RefreshCw className={`h-4 w-4 text-[#d4a017] ${syncing ? "animate-spin" : ""}`} />
            <span>{syncing ? "Syncing..." : "Sync"}</span>
          </button>

          <button
            type="button"
            data-testid="refresh-btn"
            onClick={onRefresh}
            aria-label="Refresh folder list"
            className="touch-btn flex min-h-[48px] min-w-[48px] items-center justify-center rounded-xl border border-[#333333] bg-[#1e1e1e] px-3 text-white hover:bg-[#292929]"
          >
            <RefreshCw className={`h-5 w-5 ${loading ? "animate-spin" : ""}`} />
          </button>

          <div
            data-testid="link-status-pill"
            className="flex items-center gap-2 rounded-full border border-[#333333] bg-[#1e1e1e] px-3 py-2 text-[13px] font-medium text-[#d4d4d4]"
          >
            <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${dotColor}`} />
            <span>{syncLabel}</span>
            {freeGb && (
              <span className="tabular-time border-l border-[#333333] pl-2 text-[#9e9e9e]">
                {freeGb}
              </span>
            )}
          </div>
        </div>
      </header>

      {/* Main Folder Scroll Surface */}
      <main className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        {error && (
          <div className="mb-4 rounded-xl border border-[#ff5a6e]/40 bg-[#ff5a6e]/10 px-4 py-3 text-[15px] font-medium text-[#ff5a6e]">
            {error}
          </div>
        )}
        {!error && health?.last_error && (
          <div
            data-testid="sync-error-banner"
            className="mb-4 rounded-xl border border-[#ff5a6e]/40 bg-[#ff5a6e]/10 px-4 py-3 text-[15px] font-medium text-[#ff5a6e]"
          >
            {health.last_error}
          </div>
        )}

        {/* Level 1: Events Folder List */}
        {!selectedEvent && (
          <section className="mx-auto flex max-w-4xl flex-col gap-3">
            {events.length === 0 && !loading ? (
              <div className="flex flex-col items-center justify-center gap-3 rounded-2xl border border-[#262626] bg-[#141414] px-6 py-16 text-center">
                <HardDrive className="h-10 w-10 text-[#6b6b6b]" />
                <p className="text-[20px] font-bold text-white">No match videos stored yet</p>
                <p className="max-w-md text-[15px] text-[#9e9e9e]">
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
                    className="touch-btn flex min-h-[76px] w-full items-center justify-between gap-4 rounded-2xl border border-[#2e2e2e] bg-[#161616] px-5 py-4 text-left hover:border-[#444444] hover:bg-[#1e1e1e]"
                  >
                    <div className="flex items-center gap-4">
                      <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-[#262626]">
                        <FolderOpen className="h-6 w-6 text-[#d4a017]" />
                      </div>
                      <div className="flex flex-col">
                        <div className="flex items-center gap-2.5">
                          <span className="text-[20px] font-bold text-white">{ev.event_dir}</span>
                          {isActive && (
                            <span className="rounded-full bg-[#d4a017] px-2.5 py-0.5 text-[11px] font-bold uppercase text-[#0a0a0a]">
                              Active
                            </span>
                          )}
                        </div>
                        <span className="text-[14px] text-[#9e9e9e]">
                          {ev.match_count} {ev.match_count === 1 ? "match" : "matches"} ·{" "}
                          {ev.video_count} {ev.video_count === 1 ? "video" : "videos"} ·{" "}
                          {formatBytes(ev.total_bytes)}
                        </span>
                      </div>
                    </div>
                    <ChevronRight className="h-6 w-6 shrink-0 text-[#9e9e9e]" />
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
              <div className="rounded-2xl border border-[#262626] bg-[#141414] px-6 py-14 text-center">
                <p className="text-[18px] font-semibold text-white">No matches synced for {selectedEvent}</p>
              </div>
            ) : (
              matches.map((m) => (
                <button
                  key={m.bundle_id}
                  type="button"
                  data-testid={`match-folder-${m.display_name}`}
                  onClick={() => onSelectMatch(m)}
                  className="touch-btn flex min-h-[72px] w-full items-center justify-between gap-4 rounded-2xl border border-[#2e2e2e] bg-[#161616] px-5 py-3.5 text-left hover:border-[#444444] hover:bg-[#1e1e1e]"
                >
                  <div className="flex items-center gap-4">
                    <MatchPreviewTile match={m} />
                    <div className="flex flex-col gap-1">
                      <span className="text-[18px] font-bold text-white">
                        {m.display_name}
                      </span>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {m.videos.map((v) => (
                          <span
                            key={v.relative_path}
                            className="rounded-md bg-[#262626] px-2 py-0.5 text-[12px] font-medium text-[#d4d4d4]"
                          >
                            {v.source_label}
                          </span>
                        ))}
                        {m.video_count === 0 && (
                          <span className="text-[13px] text-[#9e9e9e]">No video clips yet</span>
                        )}
                      </div>
                    </div>
                  </div>
                  <ChevronRight className="h-6 w-6 shrink-0 text-[#9e9e9e]" />
                </button>
              ))
            )}
          </section>
        )}

        {/* Level 3: Video Sources Inside Match (Field Video, Limelight Cameras, Other) */}
        {selectedMatch && groupedSources && (
          <section className="mx-auto flex max-w-4xl flex-col gap-5">
            {(
              [
                { title: "Field Video", items: groupedSources.field, icon: Video },
                { title: "Limelight Cameras", items: groupedSources.limelight, icon: Camera },
                { title: "Other Video Sources", items: groupedSources.other, icon: Film },
              ] as const
            )
              .filter((group) => group.items.length > 0)
              .map((group) => {
                const Icon = group.icon;
                return (
                  <div key={group.title} className="flex flex-col gap-2.5">
                    <h2 className="px-1 text-[13px] font-bold tracking-wider text-[#9e9e9e] uppercase">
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
                        className={`touch-btn flex min-h-[72px] w-full items-center justify-between gap-4 rounded-2xl border px-5 py-4 text-left ${
                          src.playable
                            ? "border-[#2e2e2e] bg-[#161616] hover:border-[#d4a017]/60 hover:bg-[#1e1e1e]"
                            : "cursor-not-allowed border-[#262626] bg-[#121212] opacity-70"
                        }`}
                      >
                        <div className="flex items-center gap-4">
                          <SourcePreviewTile source={src} icon={Icon} />
                          <div className="flex flex-col">
                            <span className="text-[18px] font-bold text-white">
                              {src.source_label}
                            </span>
                            <span className="tabular-time text-[13px] text-[#9e9e9e]">
                              {src.filename} · {formatBytes(src.size_bytes)}
                            </span>
                          </div>
                        </div>

                        {src.playable ? (
                          <span className="rounded-full bg-[#d4a017] px-4 py-1.5 text-[13px] font-bold text-[#0a0a0a]">
                            Play
                          </span>
                        ) : (
                          <span className="rounded-full bg-[#262626] px-3 py-1.5 text-[12px] font-medium text-[#d4d4d4]">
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
              <div className="rounded-2xl border border-[#262626] bg-[#141414] px-6 py-14 text-center">
                <p className="text-[18px] font-semibold text-white">
                  No video clips in {selectedMatch.display_name}
                </p>
              </div>
            )}

            {selectedMatch.has_robot_logs && (
              <div className="rounded-xl border border-[#262626] bg-[#121212] px-4 py-3 text-[13px] text-[#9e9e9e]">
                Robot logs (`.wpilog` / `.hoot`) are saved locally in{" "}
                <span className="font-mono text-[#d4d4d4]">
                  {health?.archive_root ?? "C:\\FRC_DebriefData"}
                  \{selectedMatch.event_dir}\{selectedMatch.display_name}
                </span>{" "}
                for optional review in AdvantageScope.
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  );
}
