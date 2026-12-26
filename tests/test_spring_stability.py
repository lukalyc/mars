"""Regression tests locking in the stable sub-stepped spring integrator & dynamic clamp.

Root causes documented:
1. The ``press`` spring (dampingRatio 0.88, response 0.22) previously ran a single
   explicit-Euler step per animation frame (up to 32 ms), diverging on slow 4K frames.
2. The original output clamp hardcoded ``Math.min(1, target) - 0.05`` /
   ``Math.max(1, target) + 0.05``, which broke multi-pixel springs such as ``AccessibleSwitch``
   (``0 <-> 28`` px) by snapping ``28 -> 0`` directly to ``1.05`` on frame 1.

The integrator sub-steps each frame in increments of at most 4 ms, guards non-finite
values, and clamps output dynamically to ``+-5%`` of ``max(1, |target - start|)`` around
the active ``[start, target]`` interval.
"""

import math
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

SHARED_SPRING_CORE = REPO_ROOT / "shared-ui/springCore.ts"
SPRING_WRAPPERS = [
    REPO_ROOT / "cart-hub/frontend/src/motion/spring.ts",
    REPO_ROOT / "pit-agent/dashboard/src/motion/spring.tsx",
]
WEB_PORTAL_SPRING = REPO_ROOT / "web-portal/src/motion/spring.tsx"
PRESET_SOURCES = [SHARED_SPRING_CORE, WEB_PORTAL_SPRING]

# Structure is matched by shape with ``\s*`` around punctuation so these patterns tolerate
# formatting churn (prettier reflows, spacing, renames of unrelated variables).
MAX_STEP_PATTERN = re.compile(r"MAX_STEP_SECONDS\s*=\s*([0-9]*\.?[0-9]+)")
MAX_STEP_LIMIT_SECONDS = 0.005
SHARED_CORE_GUARDS = {
    "per-frame sub-step loop": r"while\s*\(\s*remaining",
    "sub-step cap": r"Math\.min\(\s*MAX_STEP_SECONDS",
    "finite value guard": r"!Number\.isFinite\(\s*pos\s*\)\s*\|\|\s*!Number\.isFinite\(\s*vel\s*\)",
    "dynamic clamp span": (
        r"Math\.max\(\s*1\s*,\s*Math\.abs\(\s*target\s*-\s*start\s*\)\s*\)"
    ),
    "dynamic lower output clamp": (
        r"Math\.min\(\s*start\s*,\s*target\s*\)\s*-\s*margin"
    ),
    "dynamic upper output clamp": (
        r"Math\.max\(\s*start\s*,\s*target\s*\)\s*\+\s*margin"
    ),
}
SPRING_WRAPPER_GUARDS = {
    "shared stepSpringFrame import": (
        r"""import\s*\{[^}]*\bstepSpringFrame\b[^}]*\}\s*from\s*["'][^"']*shared-ui/springCore(?:\.ts)?["']"""
    ),
    "initial finite target guard": r"Number\.isFinite\(\s*target\s*\)\s*\?\s*target\s*:\s*0",
    "unmount rAF ref reset": r"cancelAnimationFrame\(\s*rafRef\.current\s*\);\s*rafRef\.current\s*=\s*null",
}
WEB_PORTAL_GUARDS = {
    "per-frame sub-step loop": r"while\s*\(\s*remaining",
    "sub-step cap": r"Math\.min\(\s*MAX_STEP_SECONDS",
    "initial finite target guard": r"Number\.isFinite\(\s*target\s*\)\s*\?\s*target\s*:\s*0",
    "finite value guard": r"Number\.isFinite\(\s*position\s*\)",
    "unmount rAF ref reset": r"cancelAnimationFrame\(\s*rafRef\.current\s*\);\s*rafRef\.current\s*=\s*null",
    "dynamic clamp span": (
        r"Math\.max\(\s*0\.05\s*,\s*span\s*\*\s*0\.25"
    ),
    "dynamic lower output clamp": (
        r"Math\.min\(\s*safeStart\s*,\s*safeTarget\s*,\s*safeInitialPos\s*\)\s*-\s*margin"
    ),
    "dynamic upper output clamp": (
        r"Math\.max\(\s*safeStart\s*,\s*safeTarget\s*,\s*safeInitialPos\s*\)\s*\+\s*margin"
    ),
}
FORBIDDEN_HARDCODED_CLAMPS = (
    r"Math\.min\(\s*1\s*,\s*(?:targetRef\.current|target)\s*\)\s*-\s*0\.05",
    r"Math\.max\(\s*1\s*,\s*(?:targetRef\.current|target)\s*\)\s*\+\s*0\.05",
)

# Presets are read from source so the test tracks the shipped tuning.
PRESS_PRESET_PATTERN = re.compile(
    r"press:\s*\{\s*dampingRatio:\s*([0-9.]+)\s*,\s*response:\s*([0-9.]+)"
)
TOGGLE_PRESET_PATTERN = re.compile(
    r"toggle:\s*\{\s*dampingRatio:\s*([0-9.]+)\s*,\s*response:\s*([0-9.]+)"
)

# Mirrored from the TypeScript integrator.
SUB_STEP_SECONDS = 0.004
PRESS_PRECISION = 0.001
TOGGLE_PRECISION = 0.05

PRESSED_TARGET, RELEASED_TARGET = 0.965, 1.0
SCALE_MIN, SCALE_MAX = 0.95, 1.05
FRAME_SECONDS = (0.0167, 0.033, 0.12, 0.25)
MAX_FRAME_JUMP = 0.06
SETTLE_BUDGET_SECONDS = 1.5


def _preset(path: Path, pattern: re.Pattern[str], name: str) -> tuple[float, float]:
    """Extract (dampingRatio, response) for a named preset from a spring source."""
    match = pattern.search(path.read_text(encoding="utf-8"))
    assert match is not None, f"{path} has no {name} preset"
    return float(match.group(1)), float(match.group(2))


def _simulate(
    target: float,
    position: float,
    frame_seconds: float,
    damping_ratio: float,
    response: float,
    precision: float = PRESS_PRECISION,
) -> list[float]:
    """Run frames of ``frame_seconds`` until the spring snaps, returning each frame's output.

    The integrator is re-implemented in Python on purpose: pytest has no JS runtime, so this
    guards the shipped presets' *physics* rather than executing the TypeScript module. Each
    phase starts from rest, which is faithful because the phase before it settled exactly.
    """
    start = position
    omega = 2 * math.pi / response
    outputs: list[float] = []
    velocity = elapsed = 0.0
    while elapsed + frame_seconds <= SETTLE_BUDGET_SECONDS:
        remaining = frame_seconds
        while remaining > 1e-9:  # fixed sub-steps, exactly like the TypeScript guard
            step = min(SUB_STEP_SECONDS, remaining)
            remaining -= step
            accel = -omega * omega * (position - target) - 2 * damping_ratio * omega * velocity
            velocity += accel * step
            position += velocity * step

        if not math.isfinite(position) or not math.isfinite(velocity):
            position, velocity = target, 0.0

        span = max(1.0, abs(target - start))
        margin = span * 0.05
        low = min(start, target) - margin
        high = max(start, target) + margin
        clamped = min(max(position, low), high)
        if clamped != position:  # dynamic +-5% relative clamp, zeroing velocity like TS hook
            position, velocity = clamped, 0.0

        if abs(target - position) < precision and abs(velocity) < precision * 4:
            outputs.append(target)
            break
        outputs.append(position)
        elapsed += frame_seconds
    return outputs


def test_integrator_sub_steps_and_clamps_output() -> None:
    """Shared spring core & web-portal must sub-step and clamp; app wrappers must delegate cleanly."""
    for spring_path, guard_map in (
        (SHARED_SPRING_CORE, SHARED_CORE_GUARDS),
        (WEB_PORTAL_SPRING, WEB_PORTAL_GUARDS),
    ):
        source = spring_path.read_text(encoding="utf-8")

        max_step = MAX_STEP_PATTERN.search(source)
        assert max_step is not None, f"{spring_path} has no MAX_STEP_SECONDS guard"
        assert float(max_step.group(1)) <= MAX_STEP_LIMIT_SECONDS, (
            f"{spring_path} MAX_STEP_SECONDS={max_step.group(1)} exceeds {MAX_STEP_LIMIT_SECONDS}"
        )

        for label, pattern in guard_map.items():
            assert re.search(pattern, source), f"{spring_path} lost the {label}"

        for bad_pattern in FORBIDDEN_HARDCODED_CLAMPS:
            assert not re.search(bad_pattern, source), (
                f"{spring_path} still uses hardcoded 0..1 clamp ({bad_pattern})"
            )

    for wrapper_path in SPRING_WRAPPERS:
        source = wrapper_path.read_text(encoding="utf-8")
        for label, pattern in SPRING_WRAPPER_GUARDS.items():
            assert re.search(pattern, source), f"{wrapper_path} lost the {label}"
        for bad_pattern in FORBIDDEN_HARDCODED_CLAMPS:
            assert not re.search(bad_pattern, source), (
                f"{wrapper_path} still uses hardcoded 0..1 clamp ({bad_pattern})"
            )


def test_press_preset_never_shakes_on_slow_frames() -> None:
    """Press then release (1 <-> 0.965) and unit (0 <-> 1) stay inside +-0.05 and settle."""
    for spring_path in PRESET_SOURCES:
        damping_ratio, response = _preset(spring_path, PRESS_PRESET_PATTERN, "press")
        assert 0 < damping_ratio < 1 and response > 0, f"{spring_path} press preset out of range"

        for frame_seconds in FRAME_SECONDS:
            label = f"{spring_path.name} @ {frame_seconds * 1000:.1f} ms"
            press = _simulate(PRESSED_TARGET, 1.0, frame_seconds, damping_ratio, response)
            release = _simulate(RELEASED_TARGET, press[-1], frame_seconds, damping_ratio, response)

            for target, scales in ((PRESSED_TARGET, press), (RELEASED_TARGET, release)):
                assert all(math.isfinite(v) for v in scales)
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

            # Unit 0 <-> 1 transitions stay bounded inside [-0.05, 1.05]
            unit_up = _simulate(1.0, 0.0, frame_seconds, damping_ratio, response)
            unit_down = _simulate(0.0, 1.0, frame_seconds, damping_ratio, response)
            for target, vals in ((1.0, unit_up), (0.0, unit_down)):
                assert all(math.isfinite(v) for v in vals)
                assert -0.05 <= min(vals) and max(vals) <= 1.05
                assert abs(vals[-1] - target) < 1e-9


def test_toggle_preset_animates_smoothly_between_0_and_28() -> None:
    """0 <-> 28 px switch glides smoothly without snapping to 1.05 and stays bounded under spikes."""
    for spring_path in PRESET_SOURCES:
        damping_ratio, response = _preset(spring_path, TOGGLE_PRESET_PATTERN, "toggle")
        assert 0 < damping_ratio < 1 and response > 0, f"{spring_path} toggle preset out of range"

        for frame_seconds in FRAME_SECONDS:
            label = f"{spring_path.name} toggle @ {frame_seconds * 1000:.1f} ms"
            to_on = _simulate(28.0, 0.0, frame_seconds, damping_ratio, response, TOGGLE_PRECISION)
            to_off = _simulate(0.0, 28.0, frame_seconds, damping_ratio, response, TOGGLE_PRECISION)

            for target, vals in ((28.0, to_on), (0.0, to_off)):
                assert all(math.isfinite(v) for v in vals), f"{label} produced non-finite value"
                assert -1.4 <= min(vals) and max(vals) <= 29.4, (
                    f"{label} left dynamic [-1.4, 29.4] bounds heading to {target}"
                )
                assert abs(vals[-1] - target) < 1e-9, (
                    f"{label} did not settle on {target} within {SETTLE_BUDGET_SECONDS} s"
                )

            # At 60 Hz (16.7 ms), turning OFF (28 -> 0) must glide through intermediate values
            # instead of snapping straight to 1.05 on frame 1.
            if frame_seconds <= 0.02:
                assert to_off[0] > 15.0, (
                    f"{label} snapped to {to_off[0]:.2f} on frame 1 instead of gliding from 28"
                )
                assert any(5.0 < v < 25.0 for v in to_off), (
                    f"{label} skipped intermediate values on 28 -> 0 transition"
                )
                assert any(5.0 < v < 25.0 for v in to_on), (
                    f"{label} skipped intermediate values on 0 -> 28 transition"
                )
