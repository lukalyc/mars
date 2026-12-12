"""Regression tests locking in the stable press-spring integrator (commit b966a33).

Root cause documented: the ``press`` spring (dampingRatio 0.88, response 0.22) was integrated
with a single explicit-Euler step per animation frame, clamped to 32 ms. Explicit Euler only
stays stable below a step size that shrinks as the spring frequency grows, so above ~30 ms
frames the press spring diverged (the value flipped sign and grew ~30x per frame) and every
``PressableButton`` in both frontends visibly shook, spasmed and grew on slow 4K frames.

The fix integrates each frame in fixed sub-steps of at most 4 ms and clamps the output to
+-0.05 around the target. These tests assert the guard is still present in both sources and
that the preset's physics cannot shake at any frame time.
"""

import math
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

SPRING_SOURCES = [
    REPO_ROOT / "cart-hub/frontend/src/motion/spring.ts",
    REPO_ROOT / "pit-agent/dashboard/src/motion/spring.tsx",
]

# Structure is matched by shape with ``\s*`` around punctuation so these patterns tolerate
# formatting churn (prettier reflows, spacing, renames of unrelated variables).
MAX_STEP_PATTERN = re.compile(r"MAX_STEP_SECONDS\s*=\s*([0-9]*\.?[0-9]+)")
MAX_STEP_LIMIT_SECONDS = 0.005
GUARDS = {
    "per-frame sub-step loop": r"while\s*\(\s*remaining",
    "sub-step cap": r"Math\.min\(\s*MAX_STEP_SECONDS",
    "lower output clamp": r"Math\.min\(\s*1\s*,\s*targetRef\.current\s*\)\s*-\s*0\.05",
    "upper output clamp": r"Math\.max\(\s*1\s*,\s*targetRef\.current\s*\)\s*\+\s*0\.05",
}

# The press preset is read from source so the test tracks the shipped tuning.
PRESS_PRESET_PATTERN = re.compile(r"press:\s*\{\s*dampingRatio:\s*([0-9.]+)\s*,\s*response:\s*([0-9.]+)")

# Mirrored from the TypeScript integrator (the press preset uses precision 0.001).
SUB_STEP_SECONDS = 0.004
PRESS_PRECISION = 0.001

PRESSED_TARGET, RELEASED_TARGET = 0.965, 1.0
SCALE_MIN, SCALE_MAX = 0.95, 1.05
FRAME_SECONDS = (0.0167, 0.033, 0.12, 0.25)
MAX_FRAME_JUMP = 0.06
SETTLE_BUDGET_SECONDS = 1.5


def _press_preset(path: Path) -> tuple[float, float]:
    """Extract (dampingRatio, response) of the ``press`` preset from a spring source."""
    match = PRESS_PRESET_PATTERN.search(path.read_text(encoding="utf-8"))
    assert match is not None, f"{path} has no press preset"
    return float(match.group(1)), float(match.group(2))


def _simulate(
    target: float, position: float, frame_seconds: float, damping_ratio: float, response: float
) -> list[float]:
    """Run frames of ``frame_seconds`` until the spring snaps, returning the scale seen each time.

    The integrator is re-implemented in Python on purpose: pytest has no JS runtime, so this
    guards the shipped preset's *physics* rather than executing the TypeScript module. Each
    phase starts from rest, which is faithful because the phase before it settled exactly.
    """
    omega = 2 * math.pi / response
    scales: list[float] = []
    velocity = elapsed = 0.0
    while elapsed + frame_seconds <= SETTLE_BUDGET_SECONDS:
        remaining = frame_seconds
        while remaining > 1e-9:  # fixed sub-steps, exactly like the TypeScript guard
            step = min(SUB_STEP_SECONDS, remaining)
            remaining -= step
            accel = -omega * omega * (position - target) - 2 * damping_ratio * omega * velocity
            velocity += accel * step
            position += velocity * step

        low = min(1.0, target) - 0.05
        high = max(1.0, target) + 0.05
        clamped = min(max(position, low), high)
        if clamped != position:  # +-0.05 output clamp, zeroing velocity like the TS hook
            position, velocity = clamped, 0.0

        if abs(target - position) < PRESS_PRECISION and abs(velocity) < PRESS_PRECISION * 4:
            scales.append(target)
            break
        scales.append(position)
        elapsed += frame_seconds
    return scales


def test_integrator_sub_steps_and_clamps_output() -> None:
    """Both spring sources must sub-step the frame and clamp output around the target."""
    for spring_path in SPRING_SOURCES:
        source = spring_path.read_text(encoding="utf-8")

        max_step = MAX_STEP_PATTERN.search(source)
        assert max_step is not None, f"{spring_path} has no MAX_STEP_SECONDS guard"
        assert float(max_step.group(1)) <= MAX_STEP_LIMIT_SECONDS, (
            f"{spring_path} MAX_STEP_SECONDS={max_step.group(1)} exceeds {MAX_STEP_LIMIT_SECONDS}"
        )

        for label, pattern in GUARDS.items():
            assert re.search(pattern, source), f"{spring_path} lost the {label}"


def test_press_preset_never_shakes_on_slow_frames() -> None:
    """Press then release must stay inside +-0.05 and settle on 16.7/33/120/250 ms frames."""
    for spring_path in SPRING_SOURCES:
        damping_ratio, response = _press_preset(spring_path)
        assert 0 < damping_ratio < 1 and response > 0, f"{spring_path} press preset out of range"

        for frame_seconds in FRAME_SECONDS:
            label = f"{spring_path.name} @ {frame_seconds * 1000:.1f} ms"
            press = _simulate(PRESSED_TARGET, 1.0, frame_seconds, damping_ratio, response)
            release = _simulate(RELEASED_TARGET, press[-1], frame_seconds, damping_ratio, response)

            for target, scales in ((PRESSED_TARGET, press), (RELEASED_TARGET, release)):
                assert SCALE_MIN <= min(scales) and max(scales) <= SCALE_MAX, (
                    f"{label} scale left [{SCALE_MIN}, {SCALE_MAX}] heading to {target}"
                )
                jump = max((abs(a - b) for a, b in zip(scales, scales[1:])), default=0.0)
                assert jump < MAX_FRAME_JUMP, (
                    f"{label} jumped {jump:.4f} in one frame towards {target} (spasm, not motion)"
                )
                assert abs(scales[-1] - target) < 1e-9, (
                    f"{label} did not settle on {target} within {SETTLE_BUDGET_SECONDS} s"
                )
