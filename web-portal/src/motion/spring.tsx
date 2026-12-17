import {
  forwardRef,
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ButtonHTMLAttributes,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";

export interface SpringConfig {
  dampingRatio?: number;
  response?: number;
  precision?: number;
}

export const SPRING_PRESETS = {
  press: { dampingRatio: 0.88, response: 0.22, precision: 0.001 } satisfies SpringConfig,
  segment: { dampingRatio: 1.0, response: 0.28, precision: 0.05 } satisfies SpringConfig,
  toggle: { dampingRatio: 0.86, response: 0.24, precision: 0.05 } satisfies SpringConfig,
} as const;

// Fixed 4 ms sub-stepping keeps semi-implicit Euler stable across all presets and slow frames.
export const MAX_STEP_SECONDS = 0.004;
export const MAX_FRAME_SECONDS = 0.05;

export interface SpringStepState {
  position: number;
  velocity: number;
}

export interface SpringStepResult extends SpringStepState {
  settled: boolean;
}

/**
 * Advance a second-order spring across one animation frame using fixed 4 ms sub-steps
 * and a dynamic relative output clamp around the motion envelope `[start, target]`.
 */
export function advanceSpringFrame(
  state: SpringStepState,
  target: number,
  start: number,
  frameDtSeconds: number,
  config: SpringConfig = SPRING_PRESETS.segment
): SpringStepResult {
  const dampingRatio = config.dampingRatio ?? 1.0;
  const response = Math.max(0.08, config.response ?? 0.3);
  const precision = config.precision ?? 0.01;

  const omega = (2 * Math.PI) / response;
  const stiffness = omega * omega;
  const damping = 2 * dampingRatio * omega;

  const safeFrameDt = Number.isFinite(frameDtSeconds) ? frameDtSeconds : 0.001;
  const clampedFrameDt = Math.min(MAX_FRAME_SECONDS, Math.max(0.001, safeFrameDt));
  const safeTarget = Number.isFinite(target) ? target : 0;
  const safeStart = Number.isFinite(start) ? start : safeTarget;
  const safeInitialPos = Number.isFinite(state.position) ? state.position : safeTarget;
  const safeInitialVel = Number.isFinite(state.velocity) ? state.velocity : 0;

  let position = safeInitialPos;
  let velocity = safeInitialVel;

  let remaining = clampedFrameDt;
  while (remaining > 1e-9) {
    const h = Math.min(MAX_STEP_SECONDS, remaining);
    remaining -= h;
    const accel = -stiffness * (position - safeTarget) - damping * velocity;
    velocity += accel * h;
    position += velocity * h;
  }

  // Dynamic relative output clamp: preserves natural overshoot and mid-flight momentum
  // for arbitrary numeric ranges (e.g. 0 <-> 28px toggles, reversals, retargets, or 0 <-> 1000)
  // while bounding pathological divergence.
  const span = Math.abs(safeTarget - safeStart);
  const momentumHeadroom = Math.abs(safeInitialVel) / omega;
  const margin = Math.max(0.05, span * 0.25, momentumHeadroom * 1.5);
  const low = Math.min(safeStart, safeTarget, safeInitialPos) - margin;
  const high = Math.max(safeStart, safeTarget, safeInitialPos) + margin;

  if (!Number.isFinite(position) || !Number.isFinite(velocity)) {
    return { position: safeTarget, velocity: 0, settled: true };
  }
  if (position < low) {
    position = low;
    velocity = 0;
  } else if (position > high) {
    position = high;
    velocity = 0;
  }

  const settled =
    Math.abs(safeTarget - position) < precision && Math.abs(velocity) < precision * 4;
  if (settled) {
    return { position: safeTarget, velocity: 0, settled: true };
  }

  return { position, velocity, settled: false };
}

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

export function useSpringValue(
  target: number,
  config: SpringConfig = SPRING_PRESETS.segment,
  immediate = false
): number {
  const reducedMotion = useReducedMotion();
  const [value, setValue] = useState(target);
  const posRef = useRef(target);
  const velRef = useRef(0);
  const startRef = useRef(target);
  const targetRef = useRef(target);
  const rafRef = useRef<number | null>(null);
  const lastTimeRef = useRef<number | null>(null);

  const dampingRatio = config.dampingRatio ?? 1.0;
  const response = Math.max(0.08, config.response ?? 0.3);
  const precision = config.precision ?? 0.01;

  useEffect(() => {
    if (targetRef.current !== target) {
      startRef.current = posRef.current;
      targetRef.current = target;
    }

    if (reducedMotion || immediate) {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
      lastTimeRef.current = null;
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
      const frameDt = (now - lastTimeRef.current) / 1000;
      lastTimeRef.current = now;

      const next = advanceSpringFrame(
        { position: posRef.current, velocity: velRef.current },
        targetRef.current,
        startRef.current,
        frameDt,
        { dampingRatio, response, precision }
      );

      posRef.current = next.position;
      velRef.current = next.velocity;

      if (next.settled) {
        startRef.current = targetRef.current;
        lastTimeRef.current = null;
        rafRef.current = null;
        setValue(targetRef.current);
        return;
      }

      setValue(next.position);
      rafRef.current = requestAnimationFrame(step);
    };

    const needsMotion =
      Math.abs(target - posRef.current) >= precision ||
      Math.abs(velRef.current) >= precision * 4;

    if (needsMotion) {
      const wasRunning = rafRef.current !== null;
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
      if (!wasRunning) lastTimeRef.current = null;
      rafRef.current = requestAnimationFrame(step);
    } else {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      lastTimeRef.current = null;
      if (posRef.current !== target) {
        posRef.current = target;
        startRef.current = target;
        velRef.current = 0;
        setValue(target);
      }
    }
  }, [target, dampingRatio, response, precision, reducedMotion, immediate]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    };
  }, []);

  return value;
}

export interface PressableButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  children: ReactNode;
  pressedScale?: number;
}

export const PressableButton = forwardRef<HTMLButtonElement, PressableButtonProps>(
  function PressableButton(
    {
      children,
      className = "",
      style,
      disabled,
      pressedScale = 0.965,
      onPointerDown,
      onPointerMove,
      onPointerUp,
      onPointerCancel,
      onPointerLeave,
      type = "button",
      ...rest
    },
    ref
  ) {
    const reducedMotion = useReducedMotion();
    const [pressed, setPressed] = useState(false);
    const pointerIdRef = useRef<number | null>(null);
    const rectRef = useRef<DOMRect | null>(null);
    const scale = useSpringValue(
      pressed && !disabled && !reducedMotion ? pressedScale : 1,
      SPRING_PRESETS.press
    );

    const handleDown = useCallback(
      (e: ReactPointerEvent<HTMLButtonElement>) => {
        if (!disabled && e.button === 0) {
          pointerIdRef.current = e.pointerId;
          rectRef.current = e.currentTarget.getBoundingClientRect();
          setPressed(true);
        }
        onPointerDown?.(e);
      },
      [disabled, onPointerDown]
    );

    const handleMove = useCallback(
      (e: ReactPointerEvent<HTMLButtonElement>) => {
        if (pointerIdRef.current === e.pointerId && rectRef.current) {
          const r = rectRef.current;
          setPressed(
            e.clientX >= r.left - 12 &&
              e.clientX <= r.right + 12 &&
              e.clientY >= r.top - 12 &&
              e.clientY <= r.bottom + 12
          );
        }
        onPointerMove?.(e);
      },
      [onPointerMove]
    );

    const handleRelease = useCallback(
      (
        e: ReactPointerEvent<HTMLButtonElement>,
        cb?: (ev: ReactPointerEvent<HTMLButtonElement>) => void
      ) => {
        if (pointerIdRef.current === null || e.pointerId === pointerIdRef.current) {
          pointerIdRef.current = null;
          rectRef.current = null;
          setPressed(false);
        }
        cb?.(e);
      },
      []
    );

    return (
      <button
        ref={ref}
        type={type}
        disabled={disabled}
        {...rest}
        onPointerDown={handleDown}
        onPointerMove={handleMove}
        onPointerUp={(e) => handleRelease(e, onPointerUp)}
        onPointerCancel={(e) => handleRelease(e, onPointerCancel)}
        onPointerLeave={(e) => handleRelease(e, onPointerLeave)}
        style={{
          ...(reducedMotion
            ? { opacity: pressed && !disabled ? 0.82 : 1 }
            : {
                transform: scale === 1 ? undefined : `scale(${scale.toFixed(4)})`,
                opacity: pressed && !disabled ? 0.92 : 1,
              }),
          ...style,
        }}
        className={`hig-pressable ${className}`}
      >
        {children}
      </button>
    );
  }
);
