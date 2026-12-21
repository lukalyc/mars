import { useEffect, useRef, type ReactNode } from "react";

const HOLD_DELAY_MS = 350;
const REPEAT_MS = 100;

interface HoldButtonProps {
  testId: string;
  label: string;
  className: string;
  /** Called once per tap, then repeatedly with `held` set while the button stays pressed. */
  onStep: (held: boolean) => void;
  children: ReactNode;
}

export function HoldButton({ testId, label, className, onStep, children }: HoldButtonProps) {
  const onStepRef = useRef(onStep);
  const timerRef = useRef<number | undefined>(undefined);
  const heldRef = useRef(false);
  onStepRef.current = onStep;

  const stop = () => window.clearTimeout(timerRef.current);
  useEffect(() => stop, []);

  const repeat = () => {
    heldRef.current = true;
    onStepRef.current(true);
    timerRef.current = window.setTimeout(repeat, REPEAT_MS);
  };

  return (
    <button
      type="button"
      data-testid={testId}
      aria-label={label}
      className={className}
      onPointerDown={() => {
        stop();
        heldRef.current = false;
        timerRef.current = window.setTimeout(repeat, HOLD_DELAY_MS);
      }}
      onPointerUp={stop}
      onPointerCancel={stop}
      onPointerLeave={stop}
      onContextMenu={(e) => e.preventDefault()}
      onClick={() => {
        // The click that ends a hold has already stepped.
        if (!heldRef.current) onStep(false);
        heldRef.current = false;
      }}
    >
      {children}
    </button>
  );
}
