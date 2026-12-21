/** Flash a drafting crosshair where the screen was touched, confirming the tap landed. */
export function installTapMarks(): void {
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  window.addEventListener(
    "pointerdown",
    (event) => {
      const target = event.target as Element | null;
      if (!event.isPrimary || reducedMotion.matches || !target?.closest("button:not(:disabled)")) {
        return;
      }
      const mark = document.createElement("div");
      mark.className = "tap-mark";
      mark.setAttribute("aria-hidden", "true");
      mark.style.left = `${event.clientX}px`;
      mark.style.top = `${event.clientY}px`;
      mark.addEventListener("animationend", (e) => {
        if (e.target === mark) mark.remove();
      });
      document.body.append(mark);
    },
    { passive: true }
  );
}
