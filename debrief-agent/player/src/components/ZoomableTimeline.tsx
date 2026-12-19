import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type TouchEvent as ReactTouchEvent,
} from "react";
import { ZoomIn, ZoomOut } from "lucide-react";
import { formatTimeTenths } from "../api";

export type ZoomLevel = 1 | 4 | 10;

interface ZoomableTimelineProps {
  currentTime: number;
  duration: number;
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
      setIsDragging(true);
      onSeekStart?.();

      const nextTime = positionToTime(e.clientX, initialWin);
      emitThrottledSeek(nextTime, true);

      clearHoldTimer();
      if (activeZoomRef.current === 1) {
        const fingerFrac = clientXToFraction(e.clientX);
        // iPhone Photos press-and-hold gesture (~350ms) expands into zoomed precision scrubber.
        holdTimerRef.current = window.setTimeout(() => {
          const anchor = positionToTime(e.clientX, initialWin);
          promoteZoom(4, anchor, fingerFrac);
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
      if (!isDragging) return;
      e.stopPropagation();
      clearHoldTimer();

      const win = dragWindowRef.current ?? activeWindow;
      const finalTime = positionToTime(e.clientX, win);
      dragWindowRef.current = null;
      dragStartPosRef.current = null;
      setIsDragging(false);
      setPreviewTime(null);
      onSeek(finalTime);
      onSeekEnd?.(finalTime);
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

  const ticks = useMemo(() => {
    if (zoom === 1 || duration <= 0) return [];
    const span = Math.max(0.5, activeWindow.end - activeWindow.start);
    const step = span <= 8 ? 0.5 : span <= 20 ? 1 : 2;
    const result: { leftPct: number; label: string; major: boolean }[] = [];
    const firstTick = Math.ceil(activeWindow.start / step) * step;
    for (let t = firstTick; t <= activeWindow.end + 1e-6 && result.length < 60; t += step) {
      const leftPct = clamp(((t - activeWindow.start) / span) * 100, 0, 100);
      const isWhole = Math.abs(t - Math.round(t)) < 0.01;
      result.push({
        leftPct,
        label: isWhole ? formatTimeTenths(t).replace(".0", "") : "",
        major: isWhole && Math.round(t) % (step <= 1 ? 2 : 5) === 0,
      });
    }
    return result;
  }, [activeWindow.end, activeWindow.start, duration, zoom]);

  return (
    <div
      data-testid="zoomable-timeline"
      data-zoom-level={String(zoom)}
      className="flex w-full flex-col gap-2 select-none"
      onClick={(e) => e.stopPropagation()}
    >
      {/* Time readout + precision zoom toggle */}
      <div className="flex items-center justify-between gap-3">
        <div
          data-testid="timeline-time"
          className="tabular-time flex items-baseline gap-1.5 text-[15px] font-semibold text-white"
        >
          <span>{formatTimeTenths(displayedTime)}</span>
          <span className="text-[#9e9e9e]">/</span>
          <span className="text-[#d4d4d4]">{formatTimeTenths(duration)}</span>
        </div>

        <div className="flex items-center gap-2">
          {zoom > 1 && (
            <span
              data-testid="timeline-window-range"
              className="tabular-time rounded-full bg-white/10 px-2.5 py-1 text-[12px] font-medium text-[#d4a017]"
            >
              {formatTimeTenths(activeWindow.start)} – {formatTimeTenths(activeWindow.end)}
            </span>
          )}
          <button
            type="button"
            data-testid="timeline-zoom-toggle"
            onClick={handleCycleZoom}
            className={`touch-btn flex min-h-[44px] items-center gap-1.5 rounded-full border px-3.5 text-[13px] font-semibold ${
              zoom > 1
                ? "border-[#d4a017] bg-[#d4a017] text-[#0a0a0a]"
                : "border-white/20 bg-white/10 text-white hover:bg-white/20"
            }`}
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
        className={`relative flex w-full cursor-pointer items-center transition-[height] duration-150 ${
          zoom > 1 ? "h-16" : "h-12"
        }`}
      >
        <div
          className={`relative w-full overflow-hidden rounded-full border transition-all duration-150 ${
            zoom > 1
              ? "h-11 rounded-xl border-[#d4a017]/60 bg-[#1a1a1a]"
              : "h-2.5 border-white/15 bg-white/25"
          }`}
        >
          {/* Zoom precision ruler ticks (rendered in 4x/10x iPhone Photos scrubber mode) */}
          {zoom > 1 && (
            <div data-testid="timeline-zoom-ruler" className="pointer-events-none absolute inset-0">
              {ticks.map((tick, idx) => (
                <div
                  key={`${idx}-${tick.leftPct.toFixed(2)}`}
                  style={{ left: `${tick.leftPct}%` }}
                  className="absolute top-0 bottom-0 flex flex-col justify-between"
                >
                  <div
                    className={`w-[1.5px] ${
                      tick.major ? "h-5 bg-white/60" : "h-3 bg-white/30"
                    }`}
                  />
                  {tick.major && tick.label && (
                    <span className="tabular-time -translate-x-1/2 pb-1 text-[10px] font-medium text-white/75">
                      {tick.label}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Elapsed fill */}
          <div
            className={`pointer-events-none absolute inset-y-0 left-0 ${
              zoom > 1 ? "bg-[#d4a017]/25" : "bg-[#d4a017]"
            }`}
            style={{ width: `${progressPct}%` }}
          />

          {/* Vertical needle playhead inside zoomed ruler */}
          {zoom > 1 && (
            <div
              className="pointer-events-none absolute top-0 bottom-0 w-[3px] -translate-x-1/2 bg-[#d4a017]"
              style={{ left: `${progressPct}%` }}
            />
          )}
        </div>

        {/* Scrubber thumb */}
        {zoom === 1 && (
          <div
            className={`pointer-events-none absolute top-1/2 h-6 w-6 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-[#0a0a0a] bg-white shadow ${
              isDragging ? "scale-125 bg-[#d4a017]" : ""
            }`}
            style={{ left: `${progressPct}%` }}
          />
        )}
      </div>
    </div>
  );
}
