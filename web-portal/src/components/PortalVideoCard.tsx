import { useState, type ReactEventHandler, type Ref } from "react";
import { AlertCircle, Download, Link2, RefreshCw } from "lucide-react";

export interface PortalVideoCardProps {
  src: string;
  title: string;
  titleClassName?: string;
  downloadHref?: string;
  downloadFilename?: string;
  downloadLabel?: string;
  isSyncTarget?: boolean;
  syncEnabled?: boolean;
  onSelectSyncCamera?: () => void;
  videoRef?: Ref<HTMLVideoElement>;
  onPlay?: ReactEventHandler<HTMLVideoElement>;
  onPause?: ReactEventHandler<HTMLVideoElement>;
  onSeeked?: ReactEventHandler<HTMLVideoElement>;
  onRateChange?: ReactEventHandler<HTMLVideoElement>;
  onTimeUpdate?: ReactEventHandler<HTMLVideoElement>;
  onLoadedMetadata?: ReactEventHandler<HTMLVideoElement>;
  onPlaybackError?: () => void;
  compact?: boolean;
  className?: string;
}

export function PortalVideoCard({
  src,
  title,
  titleClassName = "text-hig-ink-secondary",
  downloadHref,
  downloadFilename,
  downloadLabel = "Download",
  isSyncTarget = false,
  syncEnabled = false,
  onSelectSyncCamera,
  videoRef,
  onPlay,
  onPause,
  onSeeked,
  onRateChange,
  onTimeUpdate,
  onLoadedMetadata,
  onPlaybackError,
  compact = false,
  className = "",
}: PortalVideoCardProps) {
  const [errorSrc, setErrorSrc] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const hasError = errorSrc === src;

  const handleRetry = () => {
    setErrorSrc(null);
    setReloadKey((k) => k + 1);
  };

  return (
    <div
      className={`rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card ${className}`}
    >
      <div
        className={`flex flex-wrap items-center justify-between gap-2 font-mono font-semibold ${
          compact ? "mb-2 px-2 text-[13px]" : "mb-3 px-3 pt-1 text-[14px]"
        }`}
      >
        <span className={`min-w-0 truncate ${titleClassName}`}>{title}</span>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {isSyncTarget && syncEnabled && (
            <span className="shrink-0 rounded-full border border-hig-active-border bg-hig-active-surface px-2 py-0.5 text-[11px] text-hig-active-text">
              Synced
            </span>
          )}
          {!isSyncTarget && onSelectSyncCamera && (
            <button
              type="button"
              onClick={onSelectSyncCamera}
              aria-label={`Sync ${title}`}
              className="hig-pressable hig-hover-surface inline-flex h-8 shrink-0 items-center gap-1.5 rounded-hig-sm border border-hig-sep-subtle bg-hig-inset px-2.5 text-[11px] font-semibold text-hig-ink-secondary hover:text-hig-ink-primary"
            >
              <Link2 className="h-3.5 w-3.5" />
              <span>Sync this camera</span>
            </button>
          )}
          {downloadHref && !hasError && (
            <a
              href={downloadHref}
              download={downloadFilename}
              aria-label={`Download ${title}`}
              className={`hig-pressable hig-hover-surface inline-flex shrink-0 items-center gap-2 border border-hig-sep-subtle bg-hig-surface-raised font-mono font-semibold text-hig-ink-primary hig-tabular ${
                compact
                  ? "h-8 rounded-hig-sm px-2.5 text-[11px]"
                  : "h-11 rounded-hig-control px-4 text-[13px]"
              }`}
            >
              <Download
                className={
                  compact
                    ? "h-3.5 w-3.5 text-hig-ink-secondary"
                    : "h-4 w-4 text-hig-ink-secondary"
                }
              />
              <span>{downloadLabel}</span>
            </a>
          )}
        </div>
      </div>

      {hasError ? (
        <div
          role="alert"
          className="rounded-hig-tile border border-hig-err-border bg-hig-err-surface p-4 text-[13px] text-hig-err-text"
        >
          <div className="flex items-start gap-2.5">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="min-w-0 flex-1">
              <p className="font-semibold">
                Video failed to load or codec unsupported in this browser.
              </p>
              <div className="mt-3 flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={handleRetry}
                  className="hig-pressable inline-flex h-9 items-center gap-1.5 rounded-hig-sm border border-hig-err-border bg-hig-surface-raised px-3 text-[12px] font-semibold text-hig-ink-primary"
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  <span>Retry playback</span>
                </button>
                {downloadHref && (
                  <a
                    href={downloadHref}
                    download={downloadFilename}
                    aria-label={`Download ${title}`}
                    className="hig-pressable inline-flex h-9 items-center gap-1.5 rounded-hig-sm bg-hig-brand px-3 font-mono text-[12px] font-bold text-hig-ink-inverse"
                  >
                    <Download className="h-3.5 w-3.5" />
                    <span>Download</span>
                  </a>
                )}
              </div>
            </div>
          </div>
        </div>
      ) : (
        <video
          key={`${src}:${reloadKey}`}
          ref={videoRef}
          controls
          playsInline
          preload="metadata"
          src={src}
          onError={() => {
            setErrorSrc(src);
            onPlaybackError?.();
          }}
          onPlay={onPlay}
          onPause={onPause}
          onSeeked={onSeeked}
          onRateChange={onRateChange}
          onTimeUpdate={onTimeUpdate}
          onLoadedMetadata={onLoadedMetadata}
          className="w-full rounded-hig-tile bg-black"
        />
      )}
    </div>
  );
}
