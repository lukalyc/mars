import {
  forwardRef,
  useCallback,
  useEffect,
  useRef,
  useState,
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

export function useSpringValue(
  target: number,
  config: SpringConfig = SPRING_PRESETS.segment,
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
      if (lastTimeRef.current === null) lastTimeRef.current = now;
      const dt = Math.min(0.032, Math.max(0.001, (now - lastTimeRef.current) / 1000));
      lastTimeRef.current = now;

      const x = posRef.current;
      const v = velRef.current;
      const accel = -stiffness * (x - targetRef.current) - damping * v;
      const nextV = v + accel * dt;
      const nextX = x + nextV * dt;

      posRef.current = nextX;
      velRef.current = nextV;

      if (Math.abs(targetRef.current - nextX) < precision && Math.abs(nextV) < precision * 4) {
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
