import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  Film,
  Pause,
  Play,
  RotateCcw,
  RotateCw,
  Volume2,
  VolumeX,
} from "lucide-react";
import { formatMatchDisplayLabel, type DebriefMatchItem, type VideoSourceEntry } from "../types";
import { ZoomableTimeline } from "./ZoomableTimeline";

interface VideoPlayerProps {
  eventDir: string;
  match: DebriefMatchItem;
  source: VideoSourceEntry;
  onSelectSource: (next: VideoSourceEntry) => void;
  onBack: () => void;
}

const SPEED_OPTIONS = [1, 0.5, 0.25, 2] as const;

export function VideoPlayer({
  eventDir,
  match,
  source,
  onSelectSource,
  onBack,
}: VideoPlayerProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const hideTimerRef = useRef<number | null>(null);
  const wasPlayingBeforeScrubRef = useRef(false);
  const pendingSeekRef = useRef<number | null>(null);

  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [speedIdx, setSpeedIdx] = useState(0);
  const [muted, setMuted] = useState(true);
  const [hudVisible, setHudVisible] = useState(true);
  const [videoError, setVideoError] = useState<string | null>(null);

  const playableSiblings = match.videos.filter((v) => v.playable);
  const playbackRate = SPEED_OPTIONS[speedIdx];

  const clearHideTimer = useCallback(() => {
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
  }, []);

  const scheduleAutoHide = useCallback(
    (playingNow: boolean) => {
      clearHideTimer();
      if (!playingNow) return;
      hideTimerRef.current = window.setTimeout(() => {
        setHudVisible(false);
      }, 4500);
    },
    [clearHideTimer]
  );

  useEffect(() => {
    return () => clearHideTimer();
  }, [clearHideTimer]);

  // Reset timeline state cleanly whenever the selected camera source changes.
  useEffect(() => {
    pendingSeekRef.current = null;
    setIsPlaying(false);
    setCurrentTime(0);
    setDuration(0);
    setVideoError(null);
    setHudVisible(true);
    clearHideTimer();
  }, [source.url, clearHideTimer]);

  useEffect(() => {
    const v = videoRef.current;
    if (v) {
      v.playbackRate = playbackRate;
    }
  }, [playbackRate, source.url]);

  const handleTogglePlay = useCallback(async () => {
    const v = videoRef.current;
    if (!v) return;
    setHudVisible(true);
    if (v.paused || v.ended) {
      try {
        await v.play();
        setIsPlaying(true);
        scheduleAutoHide(true);
      } catch (err) {
        setVideoError(err instanceof Error ? err.message : "Could not start playback");
      }
    } else {
      v.pause();
      setIsPlaying(false);
      clearHideTimer();
    }
  }, [clearHideTimer, scheduleAutoHide]);

  const handleSeek = useCallback((targetTime: number) => {
    const v = videoRef.current;
    if (!v) return;
    const dur = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : duration;
    const clamped = Math.max(0, dur > 0 ? Math.min(dur, targetTime) : Math.max(0, targetTime));
    setCurrentTime(clamped);
    // Avoid canceling in-flight hardware decodes while scrubbing rapidly on ULV CPUs.
    if (v.seeking) {
      pendingSeekRef.current = clamped;
    } else {
      pendingSeekRef.current = null;
      v.currentTime = clamped;
    }
  }, [duration]);

  const handleSkip = useCallback(
    (deltaSeconds: number) => {
      const v = videoRef.current;
      const baseTime = v ? v.currentTime : currentTime;
      const dur = v && Number.isFinite(v.duration) && v.duration > 0 ? v.duration : duration;
      const clamped = Math.max(
        0,
        dur > 0 ? Math.min(dur, baseTime + deltaSeconds) : Math.max(0, baseTime + deltaSeconds)
      );
      pendingSeekRef.current = null;
      if (v) {
        v.currentTime = clamped;
      }
      setCurrentTime(clamped);
      setHudVisible(true);
      scheduleAutoHide(isPlaying);
    },
    [currentTime, duration, isPlaying, scheduleAutoHide]
  );

  const handleSeekStart = useCallback(() => {
    const v = videoRef.current;
    clearHideTimer();
    setHudVisible(true);
    wasPlayingBeforeScrubRef.current = Boolean(v && !v.paused && !v.ended);
    if (v && !v.paused) {
      v.pause();
      setIsPlaying(false);
    }
  }, [clearHideTimer]);

  const handleSeekEnd = useCallback(
    (finalTime: number) => {
      const v = videoRef.current;
      if (v) {
        const dur = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : duration;
        const clamped = Math.max(0, dur > 0 ? Math.min(dur, finalTime) : Math.max(0, finalTime));
        pendingSeekRef.current = null;
        v.currentTime = clamped;
        setCurrentTime(clamped);
      }
      if (wasPlayingBeforeScrubRef.current && v) {
        void v
          .play()
          .then(() => {
            setIsPlaying(true);
            scheduleAutoHide(true);
          })
          .catch((err) => {
            setIsPlaying(false);
            setVideoError(err instanceof Error ? err.message : "Could not resume playback");
          });
      }
    },
    [duration, scheduleAutoHide]
  );

  const handleCycleSpeed = useCallback(() => {
    setSpeedIdx((prev) => (prev + 1) % SPEED_OPTIONS.length);
    setHudVisible(true);
    scheduleAutoHide(isPlaying);
  }, [isPlaying, scheduleAutoHide]);

  const handleToggleMute = useCallback(() => {
    const v = videoRef.current;
    const next = !muted;
    if (v) v.muted = next;
    setMuted(next);
    setHudVisible(true);
    scheduleAutoHide(isPlaying);
  }, [isPlaying, muted, scheduleAutoHide]);

  // Keyboard shortcuts for ThinkPad X12 detachable keyboard.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)
      ) {
        return;
      }
      if (e.code === "Escape") {
        e.preventDefault();
        onBack();
        return;
      }
      if (videoError) return;
      if (e.code === "Space") {
        if (
          target &&
          (target.tagName === "BUTTON" || target.tagName === "A" || target.tagName === "SELECT")
        ) {
          return;
        }
        e.preventDefault();
        void handleTogglePlay();
      } else if (e.code === "ArrowLeft") {
        e.preventDefault();
        handleSkip(-5);
      } else if (e.code === "ArrowRight") {
        e.preventDefault();
        handleSkip(5);
      } else if (e.code === "KeyM") {
        e.preventDefault();
        handleToggleMute();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleSkip, handleToggleMute, handleTogglePlay, onBack, videoError]);

  return (
    <div
      data-testid="video-player-view"
      className="relative flex h-dvh w-screen flex-col items-center justify-center overflow-hidden bg-black"
      onClick={() => {
        const next = !hudVisible;
        setHudVisible(next);
        if (next && isPlaying) scheduleAutoHide(true);
        else clearHideTimer();
      }}
    >
      <video
        ref={videoRef}
        key={source.url}
        src={source.url}
        muted={muted}
        playsInline
        preload="metadata"
        data-testid="debrief-video-element"
        className="h-full w-full object-contain"
        onLoadedMetadata={(e) => {
          const v = e.currentTarget;
          if (Number.isFinite(v.duration) && v.duration > 0) {
            setDuration(v.duration);
          }
        }}
        onDurationChange={(e) => {
          const v = e.currentTarget;
          if (Number.isFinite(v.duration) && v.duration > 0) {
            setDuration(v.duration);
          }
        }}
        onSeeked={(e) => {
          const pending = pendingSeekRef.current;
          if (pending !== null) {
            pendingSeekRef.current = null;
            if (Math.abs(e.currentTarget.currentTime - pending) > 0.05) {
              e.currentTarget.currentTime = pending;
            }
          }
        }}
        onTimeUpdate={(e) => {
          setCurrentTime(e.currentTarget.currentTime);
        }}
        onPlay={() => {
          setIsPlaying(true);
          scheduleAutoHide(true);
        }}
        onPause={() => {
          setIsPlaying(false);
          clearHideTimer();
        }}
        onEnded={() => {
          setIsPlaying(false);
          setHudVisible(true);
          clearHideTimer();
        }}
        onError={(e) => {
          const code = e.currentTarget.error?.code;
          const isMov = source.filename.toLowerCase().endsWith(".mov");
          if (isMov && (code === 3 || code === 4)) {
            setVideoError(
              `Unable to decode ${source.filename}. iPhone HEVC (.mov) requires the Windows HEVC Video Extension or recording in H.264/MP4 mode.`
            );
          } else {
            setVideoError(`Unable to decode ${source.filename}`);
          }
          setHudVisible(true);
        }}
      />

      {videoError && (
        <div
          data-testid="video-error-overlay"
          className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/85 p-6 text-center"
        >
          <Film className="h-10 w-10 text-(--redline)" />
          <p className="max-w-lg text-[20px]">{videoError}</p>
          <div className="flex flex-wrap items-center justify-center gap-3">
            <button
              type="button"
              data-testid="video-retry-btn"
              onClick={(e) => {
                e.stopPropagation();
                setVideoError(null);
                videoRef.current?.load();
              }}
              className="touch-btn bp-btn bp-solid h-14 w-20"
            >
              Retry
            </button>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onBack();
              }}
              className="touch-btn bp-btn line-object"
            >
              Back to {formatMatchDisplayLabel(match.display_name, match.season_year, match.match_type, match.match_number)} files
            </button>
          </div>
        </div>
      )}

      {/* Top HUD bar: Back + Match context + 1-tap camera angle selector */}
      <div
        className={`hud top-0 flex flex-wrap items-center justify-between gap-4 border-b border-(--ink) ${
          hudVisible ? "opacity-100" : "pointer-events-none opacity-0"
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-6">
          <button
            type="button"
            data-testid="player-back-btn"
            onClick={onBack}
            className="touch-btn bp-btn line-object"
          >
            <ArrowLeft className="h-5 w-5" />
            <span>Back</span>
          </button>

          <div className="flex flex-col">
            <span className="text-[18px] leading-tight">
              {formatMatchDisplayLabel(match.display_name, match.season_year, match.match_type, match.match_number)} · {source.source_label}
            </span>
            <span className="mt-0.5 text-[13px] text-(--ink-3)">{eventDir}</span>
          </div>
        </div>

        {/* 1-tap camera angle switching within the same match */}
        {playableSiblings.length > 1 && (
          <div className="flex flex-wrap items-center gap-2" aria-label="Camera angles">
            {playableSiblings.map((item) => {
              const active = item.relative_path === source.relative_path;
              return (
                <button
                  key={item.relative_path}
                  type="button"
                  data-testid="angle-pill"
                  onClick={() => onSelectSource(item)}
                  className={`touch-btn bp-btn ${active ? "bp-solid" : "line-thin"}`}
                >
                  {item.source_label}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Bottom HUD: ZoomableTimeline + iPhone Photos-style transport buttons */}
      <div
        className={`hud bottom-0 flex flex-col gap-3 border-t border-(--ink) ${
          hudVisible ? "opacity-100" : "pointer-events-none opacity-0"
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        <ZoomableTimeline
          key={source.url}
          currentTime={currentTime}
          duration={duration}
          onSeekStart={handleSeekStart}
          onSeek={handleSeek}
          onSeekEnd={handleSeekEnd}
        />

        <div className="relative flex items-center justify-between gap-4 pt-1">
          <div className="flex items-center gap-2">
            <button
              type="button"
              data-testid="speed-toggle-btn"
              onClick={handleCycleSpeed}
              className="touch-btn bp-btn line-thin min-w-[76px]"
            >
              {playbackRate}×
            </button>
          </div>

          <div className="flex items-center gap-3">
            <button
              type="button"
              data-testid="skip-back-5"
              onClick={() => handleSkip(-5)}
              aria-label="Skip back 5 seconds"
              className="touch-btn bp-btn line-thin h-14"
            >
              <RotateCcw className="h-5 w-5" />
              <span className="literal">5s</span>
            </button>

            <button
              type="button"
              data-testid="play-pause-btn"
              onClick={handleTogglePlay}
              aria-label={isPlaying ? "Pause" : "Play"}
              className="touch-btn bp-btn bp-solid h-14 w-20"
            >
              {isPlaying ? (
                <Pause className="h-7 w-7 fill-current" />
              ) : (
                <Play className="ml-0.5 h-7 w-7 fill-current" />
              )}
            </button>

            <button
              type="button"
              data-testid="skip-fwd-5"
              onClick={() => handleSkip(5)}
              aria-label="Skip forward 5 seconds"
              className="touch-btn bp-btn line-thin h-14"
            >
              <span className="literal">5s</span>
              <RotateCw className="h-5 w-5" />
            </button>
          </div>

          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              data-testid="mute-toggle-btn"
              onClick={handleToggleMute}
              aria-label={muted ? "Unmute" : "Mute"}
              className="touch-btn bp-btn line-thin w-14 !px-0"
            >
              {muted ? <VolumeX className="h-5 w-5" /> : <Volume2 className="h-5 w-5" />}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
