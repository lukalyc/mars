import assert from "node:assert/strict";
import path from "node:path";
import { describe, it } from "node:test";
import { pathToFileURL } from "node:url";

const BUILD_DIR = process.env.WEB_PORTAL_API_BUILD_DIR;
if (!BUILD_DIR) {
  throw new Error("WEB_PORTAL_API_BUILD_DIR is not set; run via `npm run test:api`.");
}

const { advanceSpringFrame, MAX_STEP_SECONDS, MAX_FRAME_SECONDS, SPRING_PRESETS } = await import(
  pathToFileURL(path.join(BUILD_DIR, "src/motion/spring.js")).href
);

function simulateMotion(start, target, frameDt, config, maxFrames = 400) {
  let state = { position: start, velocity: 0 };
  const positions = [start];
  for (let i = 0; i < maxFrames; i++) {
    const res = advanceSpringFrame(state, target, start, frameDt, config);
    assert.ok(Number.isFinite(res.position), `Non-finite position at frame ${i}`);
    assert.ok(Number.isFinite(res.velocity), `Non-finite velocity at frame ${i}`);
    positions.push(res.position);
    state = { position: res.position, velocity: res.velocity };
    if (res.settled) return { settled: true, positions };
  }
  return { settled: false, positions };
}

describe("Web Portal spring physics (4 ms sub-stepping & dynamic relative clamp)", () => {
  it("uses <= 4 ms sub-stepping and <= 50 ms frame cap", () => {
    assert.ok(MAX_STEP_SECONDS <= 0.004);
    assert.ok(MAX_FRAME_SECONDS <= 0.05);
  });

  it("animates arbitrary numeric ranges (0<->28, -10->50, 0->1000) smoothly without clamping to 1.05", () => {
    const cases = [
      { start: 0, target: 28, config: SPRING_PRESETS.toggle },
      { start: 28, target: 0, config: SPRING_PRESETS.toggle },
      { start: -10, target: 50, config: SPRING_PRESETS.segment },
      { start: 0, target: 1000, config: { dampingRatio: 0.86, response: 0.24, precision: 0.1 } },
    ];

    for (const tc of cases) {
      const { settled, positions } = simulateMotion(tc.start, tc.target, 1 / 60, tc.config);
      assert.equal(settled, true, `Spring ${tc.start} -> ${tc.target} must settle`);
      assert.equal(positions[positions.length - 1], tc.target);

      // Verify genuine smooth intermediate progression (not snapped to 1.05 on frame 1!)
      assert.ok(positions.length > 5, `Spring ${tc.start} -> ${tc.target} should take multiple frames`);
      if (tc.start === 28 && tc.target === 0) {
        assert.ok(
          positions[1] > 20,
          `28 -> 0 frame 1 must glide smoothly from 28 (not clamp to 1.05!), got ${positions[1]}`
        );
      }
      if (tc.start === 0 && tc.target === 28) {
        assert.ok(
          Math.max(...positions) >= 28,
          `0 -> 28 must reach 28 (not clamp to 1.05!), max=${Math.max(...positions)}`
        );
      }
    }
  });

  it("stays bounded and converges on press preset even with huge frame dt spikes", () => {
    for (const dt of [0.0167, 0.033, 0.12, 0.25, 5.0]) {
      const press = simulateMotion(1.0, 0.965, dt, SPRING_PRESETS.press);
      assert.equal(press.settled, true, `press @ dt=${dt} must settle`);
      assert.ok(Math.min(...press.positions) >= 0.95 && Math.max(...press.positions) <= 1.05);

      const release = simulateMotion(0.965, 1.0, dt, SPRING_PRESETS.press);
      assert.equal(release.settled, true, `release @ dt=${dt} must settle`);
      assert.ok(Math.min(...release.positions) >= 0.95 && Math.max(...release.positions) <= 1.05);
    }
  });

  it("handles rapid mid-flight reversal (0 -> 28 at 2 frames -> 0) and near-retargets (-> 12, -> 20) without clamp-wall velocity stalls", () => {
    const dt = 1 / 60;
    const cfg = SPRING_PRESETS.toggle;

    // Helper: run from an initial in-flight state to a new target and verify no sudden velocity=0 stall while moving fast
    function runRetarget(initialState, newTarget, maxFrames = 300) {
      const start = initialState.position;
      let state = { ...initialState };
      let hardZeroStalls = 0;
      const trace = [{ ...state }];
      for (let i = 0; i < maxFrames; i++) {
        const prevVel = state.velocity;
        const res = advanceSpringFrame(state, newTarget, start, dt, cfg);
        assert.ok(Number.isFinite(res.position));
        assert.ok(Number.isFinite(res.velocity));
        if (!res.settled && Math.abs(prevVel) > 50 && res.velocity === 0) {
          hardZeroStalls += 1;
        }
        trace.push({ position: res.position, velocity: res.velocity });
        state = { position: res.position, velocity: res.velocity };
        if (res.settled) return { settled: true, hardZeroStalls, trace };
      }
      return { settled: false, hardZeroStalls, trace };
    }

    // 1. Rapid reversal: 0 -> 28 for 2 frames, then reverse to 0
    let state2 = { position: 0, velocity: 0 };
    for (let i = 0; i < 2; i++) {
      state2 = advanceSpringFrame(state2, 28, 0, dt, cfg);
    }
    assert.ok(state2.velocity > 200, `Expected high forward velocity after 2 frames, got ${state2.velocity}`);
    const rev = runRetarget(state2, 0);
    assert.equal(rev.settled, true, "Rapid reversal 0 -> 28 -> 0 must settle");
    assert.equal(rev.hardZeroStalls, 0, "Rapid reversal must not slam into clamp wall and zero velocity");
    assert.equal(rev.trace[rev.trace.length - 1].position, 0);
    // Natural inertia carries slightly past state2.position before curving smoothly back
    assert.ok(Math.max(...rev.trace.map((t) => t.position)) > state2.position);

    // 2. Near-retarget at 3 frames: 0 -> 28 for 3 frames (~12.36), then retarget to 12 and to 20
    let state3 = { position: 0, velocity: 0 };
    for (let i = 0; i < 3; i++) {
      state3 = advanceSpringFrame(state3, 28, 0, dt, cfg);
    }
    const near12 = runRetarget(state3, 12);
    assert.equal(near12.settled, true, "Mid-flight near-retarget -> 12 must settle");
    assert.equal(near12.hardZeroStalls, 0, "Near-retarget -> 12 must not hit clamp wall");
    assert.equal(near12.trace[near12.trace.length - 1].position, 12);

    const near20 = runRetarget(state3, 20);
    assert.equal(near20.settled, true, "Mid-flight retarget -> 20 must settle");
    assert.equal(near20.hardZeroStalls, 0, "Near-retarget -> 20 must not hit clamp wall");
    assert.equal(near20.trace[near20.trace.length - 1].position, 20);

    // 3. Impulse at rest: 1000 -> 1000 with initVel = 500 must glide out and settle cleanly (not snap in 1 frame)
    const impulse = runRetarget({ position: 1000, velocity: 500 }, 1000);
    assert.equal(impulse.settled, true, "1000 -> 1000 with initVel=500 must settle");
    assert.equal(impulse.hardZeroStalls, 0, "Impulse must not hit clamp wall");
    assert.ok(impulse.trace.length > 5, `Impulse should glide over multiple frames, took ${impulse.trace.length - 1}`);
    assert.ok(
      Math.max(...impulse.trace.map((t) => t.position)) > 1003,
      "Impulse should deflect naturally past 1000 before returning"
    );
    assert.equal(impulse.trace[impulse.trace.length - 1].position, 1000);
  });

  it("recovers cleanly from non-finite frameDtSeconds (NaN, +/-Infinity) and stays stable under high-stiffness/low-damping", () => {
    // Non-finite frameDtSeconds must never stall forever or produce NaN
    for (const badDt of [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      let state = { position: 0, velocity: 0 };
      let settled = false;
      for (let i = 0; i < 600; i++) {
        const res = advanceSpringFrame(state, 28, 0, badDt, SPRING_PRESETS.toggle);
        assert.ok(Number.isFinite(res.position), `Non-finite position on dt=${badDt} frame ${i}`);
        assert.ok(Number.isFinite(res.velocity), `Non-finite velocity on dt=${badDt} frame ${i}`);
        state = { position: res.position, velocity: res.velocity };
        if (res.settled) {
          settled = true;
          break;
        }
      }
      assert.equal(settled, true, `Spring with dt=${badDt} must advance and settle cleanly`);
      assert.equal(state.position, 28);
    }

    // High stiffness (k=1000, c=10 => response ≈ 0.1987, dampingRatio ≈ 0.158) across normal and spike dt
    const underdamped = { response: (2 * Math.PI) / Math.sqrt(1000), dampingRatio: 10 / (2 * Math.sqrt(1000)), precision: 0.05 };
    for (const dt of [1 / 60, 5.0]) {
      const sim = simulateMotion(0, 28, dt, underdamped, 500);
      assert.equal(sim.settled, true, `High-stiffness spring @ dt=${dt} must settle`);
      assert.equal(sim.positions[sim.positions.length - 1], 28);
    }
  });
});
