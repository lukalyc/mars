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
import type { DebriefMatchItem, VideoSourceEntry } from "../types";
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
          <Film className="h-10 w-10 text-[#ff5a6e]" />
          <p className="max-w-lg text-[18px] font-semibold text-white">{videoError}</p>
          <div className="flex flex-wrap items-center justify-center gap-3">
            <button
              type="button"
              data-testid="video-retry-btn"
              onClick={(e) => {
                e.stopPropagation();
                setVideoError(null);
                videoRef.current?.load();
              }}
              className="touch-btn min-h-[48px] rounded-xl bg-[#d4a017] px-5 text-[15px] font-bold text-[#0a0a0a]"
            >
              Retry
            </button>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onBack();
              }}
              className="touch-btn min-h-[48px] rounded-xl bg-[#292929] px-5 text-[15px] font-semibold text-white"
            >
              Back to {match.display_name} files
            </button>
          </div>
        </div>
      )}

      {/* Top HUD bar: Back + Match context + 1-tap camera source pills */}
      <div
        className={`absolute top-0 right-0 left-0 z-20 flex flex-wrap items-center justify-between gap-3 bg-gradient-to-b from-black/85 via-black/55 to-transparent px-4 pt-3 pb-6 transition-opacity duration-150 ${
          hudVisible ? "opacity-100" : "pointer-events-none opacity-0"
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-3">
          <button
            type="button"
            data-testid="player-back-btn"
            onClick={onBack}
            className="touch-btn flex min-h-[48px] items-center gap-2 rounded-xl border border-white/20 bg-[#1e1e1e]/95 px-4 text-[15px] font-semibold text-white hover:bg-[#292929]"
          >
            <ArrowLeft className="h-5 w-5" />
            <span>Back</span>
          </button>

          <div className="flex flex-col">
            <span className="text-[18px] font-bold leading-tight text-white">
              {match.display_name} · {source.source_label}
            </span>
            <span className="text-[12px] text-[#d4d4d4]">{eventDir}</span>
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
                  className={`touch-btn min-h-[44px] rounded-full border px-4 text-[14px] font-semibold ${
                    active
                      ? "border-[#d4a017] bg-[#d4a017] text-[#0a0a0a]"
                      : "border-white/20 bg-[#1e1e1e]/90 text-white hover:bg-[#292929]"
                  }`}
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
        className={`absolute right-0 bottom-0 left-0 z-20 flex flex-col gap-3 bg-gradient-to-t from-black/95 via-black/75 to-transparent px-5 pt-8 pb-5 transition-opacity duration-150 ${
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
              className="touch-btn min-h-[48px] min-w-[64px] rounded-xl border border-white/20 bg-[#1e1e1e] px-3 text-[14px] font-bold text-white"
            >
              {playbackRate}×
            </button>
          </div>

          <div className="flex items-center gap-4">
            <button
              type="button"
              data-testid="skip-back-5"
              onClick={() => handleSkip(-5)}
              aria-label="Skip back 5 seconds"
              className="touch-btn flex h-14 min-w-[68px] items-center justify-center gap-1 rounded-2xl border border-white/20 bg-[#1e1e1e] px-3.5 text-[15px] font-bold text-white hover:bg-[#292929]"
            >
              <RotateCcw className="h-5 w-5" />
              <span>5s</span>
            </button>

            <button
              type="button"
              data-testid="play-pause-btn"
              onClick={handleTogglePlay}
              aria-label={isPlaying ? "Pause" : "Play"}
              className="touch-btn flex h-16 w-16 items-center justify-center rounded-full bg-white text-[#0a0a0a] shadow-lg hover:bg-[#f0f0f0]"
            >
              {isPlaying ? (
                <Pause className="h-8 w-8 fill-current" />
              ) : (
                <Play className="ml-0.5 h-8 w-8 fill-current" />
              )}
            </button>

            <button
              type="button"
              data-testid="skip-fwd-5"
              onClick={() => handleSkip(5)}
              aria-label="Skip forward 5 seconds"
              className="touch-btn flex h-14 min-w-[68px] items-center justify-center gap-1 rounded-2xl border border-white/20 bg-[#1e1e1e] px-3.5 text-[15px] font-bold text-white hover:bg-[#292929]"
            >
              <span>5s</span>
              <RotateCw className="h-5 w-5" />
            </button>
          </div>

          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              data-testid="mute-toggle-btn"
              onClick={handleToggleMute}
              aria-label={muted ? "Unmute" : "Mute"}
              className="touch-btn flex h-12 w-12 items-center justify-center rounded-xl border border-white/20 bg-[#1e1e1e] text-white"
            >
              {muted ? <VolumeX className="h-5 w-5" /> : <Volume2 className="h-5 w-5" />}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
