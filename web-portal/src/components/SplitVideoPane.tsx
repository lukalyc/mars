import type { Ref } from "react";
import { Link2, RotateCcw, Unlink2 } from "lucide-react";
import { PressableButton } from "../motion/spring";
import type { PortalFileEntry, PortalMatchSummary } from "../types";
import {
  encodeMediaPathUrl,
  formatBytes,
  isPlayableVideoFile,
} from "../utils/portalHelpers";
import { PortalVideoCard } from "./PortalVideoCard";

export interface SplitVideoPaneProps {
  selectedMatch: PortalMatchSummary;
  selectedLogPath: string;
  fieldVideos: PortalFileEntry[];
  limelightVideos: PortalFileEntry[];
  playableVideos: PortalFileEntry[];
  primarySyncVideo: PortalFileEntry | null;
  syncEnabled: boolean;
  onToggleSync: () => void;
  onSelectSyncCamera: (relativePath: string) => void;
  offsetDraft: string;
  onOffsetDraftChange: (value: string) => void;
  onOffsetDraftBlur: () => void;
  videoOffsetSec: number;
  defaultVideoOffset: number;
  onNudgeOffset: (delta: number) => void;
  onResetOffset: () => void;
  syncVideoElRef: Ref<HTMLVideoElement>;
  onPushVideoState: (
    video: HTMLVideoElement | null,
    options?: { bypassThrottle?: boolean; bypassCooldown?: boolean }
  ) => void;
  onSyncedVideoLoadedMetadata: (video: HTMLVideoElement) => void;
}

export function SplitVideoPane({
  selectedMatch,
  selectedLogPath,
  fieldVideos,
  limelightVideos,
  playableVideos,
  primarySyncVideo,
  syncEnabled,
  onToggleSync,
  onSelectSyncCamera,
  offsetDraft,
  onOffsetDraftChange,
  onOffsetDraftBlur,
  videoOffsetSec,
  defaultVideoOffset,
  onNudgeOffset,
  onResetOffset,
  syncVideoElRef,
  onPushVideoState,
  onSyncedVideoLoadedMetadata,
}: SplitVideoPaneProps) {
  const playableFieldVideos = fieldVideos.filter(isPlayableVideoFile);
  const playableLimelightVideos = limelightVideos.filter(isPlayableVideoFile);
  const hasPlayableVideos =
    playableFieldVideos.length > 0 || playableLimelightVideos.length > 0;

  return (
    <div className="space-y-4 overflow-y-auto p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-mono text-[12px] font-bold uppercase tracking-[0.08em] text-hig-ink-tertiary">
          Field &amp; Limelight Video
        </h3>
        {playableVideos.length > 0 && selectedLogPath && (
          <div className="flex flex-wrap items-center gap-2 rounded-hig-tile border border-hig-sep-hairline bg-hig-surface p-2">
            <select
              aria-label="Synced camera"
              value={primarySyncVideo?.relative_path ?? ""}
              onChange={(e) => onSelectSyncCamera(e.target.value)}
              className="h-8 max-w-[200px] rounded-hig-sm border border-hig-sep-subtle bg-hig-inset px-2 font-mono text-[11px] font-semibold text-hig-ink-primary outline-none focus:border-hig-active"
            >
              {playableVideos.map((v) => (
                <option key={v.relative_path} value={v.relative_path}>
                  {v.category === "field_video" ? v.original_filename : v.relative_path}
                </option>
              ))}
            </select>
            <PressableButton
              onClick={onToggleSync}
              aria-pressed={syncEnabled}
              className={`inline-flex h-8 items-center gap-1.5 rounded-hig-sm border px-2.5 text-[12px] font-semibold ${
                syncEnabled
                  ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                  : "border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary"
              }`}
            >
              {syncEnabled ? (
                <Link2 className="h-3.5 w-3.5" />
              ) : (
                <Unlink2 className="h-3.5 w-3.5" />
              )}
              <span>Sync video ↔ telemetry</span>
            </PressableButton>
            <div className="flex items-center gap-1 font-mono text-[11px] hig-tabular">
              {([-0.5, -0.1, 0.1, 0.5] as const).map((delta) => (
                <button
                  key={delta}
                  type="button"
                  onClick={() => onNudgeOffset(delta)}
                  className="hig-pressable h-8 rounded-hig-sm border border-hig-sep-subtle bg-hig-inset px-2 font-semibold text-hig-ink-secondary hover:text-hig-ink-primary"
                >
                  {delta > 0 ? `+${delta}s` : `${delta}s`}
                </button>
              ))}
              <input
                type="text"
                inputMode="decimal"
                value={offsetDraft}
                aria-label="Video offset in seconds"
                onChange={(e) => onOffsetDraftChange(e.target.value)}
                onBlur={onOffsetDraftBlur}
                className="h-8 w-16 rounded-hig-sm border border-hig-sep-subtle bg-hig-inset px-1.5 text-right text-hig-ink-primary outline-none focus:border-hig-active"
              />
              <button
                type="button"
                title={`Reset offset to ${defaultVideoOffset}s (current: ${videoOffsetSec}s)`}
                aria-label="Reset video offset"
                onClick={onResetOffset}
                className="hig-pressable inline-flex h-8 w-8 items-center justify-center rounded-hig-sm border border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary hover:text-hig-ink-primary"
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}
      </div>

      {!hasPlayableVideos ? (
        <div className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-8 text-center text-[15px] text-hig-ink-tertiary">
          No browser-playable video clips in this match yet.
        </div>
      ) : (
        <>
          {playableFieldVideos.map((v) => {
            const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
            const mediaUrl = encodeMediaPathUrl(selectedMatch, v.relative_path);
            const isSyncTarget = primarySyncVideo?.relative_path === v.relative_path;
            return (
              <PortalVideoCard
                key={videoKey}
                compact
                src={mediaUrl}
                title={v.original_filename}
                titleClassName="text-hig-ink-secondary"
                downloadHref={mediaUrl}
                downloadFilename={v.original_filename}
                downloadLabel={formatBytes(v.size_bytes)}
                isSyncTarget={isSyncTarget}
                syncEnabled={syncEnabled}
                onSelectSyncCamera={
                  !isSyncTarget ? () => onSelectSyncCamera(v.relative_path) : undefined
                }
                videoRef={isSyncTarget ? syncVideoElRef : undefined}
                onPlay={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onPause={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onSeeked={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onRateChange={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onTimeUpdate={
                  isSyncTarget ? (e) => onPushVideoState(e.currentTarget) : undefined
                }
                onLoadedMetadata={
                  isSyncTarget
                    ? (e) => onSyncedVideoLoadedMetadata(e.currentTarget)
                    : undefined
                }
              />
            );
          })}
          {playableLimelightVideos.map((v) => {
            const videoKey = `${selectedMatch.bundle_id}:${v.relative_path}`;
            const mediaUrl = encodeMediaPathUrl(selectedMatch, v.relative_path);
            const isSyncTarget = primarySyncVideo?.relative_path === v.relative_path;
            return (
              <PortalVideoCard
                key={videoKey}
                compact
                src={mediaUrl}
                title={v.relative_path}
                titleClassName="text-hig-active-text"
                downloadHref={mediaUrl}
                downloadFilename={v.original_filename}
                downloadLabel={formatBytes(v.size_bytes)}
                isSyncTarget={isSyncTarget}
                syncEnabled={syncEnabled}
                onSelectSyncCamera={
                  !isSyncTarget ? () => onSelectSyncCamera(v.relative_path) : undefined
                }
                videoRef={isSyncTarget ? syncVideoElRef : undefined}
                onPlay={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onPause={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onSeeked={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onRateChange={
                  isSyncTarget
                    ? (e) => onPushVideoState(e.currentTarget, { bypassThrottle: true })
                    : undefined
                }
                onTimeUpdate={
                  isSyncTarget ? (e) => onPushVideoState(e.currentTarget) : undefined
                }
                onLoadedMetadata={
                  isSyncTarget
                    ? (e) => onSyncedVideoLoadedMetadata(e.currentTarget)
                    : undefined
                }
              />
            );
          })}
        </>
      )}
    </div>
  );
}
