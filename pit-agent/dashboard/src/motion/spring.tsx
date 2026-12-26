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
      if (lastTimeRef.current === null) lastTimeRef.current = now;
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
