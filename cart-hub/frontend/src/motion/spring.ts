import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";

export interface SpringConfig {
  /** Damping ratio: 1.0 = critically damped (no overshoot), ~0.8 = tactile bounce */
  dampingRatio?: number;
  /** Response time in seconds (lower = snappier) */
  response?: number;
  /** Snap precision threshold */
  precision?: number;
}

export const SPRING_PRESETS = {
  /** Instant tactile press & release on physical touchscreen */
  press: { dampingRatio: 0.88, response: 0.22, precision: 0.001 } satisfies SpringConfig,
  /** Critically damped segmented control / tab switch (no distraction) */
  segment: { dampingRatio: 1.0, response: 0.28, precision: 0.05 } satisfies SpringConfig,
  /** Critically damped view cross-transition */
  view: { dampingRatio: 1.0, response: 0.28, precision: 0.002 } satisfies SpringConfig,
  /** Tactile toggle thumb glide */
  toggle: { dampingRatio: 0.86, response: 0.24, precision: 0.05 } satisfies SpringConfig,
  /** Smooth progress meter interpolation */
  meter: { dampingRatio: 1.0, response: 0.32, precision: 0.05 } satisfies SpringConfig,
} as const;

const reducedMotionMq =
  typeof window !== "undefined" && window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : null;

function subscribeReducedMotion(callback: () => void): () => void {
  if (!reducedMotionMq) return () => {};
  reducedMotionMq.addEventListener("change", callback);
  return () => reducedMotionMq.removeEventListener("change", callback);
}

function getReducedMotionSnapshot(): boolean {
  return reducedMotionMq ? reducedMotionMq.matches : false;
}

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

    const omega = (2 * Math.PI) / response;
    const stiffness = omega * omega;
    const damping = 2 * dampingRatio * omega;

    // Explicit Euler only stays stable below a step-size threshold, and that threshold
    // depends on the spring's frequency: for the 0.22s/0.88 press preset it is ~30ms.
    // Clamping a long frame to one large step therefore made the spring diverge (the
    // value grew ~30x per frame, alternating sign), so a pressed button visibly shook and
    // grew instead of settling. Sub-stepping keeps the integration stable for any frame
    // time: slow frames take more, smaller steps rather than one unstable one.
    const MAX_STEP_SECONDS = 0.004;
    const MAX_FRAME_SECONDS = 0.25;

    const step = (now: number) => {
      if (lastTimeRef.current === null) {
        lastTimeRef.current = now;
      }
      const frameDt = Math.min(
        MAX_FRAME_SECONDS,
        Math.max(0.001, (now - lastTimeRef.current) / 1000)
      );
      lastTimeRef.current = now;

      let remaining = frameDt;
      while (remaining > 1e-9) {
        const h = Math.min(MAX_STEP_SECONDS, remaining);
        remaining -= h;
        const accel = -stiffness * (posRef.current - targetRef.current) - damping * velRef.current;
        velRef.current += accel * h;
        posRef.current += velRef.current * h;
      }

      if (!Number.isFinite(posRef.current) || !Number.isFinite(velRef.current)) {
        posRef.current = targetRef.current;
        velRef.current = 0;
      }

      // Dynamic relative safety net: bounds any future integrator regression around the
      // active [start, target] range so both unit scales (0.965 <-> 1) and pixel ranges
      // (0 <-> 28px toggles) animate smoothly without snapping or exploding.
      const span = Math.max(1, Math.abs(targetRef.current - startRef.current));
      const margin = span * 0.05;
      const low = Math.min(startRef.current, targetRef.current) - margin;
      const high = Math.max(startRef.current, targetRef.current) + margin;
      if (posRef.current < low) {
        posRef.current = low;
        velRef.current = 0;
      } else if (posRef.current > high) {
        posRef.current = high;
        velRef.current = 0;
      }

      const settled =
        Math.abs(targetRef.current - posRef.current) < precision &&
        Math.abs(velRef.current) < precision * 4;

      if (settled) {
        posRef.current = targetRef.current;
        startRef.current = targetRef.current;
        velRef.current = 0;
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
