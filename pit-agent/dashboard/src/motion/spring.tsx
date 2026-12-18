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
  view: { dampingRatio: 1.0, response: 0.28, precision: 0.002 } satisfies SpringConfig,
  toggle: { dampingRatio: 0.86, response: 0.24, precision: 0.05 } satisfies SpringConfig,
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
      if (lastTimeRef.current === null) lastTimeRef.current = now;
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

      if (
        Math.abs(targetRef.current - posRef.current) < precision &&
        Math.abs(velRef.current) < precision * 4
      ) {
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
