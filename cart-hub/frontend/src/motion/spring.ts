import { useCallback, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";

export interface SpringConfig {
  /** Apple WWDC damping ratio: 1.0 = critically damped (no overshoot), ~0.8 = tactile bounce */
  dampingRatio?: number;
  /** Apple WWDC response time in seconds (lower = snappier) */
  response?: number;
  /** Snap precision threshold */
  precision?: number;
}

export const APPLE_SPRINGS = {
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

export function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(() => {
    if (typeof window === "undefined" || !window.matchMedia) return false;
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = (ev: MediaQueryListEvent) => setReduced(ev.matches);
    setReduced(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  return reduced;
}

/**
 * Interruptible, velocity-preserving second-order spring hook driven by
 * requestAnimationFrame. Re-targeting mid-flight preserves current position
 * and velocity (never restarts from zero).
 */
export function useSpringValue(
  target: number,
  config: SpringConfig = APPLE_SPRINGS.segment,
  immediate = false
): number {
  const reducedMotion = useReducedMotion();
  const [value, setValue] = useState(target);
  const posRef = useRef(target);
  const velRef = useRef(0);
  const targetRef = useRef(target);
  const rafRef = useRef<number | null>(null);
  const lastTimeRef = useRef<number | null>(null);

  const dampingRatio = config.dampingRatio ?? 1.0;
  const response = Math.max(0.08, config.response ?? 0.3);
  const precision = config.precision ?? 0.01;

  useEffect(() => {
    targetRef.current = target;
    if (reducedMotion || immediate) {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
      posRef.current = target;
      velRef.current = 0;
      setValue(target);
      return;
    }

    const omega = (2 * Math.PI) / response;
    const stiffness = omega * omega;
    const damping = 2 * dampingRatio * omega;

    const step = (now: number) => {
      if (lastTimeRef.current === null) {
        lastTimeRef.current = now;
      }
      const dt = Math.min(0.032, Math.max(0.001, (now - lastTimeRef.current) / 1000));
      lastTimeRef.current = now;

      const x = posRef.current;
      const v = velRef.current;
      const dx = x - targetRef.current;
      const accel = -stiffness * dx - damping * v;

      const nextV = v + accel * dt;
      const nextX = x + nextV * dt;

      posRef.current = nextX;
      velRef.current = nextV;

      const settled =
        Math.abs(targetRef.current - nextX) < precision && Math.abs(nextV) < precision * 4;

      if (settled) {
        posRef.current = targetRef.current;
        velRef.current = 0;
        lastTimeRef.current = null;
        rafRef.current = null;
        setValue(targetRef.current);
        return;
      }

      setValue(nextX);
      rafRef.current = requestAnimationFrame(step);
    };

    if (rafRef.current === null && Math.abs(target - posRef.current) >= precision) {
      lastTimeRef.current = null;
      rafRef.current = requestAnimationFrame(step);
    }
  }, [target, dampingRatio, response, precision, reducedMotion, immediate]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    };
  }, []);

  return value;
}

export interface SpringPressOptions {
  /** Press scale target (Apple / Emil default: 0.96 - 0.98) */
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
    APPLE_SPRINGS.press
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
