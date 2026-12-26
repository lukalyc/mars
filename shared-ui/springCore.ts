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

// Explicit Euler only stays stable below a step-size threshold, and that threshold
// depends on the spring's frequency: for the 0.22s/0.88 press preset it is ~30ms.
// Clamping a long frame to one large step therefore made the spring diverge (the
// value grew ~30x per frame, alternating sign), so a pressed button visibly shook and
// grew instead of settling. Sub-stepping keeps the integration stable for any frame
// time: slow frames take more, smaller steps rather than one unstable one.
export const MAX_STEP_SECONDS = 0.004;
export const MAX_FRAME_SECONDS = 0.25;

const reducedMotionMq =
  typeof window !== "undefined" && window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : null;

export function subscribeReducedMotion(callback: () => void): () => void {
  if (!reducedMotionMq) return () => {};
  reducedMotionMq.addEventListener("change", callback);
  return () => reducedMotionMq.removeEventListener("change", callback);
}

export function getReducedMotionSnapshot(): boolean {
  return reducedMotionMq ? reducedMotionMq.matches : false;
}

export interface SpringStepParams {
  pos: number;
  vel: number;
  start: number;
  target: number;
  frameDt: number;
  dampingRatio: number;
  response: number;
  precision: number;
}

export interface SpringStepResult {
  pos: number;
  vel: number;
  settled: boolean;
}

export function stepSpringFrame(params: SpringStepParams): SpringStepResult {
  const { start, target, frameDt, dampingRatio, response, precision } = params;
  let { pos, vel } = params;

  const safeResponse = Math.max(0.08, response);
  const omega = (2 * Math.PI) / safeResponse;
  const stiffness = omega * omega;
  const damping = 2 * dampingRatio * omega;

  let remaining = Math.min(MAX_FRAME_SECONDS, Math.max(0, frameDt));
  while (remaining > 1e-9) {
    const h = Math.min(MAX_STEP_SECONDS, remaining);
    remaining -= h;
    const accel = -stiffness * (pos - target) - damping * vel;
    vel += accel * h;
    pos += vel * h;
  }

  if (!Number.isFinite(pos) || !Number.isFinite(vel)) {
    pos = target;
    vel = 0;
  }

  // Dynamic relative safety net: bounds any future integrator regression around the
  // active [start, target] range so both unit scales (0.965 <-> 1) and pixel ranges
  // (0 <-> 28px toggles) animate smoothly without snapping or exploding.
  const span = Math.max(1, Math.abs(target - start));
  const margin = span * 0.05;
  const minVal = Math.min(start, target) - margin;
  const maxVal = Math.max(start, target) + margin;
  if (pos < minVal) {
    pos = minVal;
    vel = 0;
  } else if (pos > maxVal) {
    pos = maxVal;
    vel = 0;
  }

  const settled = Math.abs(target - pos) < precision && Math.abs(vel) < precision * 4;
  if (settled) {
    return { pos: target, vel: 0, settled: true };
  }
  return { pos, vel, settled: false };
}
