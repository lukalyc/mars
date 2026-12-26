import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
  type TouchEvent as ReactTouchEvent,
} from "react";
import { ChevronLeft, ChevronRight, ZoomIn, ZoomOut } from "lucide-react";
import { formatTimeTenths } from "../api";
import { phaseIndexAt, type MatchPhase } from "../matchSchedule";

export type ZoomLevel = 1 | 4 | 10;

interface ZoomableTimelineProps {
  currentTime: number;
  duration: number;
  /** Where the match starts in this video, if marked. */
  startMark?: number;
  phases: MatchPhase[];
  onJump: (seconds: number) => void;
  onSeekStart?: () => void;
  onSeek: (seconds: number) => void;
  onSeekEnd?: (seconds: number) => void;
}

function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

function computeAnchoredZoomWindow(
  anchorTime: number,
  anchorFraction: number,
  duration: number,
  zoom: ZoomLevel
): { start: number; end: number } {
  if (duration <= 0 || zoom === 1) {
    return { start: 0, end: Math.max(duration, 0) };
  }
  const targetSpan = Math.min(duration, Math.max(4, duration / zoom));
  const frac = clamp(anchorFraction, 0, 1);
  let start = anchorTime - frac * targetSpan;
  let end = start + targetSpan;
  if (start < 0) {
    start = 0;
    end = Math.min(duration, targetSpan);
  }
  if (end > duration) {
    end = duration;
    start = Math.max(0, duration - targetSpan);
  }
  return { start, end };
}

function computeZoomWindow(
  centerTime: number,
  duration: number,
  zoom: ZoomLevel
): { start: number; end: number } {
  return computeAnchoredZoomWindow(centerTime, 0.5, duration, zoom);
}

function distanceBetweenTouches(t1: { clientX: number; clientY: number }, t2: { clientX: number; clientY: number }): number {
  const dx = t1.clientX - t2.clientX;
  const dy = t1.clientY - t2.clientY;
  return Math.hypot(dx, dy);
}

export function ZoomableTimeline({
  currentTime,
  duration,
  startMark,
  phases,
  onJump,
  onSeekStart,
  onSeek,
  onSeekEnd,
}: ZoomableTimelineProps) {
  const [zoom, setZoom] = useState<ZoomLevel>(1);
  const [isDragging, setIsDragging] = useState(false);
  const [previewTime, setPreviewTime] = useState<number | null>(null);

  const trackRef = useRef<HTMLDivElement | null>(null);
  const dragStartPosRef = useRef<{ x: number; y: number } | null>(null);
  const dragWindowRef = useRef<{ start: number; end: number } | null>(null);
  const activePointerIdRef = useRef<number | null>(null);
  const isPinchingRef = useRef(false);
  const holdTimerRef = useRef<number | null>(null);
  const activeZoomRef = useRef<ZoomLevel>(1);
  const pinchStartDistRef = useRef<number | null>(null);
  const pinchStartZoomRef = useRef<ZoomLevel>(1);
  const lastRafSeekRef = useRef<number>(0);
  const lastPointerXRef = useRef<number>(0);

  activeZoomRef.current = zoom;

  const displayedTime = previewTime ?? currentTime;

  // Idle precision window follows currentTime cleanly; active drag locks window so scrubbing is linear.
  const activeWindow = useMemo(() => {
    if (isDragging && dragWindowRef.current) {
      return dragWindowRef.current;
    }
    return computeZoomWindow(displayedTime, duration, zoom);
  }, [displayedTime, duration, isDragging, zoom]);

  const clearHoldTimer = useCallback(() => {
    if (holdTimerRef.current !== null) {
      window.clearTimeout(holdTimerRef.current);
      holdTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => clearHoldTimer();
  }, [clearHoldTimer]);

  const clientXToFraction = useCallback((clientX: number): number => {
    const el = trackRef.current;
    if (!el) return 0.5;
    const rect = el.getBoundingClientRect();
    return clamp((clientX - rect.left) / Math.max(1, rect.width), 0, 1);
  }, []);

  const positionToTime = useCallback(
    (clientX: number, win: { start: number; end: number }): number => {
      if (duration <= 0) return 0;
      const span = Math.max(0.05, win.end - win.start);
      const frac = clientXToFraction(clientX);
      return clamp(win.start + frac * span, 0, duration);
    },
    [clientXToFraction, duration]
  );

  const emitThrottledSeek = useCallback(
    (nextTime: number, immediate = false) => {
      setPreviewTime(nextTime);
      const now = performance.now();
      if (immediate || now - lastRafSeekRef.current >= 32) {
        lastRafSeekRef.current = now;
        onSeek(nextTime);
      }
    },
    [onSeek]
  );

  const promoteZoom = useCallback(
    (nextZoom: ZoomLevel, anchorTime: number, anchorFraction = 0.5) => {
      setZoom(nextZoom);
      activeZoomRef.current = nextZoom;
      dragWindowRef.current = computeAnchoredZoomWindow(anchorTime, anchorFraction, duration, nextZoom);
    },
    [duration]
  );

  const handleCycleZoom = useCallback(() => {
    const nextZoom: ZoomLevel = zoom === 1 ? 4 : zoom === 4 ? 10 : 1;
    setZoom(nextZoom);
    activeZoomRef.current = nextZoom;
    dragWindowRef.current = computeZoomWindow(displayedTime, duration, nextZoom);
  }, [displayedTime, duration, zoom]);

  const handlePointerDown = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      if (duration <= 0) return;
      if (e.pointerType === "mouse" && e.button !== 0) return;
      if (isPinchingRef.current || activePointerIdRef.current !== null) return;

      e.stopPropagation();
      activePointerIdRef.current = e.pointerId;
      e.currentTarget.setPointerCapture(e.pointerId);

      const initialWin = computeZoomWindow(currentTime, duration, activeZoomRef.current);
      dragWindowRef.current = initialWin;
      dragStartPosRef.current = { x: e.clientX, y: e.clientY };
      lastPointerXRef.current = e.clientX;
      setIsDragging(true);
      onSeekStart?.();

      const nextTime = positionToTime(e.clientX, initialWin);
      emitThrottledSeek(nextTime, true);

      clearHoldTimer();
      if (activeZoomRef.current === 1) {
        // iPhone Photos press-and-hold gesture (~350ms) expands into zoomed precision scrubber.
        holdTimerRef.current = window.setTimeout(() => {
          const liveX = lastPointerXRef.current;
          const liveFrac = clientXToFraction(liveX);
          const anchor = positionToTime(liveX, dragWindowRef.current ?? initialWin);
          promoteZoom(4, anchor, liveFrac);
        }, 350);
      }
    },
    [
      clearHoldTimer,
      clientXToFraction,
      currentTime,
      duration,
      emitThrottledSeek,
      onSeekStart,
      positionToTime,
      promoteZoom,
    ]
  );

  const handlePointerMove = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      if (!isDragging || isPinchingRef.current || duration <= 0) return;
      if (e.pointerId !== activePointerIdRef.current) return;
      e.stopPropagation();
      lastPointerXRef.current = e.clientX;

      const startPos = dragStartPosRef.current;
      if (startPos) {
        const dx = Math.abs(e.clientX - startPos.x);
        const dy = e.clientY - startPos.y;
        if (dx > 12) {
          clearHoldTimer();
        }
        // iPhone Photos drag-up gesture (>28px above bar) expands scrubber zoom smoothly
        // anchored at the user's current finger fraction so playhead never jumps.
        const fingerFrac = clientXToFraction(e.clientX);
        if (dy <= -28 && activeZoomRef.current === 1) {
          clearHoldTimer();
          const anchor = positionToTime(e.clientX, dragWindowRef.current ?? activeWindow);
          promoteZoom(4, anchor, fingerFrac);
        } else if (dy <= -64 && activeZoomRef.current === 4) {
          const anchor = positionToTime(e.clientX, dragWindowRef.current ?? activeWindow);
          promoteZoom(10, anchor, fingerFrac);
        }
      }

      const win = dragWindowRef.current ?? activeWindow;
      const nextTime = positionToTime(e.clientX, win);
      emitThrottledSeek(nextTime);
    },
    [
      activeWindow,
      clearHoldTimer,
      clientXToFraction,
      duration,
      emitThrottledSeek,
      isDragging,
      positionToTime,
      promoteZoom,
    ]
  );

  const finishDrag = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      if (e.pointerId !== activePointerIdRef.current) return;
      activePointerIdRef.current = null;
      clearHoldTimer();
      if (!isDragging) return;
      e.stopPropagation();

      const win = dragWindowRef.current ?? activeWindow;
      const releaseX = e.type === "pointercancel" ? lastPointerXRef.current : e.clientX;
      const finalTime = positionToTime(releaseX, win);
      dragWindowRef.current = null;
      dragStartPosRef.current = null;
      setIsDragging(false);
      setPreviewTime(null);
      if (onSeekEnd) {
        onSeekEnd(finalTime);
      } else {
        onSeek(finalTime);
      }
    },
    [activeWindow, clearHoldTimer, isDragging, onSeek, onSeekEnd, positionToTime]
  );

  const handleTouchStart = useCallback(
    (e: ReactTouchEvent<HTMLDivElement>) => {
      if (e.touches.length >= 2) {
        clearHoldTimer();
        isPinchingRef.current = true;
        activePointerIdRef.current = null;
        dragStartPosRef.current = null;
        if (isDragging) {
          setIsDragging(false);
          setPreviewTime(null);
          onSeekEnd?.(displayedTime);
        } else {
          setPreviewTime(null);
        }
        pinchStartDistRef.current = distanceBetweenTouches(e.touches[0], e.touches[1]);
        pinchStartZoomRef.current = activeZoomRef.current;
      }
    },
    [clearHoldTimer, displayedTime, isDragging, onSeekEnd]
  );

  const handleTouchMove = useCallback(
    (e: ReactTouchEvent<HTMLDivElement>) => {
      if (e.touches.length !== 2 || pinchStartDistRef.current === null) return;
      const dist = distanceBetweenTouches(e.touches[0], e.touches[1]);
      const ratio = dist / Math.max(1, pinchStartDistRef.current);
      if (ratio >= 1.3 && pinchStartZoomRef.current === 1) {
        promoteZoom(4, displayedTime, 0.5);
      } else if (ratio >= 1.75) {
        promoteZoom(10, displayedTime, 0.5);
      } else if (ratio <= 0.78 && pinchStartZoomRef.current !== 1) {
        promoteZoom(1, displayedTime, 0.5);
      }
    },
    [displayedTime, promoteZoom]
  );

  const handleTouchEnd = useCallback((e: ReactTouchEvent<HTMLDivElement>) => {
    if (e.touches.length < 2) {
      pinchStartDistRef.current = null;
    }
    if (e.touches.length === 0) {
      isPinchingRef.current = false;
    }
  }, []);

  const windowSpan = Math.max(0.05, activeWindow.end - activeWindow.start);
  const progressPct =
    duration > 0
      ? clamp(((displayedTime - activeWindow.start) / windowSpan) * 100, 0, 100)
      : 0;

  const toPct = (time: number) => clamp(((time - activeWindow.start) / windowSpan) * 100, 0, 100);

  const phaseIndex = phaseIndexAt(phases, displayedTime);
  const phase: MatchPhase | undefined = phases[phaseIndex];
  const nextPhase: MatchPhase | undefined = phases[phaseIndex + 1];
  // Like a music player: back restarts this phase first, then goes to the one before it.
  const previousPhase: MatchPhase | undefined =
    phase && displayedTime - phase.start > 1 ? phase : phases[phaseIndex - 1];

  const ticks = useMemo(() => {
    if (duration <= 0) return [];
    const span = Math.max(0.5, activeWindow.end - activeWindow.start);
    const [step, majorEvery] =
      span <= 8 ? [0.5, 2] : span <= 20 ? [1, 2] : span <= 90 ? [2, 10] : span <= 240 ? [5, 30] : [30, 120];
    const result: { leftPct: number; label: string; major: boolean }[] = [];
    const firstTick = Math.ceil(activeWindow.start / step) * step;
    for (let t = firstTick; t <= activeWindow.end + 1e-6 && result.length < 120; t += step) {
      const leftPct = clamp(((t - activeWindow.start) / span) * 100, 0, 100);
      const isWhole = Math.abs(t - Math.round(t)) < 0.01;
      result.push({
        leftPct,
        label: isWhole ? formatTimeTenths(t).replace(".0", "") : "",
        major: isWhole && Math.round(t) % majorEvery === 0,
      });
    }
    return result;
  }, [activeWindow.end, activeWindow.start, duration]);

  return (
    <div
      data-testid="zoomable-timeline"
      data-zoom-level={String(zoom)}
      className="flex w-full flex-col gap-2 select-none"
      onClick={(e) => e.stopPropagation()}
    >
      {/* Time readout + precision zoom toggle */}
      <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-2 lg:grid lg:grid-cols-[1fr_auto_1fr] lg:justify-normal">
        <div
          data-testid="timeline-time"
          className="tabular-time flex items-baseline gap-2 text-[18px]"
        >
          <span>{formatTimeTenths(displayedTime)}</span>
          <span className="text-(--ink-3)">/</span>
          <span className="text-(--ink-3)">{formatTimeTenths(duration)}</span>
        </div>

        {phases.length > 0 && (
          <div className="flex items-center gap-1">
            <button
              type="button"
              data-testid="phase-prev"
              aria-label="Previous match phase"
              disabled={!previousPhase}
              onClick={() => previousPhase && onJump(previousPhase.start)}
              className="touch-btn bp-btn line-thin w-12 !px-0"
            >
              <ChevronLeft className="h-5 w-5" />
            </button>
            <div
              data-testid="phase-readout"
              className="min-w-[160px] max-w-[260px] text-center text-[18px] sm:w-[260px]"
            >
              {phase ? (
                <>
                  <div className="truncate text-(--amber)">{phase.name}</div>
                  <div className="tabular-time mt-0.5 text-[14px] text-(--ink-2)">
                    {formatTimeTenths(phase.end - displayedTime)} left
                  </div>
                </>
              ) : (
                <span className="text-(--ink-3)">
                  {phaseIndex < 0 ? "Before match" : "After match"}
                </span>
              )}
            </div>
            <button
              type="button"
              data-testid="phase-next"
              aria-label="Next match phase"
              disabled={!nextPhase || nextPhase.start >= duration}
              onClick={() => nextPhase && onJump(nextPhase.start)}
              className="touch-btn bp-btn line-thin w-12 !px-0"
            >
              <ChevronRight className="h-5 w-5" />
            </button>
          </div>
        )}

        <div className="flex items-center justify-center gap-2 lg:col-start-3 lg:justify-end">
          {zoom > 1 && (
            <span
              data-testid="timeline-window-range"
              className="tabular-time px-2 text-[14px] text-(--ink-2)"
            >
              {formatTimeTenths(activeWindow.start)} – {formatTimeTenths(activeWindow.end)}
            </span>
          )}
          <button
            type="button"
            data-testid="timeline-zoom-toggle"
            onClick={handleCycleZoom}
            className={`touch-btn bp-btn ${zoom > 1 ? "bp-solid" : "line-thin"}`}
            aria-label={`Timeline zoom ${zoom}x`}
          >
            {zoom === 10 ? <ZoomOut className="h-4 w-4" /> : <ZoomIn className="h-4 w-4" />}
            <span>{zoom === 1 ? "Zoom 1×" : `Zoom ${zoom}×`}</span>
          </button>
        </div>
      </div>

      {/* Interactive scrubber bar (expands cleanly when zoomed) */}
      <div
        ref={trackRef}
        role="slider"
        tabIndex={0}
        aria-label="Video timeline"
        aria-valuemin={0}
        aria-valuemax={Math.round(duration * 10) / 10}
        aria-valuenow={Math.round(displayedTime * 10) / 10}
        data-testid="timeline-track"
        data-zoom-level={String(zoom)}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={finishDrag}
        onPointerCancel={finishDrag}
        onTouchStart={handleTouchStart}
        onTouchMove={handleTouchMove}
        onTouchEnd={handleTouchEnd}
        onTouchCancel={handleTouchEnd}
        style={{ touchAction: "none" }}
        data-phases={phases.length > 0}
        className="scale-track cursor-pointer"
      >
        <div className="scale-elapsed pointer-events-none" style={{ width: `${progressPct}%` }} />
        <div
          key={zoom}
          data-testid={zoom > 1 ? "timeline-zoom-ruler" : undefined}
          className="scale-ruler pointer-events-none absolute inset-0"
          style={{ "--origin": `${progressPct}%` } as CSSProperties}
        >
          {ticks.map((tick) => (
            <div
              key={tick.leftPct.toFixed(3)}
              className="scale-tick"
              data-major={tick.major}
              style={{ left: `${tick.leftPct}%` }}
            >
              {tick.major && tick.label && tick.leftPct > 1.5 && tick.leftPct < 98.5 && (
                <span className="tabular-time">{tick.label}</span>
              )}
            </div>
          ))}
        </div>
        {duration > 0 &&
          phases.map((p, index) =>
            p.end <= activeWindow.start || p.start >= activeWindow.end ? null : (
              <div
                key={index}
                data-testid="timeline-phase"
                data-current={index === phaseIndex}
                className="scale-phase pointer-events-none"
                style={{ left: `${toPct(p.start)}%`, width: `${toPct(p.end) - toPct(p.start)}%` }}
              >
                {p.name}
              </div>
            )
          )}
        {startMark !== undefined &&
          duration > 0 &&
          startMark >= activeWindow.start &&
          startMark <= activeWindow.end && (
            <div
              data-testid="timeline-start-mark"
              className="scale-start pointer-events-none"
              style={{ left: `${toPct(startMark)}%` }}
            />
          )}
        <div className="scale-needle pointer-events-none" style={{ left: `${progressPct}%` }} />
      </div>
    </div>
  );
}
