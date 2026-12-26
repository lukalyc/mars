import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import {
  MAX_FRAME_SECONDS,
  SPRING_PRESETS,
  getReducedMotionSnapshot,
  stepSpringFrame,
  subscribeReducedMotion,
  type SpringConfig,
} from "../../../../shared-ui/springCore";

export { SPRING_PRESETS };
export type { SpringConfig };

export function useReducedMotion(): boolean {
  return useSyncExternalStore(subscribeReducedMotion, getReducedMotionSnapshot, () => false);
}

/**
 * Interruptible, velocity-preserving second-order spring hook driven by
 * requestAnimationFrame. Re-targeting mid-flight preserves current position
 * and velocity (never restarts from zero).
 */
export function useSpringValue(
  target: number,
  config: SpringConfig = SPRING_PRESETS.segment,
  immediate = false
): number {
  const reducedMotion = useReducedMotion();
  const safeInitial = Number.isFinite(target) ? target : 0;
  const [value, setValue] = useState(safeInitial);
  const posRef = useRef(safeInitial);
  const velRef = useRef(0);
  const startRef = useRef(safeInitial);
  const targetRef = useRef(safeInitial);
  const rafRef = useRef<number | null>(null);
  const lastTimeRef = useRef<number | null>(null);

  const dampingRatio = config.dampingRatio ?? 1.0;
  const response = Math.max(0.08, config.response ?? 0.3);
  const precision = config.precision ?? 0.01;

  useEffect(() => {
    if (!Number.isFinite(target)) return;
    if (targetRef.current !== target) {
      startRef.current = posRef.current;
      targetRef.current = target;
    }
    if (reducedMotion || immediate) {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
      posRef.current = target;
      startRef.current = target;
      velRef.current = 0;
      setValue(target);
      return;
    }

    const step = (now: number) => {
      if (lastTimeRef.current === null) {
        lastTimeRef.current = now;
      }
      const frameDt = Math.min(
        MAX_FRAME_SECONDS,
        Math.max(0.001, (now - lastTimeRef.current) / 1000)
      );
      lastTimeRef.current = now;

      const next = stepSpringFrame({
        pos: posRef.current,
        vel: velRef.current,
        start: startRef.current,
        target: targetRef.current,
        frameDt,
        dampingRatio,
        response,
        precision,
      });
      posRef.current = next.pos;
      velRef.current = next.vel;

      if (next.settled) {
        startRef.current = targetRef.current;
        lastTimeRef.current = null;
        rafRef.current = null;
        setValue(targetRef.current);
        return;
      }

      setValue(posRef.current);
      rafRef.current = requestAnimationFrame(step);
    };

    if (rafRef.current === null && Math.abs(target - posRef.current) >= precision) {
      lastTimeRef.current = null;
      rafRef.current = requestAnimationFrame(step);
    }
  }, [target, dampingRatio, response, precision, reducedMotion, immediate]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  return value;
}

export interface SpringPressOptions {
  /** Tactile press scale target (default: 0.965) */
  pressedScale?: number;
  disabled?: boolean;
  /** Cancel hysteresis margin around element bounds in px */
  hysteresisPx?: number;
}

/**
 * Zero-latency touchscreen press physics:
 * - Reacts on `pointerdown` immediately (never waits for `click`)
 * - Tracks pointer movement with hysteresis so dragging away cancels cleanly
 * - Springs back smoothly on `pointerup` / `pointercancel`
 */
export function useSpringPress(options: SpringPressOptions = {}) {
  const { pressedScale = 0.965, disabled = false, hysteresisPx = 12 } = options;
  const reducedMotion = useReducedMotion();
  const [pressed, setPressed] = useState(false);
  const pointerIdRef = useRef<number | null>(null);
  const rectRef = useRef<DOMRect | null>(null);

  const scale = useSpringValue(
    pressed && !disabled && !reducedMotion ? pressedScale : 1,
    SPRING_PRESETS.press
  );

  const onPointerDown = useCallback(
    (e: ReactPointerEvent<HTMLElement>) => {
      if (disabled || e.button > 0) return;
      pointerIdRef.current = e.pointerId;
      rectRef.current = e.currentTarget.getBoundingClientRect();
      setPressed(true);
    },
    [disabled]
  );

  const onPointerMove = useCallback(
    (e: ReactPointerEvent<HTMLElement>) => {
      if (pointerIdRef.current !== e.pointerId || !rectRef.current) return;
      const r = rectRef.current;
      const inside =
        e.clientX >= r.left - hysteresisPx &&
        e.clientX <= r.right + hysteresisPx &&
        e.clientY >= r.top - hysteresisPx &&
        e.clientY <= r.bottom + hysteresisPx;
      setPressed(inside);
    },
    [hysteresisPx]
  );

  const release = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    if (pointerIdRef.current !== null && e.pointerId !== pointerIdRef.current) return;
    pointerIdRef.current = null;
    rectRef.current = null;
    setPressed(false);
  }, []);

  return {
    pressed,
    pressHandlers: {
      onPointerDown,
      onPointerMove,
      onPointerUp: release,
      onPointerCancel: release,
      onPointerLeave: release,
    },
    pressStyle: reducedMotion
      ? { opacity: pressed && !disabled ? 0.82 : 1 }
      : {
          transform: scale === 1 ? undefined : `scale(${scale.toFixed(4)})`,
          opacity: pressed && !disabled ? 0.92 : 1,
        },
  };
}
