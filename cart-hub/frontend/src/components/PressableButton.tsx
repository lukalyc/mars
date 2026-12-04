import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { useSpringPress } from "../motion/spring";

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
    const { pressHandlers, pressStyle } = useSpringPress({ pressedScale, disabled });

    return (
      <button
        ref={ref}
        type={type}
        disabled={disabled}
        {...rest}
        onPointerDown={(e) => {
          pressHandlers.onPointerDown(e);
          onPointerDown?.(e);
        }}
        onPointerMove={(e) => {
          pressHandlers.onPointerMove(e);
          onPointerMove?.(e);
        }}
        onPointerUp={(e) => {
          pressHandlers.onPointerUp(e);
          onPointerUp?.(e);
        }}
        onPointerCancel={(e) => {
          pressHandlers.onPointerCancel(e);
          onPointerCancel?.(e);
        }}
        onPointerLeave={(e) => {
          pressHandlers.onPointerLeave(e);
          onPointerLeave?.(e);
        }}
        style={{ ...pressStyle, ...style }}
        className={`hig-pressable ${className}`}
      >
        {children}
      </button>
    );
  }
);
