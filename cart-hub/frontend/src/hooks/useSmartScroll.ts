import { useEffect, useState, type RefObject } from "react";

/**
 * Tracks whether a scrollable container's content overflows its visible height.
 * Only when overflowing should scrollbars and rubber-banding be active.
 */
export function useHasOverflow(
  scrollRef: RefObject<HTMLElement | null>,
  contentRef: RefObject<HTMLElement | null>,
  deps: readonly unknown[] = []
): boolean {
  const [hasOverflow, setHasOverflow] = useState(false);

  useEffect(() => {
    const scrollEl = scrollRef.current;
    const contentEl = contentRef.current;
    if (!scrollEl) {
      setHasOverflow(false);
      return;
    }

    const measure = () => {
      const next = scrollEl.scrollHeight > scrollEl.clientHeight + 1;
      setHasOverflow((prev) => (prev === next ? prev : next));
    };

    measure();
    const ro =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
    if (ro) {
      ro.observe(scrollEl);
      if (contentEl) ro.observe(contentEl);
    }
    window.addEventListener("resize", measure, { passive: true });
    return () => {
      ro?.disconnect();
      window.removeEventListener("resize", measure);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return hasOverflow;
}

/**
 * Applies a subtle elastic rubber-band overscroll on wheel boundaries ONLY
 * when `enabled` is true (i.e. the container actually overflows).
 */
export function useRubberBand(
  scrollRef: RefObject<HTMLElement | null>,
  contentRef: RefObject<HTMLElement | null>,
  enabled: boolean
): void {
  useEffect(() => {
    const scrollEl = scrollRef.current;
    const contentEl = contentRef.current;
    if (!scrollEl || !contentEl) return;

    if (!enabled) {
      contentEl.style.transform = "";
      contentEl.style.transition = "";
      return;
    }

    const reduceMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduceMotion) return;

    let offset = 0;
    let snapTimer: number | null = null;

    const snapBack = () => {
      offset = 0;
      contentEl.style.transition = "transform 280ms cubic-bezier(0.22, 1, 0.36, 1)";
      contentEl.style.transform = "translate3d(0, 0, 0)";
    };

    const onWheel = (e: WheelEvent) => {
      if (e.deltaY === 0) return;
      const atTop = scrollEl.scrollTop <= 0 && e.deltaY < 0;
      const atBottom =
        scrollEl.scrollTop + scrollEl.clientHeight >= scrollEl.scrollHeight - 1 &&
        e.deltaY > 0;

      if (!atTop && !atBottom) {
        if (offset !== 0) snapBack();
        return;
      }

      const rawDelta = -e.deltaY * 0.25;
      const next = Math.max(-28, Math.min(28, offset + rawDelta));
      offset = next;
      contentEl.style.transition = "none";
      contentEl.style.transform = `translate3d(0, ${offset.toFixed(1)}px, 0)`;

      if (snapTimer !== null) window.clearTimeout(snapTimer);
      snapTimer = window.setTimeout(snapBack, 120);
    };

    scrollEl.addEventListener("wheel", onWheel, { passive: true });
    return () => {
      if (snapTimer !== null) window.clearTimeout(snapTimer);
      scrollEl.removeEventListener("wheel", onWheel);
      contentEl.style.transform = "";
      contentEl.style.transition = "";
    };
  }, [scrollRef, contentRef, enabled]);
}
