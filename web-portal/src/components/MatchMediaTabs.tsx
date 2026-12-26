import type { Ref } from "react";
import { Download } from "lucide-react";
import type { PortalFileEntry, PortalMatchSummary } from "../types";
import {
  encodeLogDownloadPathUrl,
  encodeMediaPathUrl,
  formatBytes,
  formatMatchDisplayLabel,
  isPlayableVideoFile,
  type ActiveTab,
} from "../utils/portalHelpers";
import { PortalVideoCard } from "./PortalVideoCard";

export interface MatchMediaTabsProps {
  activeTab: ActiveTab;
  selectedMatch: PortalMatchSummary;
  fieldVideos: PortalFileEntry[];
  limelightVideos: PortalFileEntry[];
  primarySyncVideo?: PortalFileEntry | null;
  syncVideoElRef?: Ref<HTMLVideoElement>;
  onSyncedVideoLoadedMetadata?: (video: HTMLVideoElement) => void;
  onSyncedVideoError?: () => void;
}

export function MatchMediaTabs({
  activeTab,
  selectedMatch,
  fieldVideos,
  limelightVideos,
  primarySyncVideo,
  syncVideoElRef,
  onSyncedVideoLoadedMetadata,
  onSyncedVideoError,
}: MatchMediaTabsProps) {
  if (activeTab === "field_video") {
    const playableFieldVideos = fieldVideos.filter(isPlayableVideoFile);
    const fieldSyncTarget =
      playableFieldVideos.find(
        (v) => v.relative_path === primarySyncVideo?.relative_path
      ) ??
      playableFieldVideos[0] ??
      null;
    return (
      <div className="space-y-5 p-6">
        {fieldVideos.length === 0 ? (
          <div className="mx-auto max-w-2xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-8 text-center text-[15px] text-hig-ink-tertiary">
            No field-side video uploaded for {formatMatchDisplayLabel(selectedMatch)} yet.
          </div>
        ) : (
          fieldVideos.map((v) => {
            const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
            const mediaUrl = encodeMediaPathUrl(selectedMatch, v.relative_path);
            if (isPlayableVideoFile(v)) {
              const isSyncTarget = fieldSyncTarget?.relative_path === v.relative_path;
              return (
                <PortalVideoCard
                  key={videoKey}
                  src={mediaUrl}
                  title={v.original_filename}
                  titleClassName="text-[14px] text-hig-ink-primary"
                  downloadHref={mediaUrl}
                  downloadFilename={v.original_filename}
                  downloadLabel={formatBytes(v.size_bytes)}
                  videoRef={isSyncTarget ? syncVideoElRef : undefined}
                  onLoadedMetadata={
                    isSyncTarget && onSyncedVideoLoadedMetadata
                      ? (e) => onSyncedVideoLoadedMetadata(e.currentTarget)
                      : undefined
                  }
                  onPlaybackError={isSyncTarget ? onSyncedVideoError : undefined}
                  className="mx-auto max-w-4xl"
                />
              );
            }
            return (
              <div
                key={videoKey}
                className="mx-auto max-w-4xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
              >
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2 px-3 pt-1">
                  <span className="min-w-0 truncate font-mono text-[14px] font-semibold text-hig-ink-primary">
                    {v.original_filename}
                  </span>
                  <a
                    href={mediaUrl}
                    download={v.original_filename}
                    className="hig-pressable hig-hover-surface inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 font-mono text-[13px] font-semibold text-hig-ink-primary hig-tabular"
                  >
                    <Download className="h-4 w-4 text-hig-ink-secondary" />
                    {formatBytes(v.size_bytes)}
                  </a>
                </div>
                <div className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4 text-[14px] text-hig-ink-secondary">
                  Unsupported video format for browser playback — download to view locally.
                </div>
              </div>
            );
          })
        )}
      </div>
    );
  }

  if (activeTab === "limelight") {
    const playableLimelightVideos = limelightVideos.filter(isPlayableVideoFile);
    const limelightSyncTarget =
      playableLimelightVideos.find(
        (v) => v.relative_path === primarySyncVideo?.relative_path
      ) ??
      playableLimelightVideos[0] ??
      null;
    return (
      <div className="space-y-5 p-6">
        {limelightVideos.length === 0 ? (
          <div className="mx-auto max-w-2xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-8 text-center text-[15px] text-hig-ink-tertiary">
            No Limelight clips uploaded for {formatMatchDisplayLabel(selectedMatch)} yet.
          </div>
        ) : (
          limelightVideos.map((v) => {
            const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
            const mediaUrl = encodeMediaPathUrl(selectedMatch, v.relative_path);
            if (isPlayableVideoFile(v)) {
              const isSyncTarget =
                limelightSyncTarget?.relative_path === v.relative_path;
              return (
                <PortalVideoCard
                  key={videoKey}
                  src={mediaUrl}
                  title={v.relative_path}
                  titleClassName="text-[14px] text-hig-active-text"
                  downloadHref={mediaUrl}
                  downloadFilename={v.original_filename}
                  downloadLabel={`Download (${formatBytes(v.size_bytes)})`}
                  videoRef={isSyncTarget ? syncVideoElRef : undefined}
                  onLoadedMetadata={
                    isSyncTarget && onSyncedVideoLoadedMetadata
                      ? (e) => onSyncedVideoLoadedMetadata(e.currentTarget)
                      : undefined
                  }
                  onPlaybackError={isSyncTarget ? onSyncedVideoError : undefined}
                  className="mx-auto max-w-4xl"
                />
              );
            }
            return (
              <div
                key={videoKey}
                className="mx-auto max-w-4xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
              >
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2 px-3 pt-1">
                  <span className="min-w-0 truncate font-mono text-[14px] font-semibold text-hig-active-text">
                    {v.relative_path}
                  </span>
                  <a
                    href={mediaUrl}
                    download={v.original_filename}
                    className="hig-pressable hig-hover-surface inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 font-mono text-[13px] font-semibold text-hig-ink-primary hig-tabular"
                  >
                    <Download className="h-4 w-4 text-hig-ink-secondary" />
                    Download ({formatBytes(v.size_bytes)})
                  </a>
                </div>
                <div className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4 text-[14px] text-hig-ink-secondary">
                  Raw MJPEG `.avi` clip — download to view locally, or wait for Cart Hub FFmpeg `.mp4` transcode.
                </div>
              </div>
            );
          })
        )}
      </div>
    );
  }

  if (activeTab === "files") {
    return (
      <div className="mx-auto max-w-4xl p-6">
        <div className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card">
          {selectedMatch.files.map((f, idx) => {
            const href =
              f.category === "robot_log" ||
              f.category === "hoot_log" ||
              f.category === "ds_log"
                ? encodeLogDownloadPathUrl(selectedMatch, f.relative_path)
                : encodeMediaPathUrl(selectedMatch, f.relative_path);
            return (
              <div
                key={`${selectedMatch.bundle_id}:${f.relative_path}`}
                className={`flex items-center justify-between gap-4 px-4 py-3.5 ${
                  idx < selectedMatch.files.length - 1
                    ? "border-b border-hig-sep-hairline"
                    : ""
                }`}
              >
                <div className="min-w-0">
                  <div className="truncate font-mono text-[15px] font-semibold text-hig-ink-primary">
                    {f.relative_path}
                  </div>
                  <div className="font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                    {f.category} · {formatBytes(f.size_bytes)}
                  </div>
                </div>
                <a
                  href={href}
                  download={f.original_filename}
                  aria-label={`Download ${f.original_filename}`}
                  className="hig-pressable inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control bg-hig-brand px-4 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
                >
                  <Download className="h-4 w-4" />
                  Download
                </a>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  return null;
}
