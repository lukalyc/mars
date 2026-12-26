"""Regression tests preventing Firefox multi-core CPU burn in the Team 118 starfield theme.

Root cause documented: animated SVG files used as CSS ``background-image`` (288 per-star
``@keyframes`` + 50 ``<feGaussianBlur>`` filters) force Firefox to CPU re-rasterize giant
1720x1180 and 1560x1060 canvases at 60 FPS across multiple threads (~5+ CPU cores).
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

LEGACY_STAR_SVG_NAMES = ("stars-far.svg", "stars-near.svg")
SHARED_THEME_CSS = REPO_ROOT / "shared-ui/theme.css"
SHARED_SKY_TS = REPO_ROOT / "shared-ui/sky.ts"
SHARED_ASSETS_DIR = REPO_ROOT / "shared-ui/assets"

APP_CSS_SHIMS = [
    REPO_ROOT / "pit-agent/dashboard/src/index.css",
    REPO_ROOT / "cart-hub/frontend/src/index.css",
]

APP_SKY_SHIMS = [
    REPO_ROOT / "pit-agent/dashboard/src/sky.ts",
    REPO_ROOT / "cart-hub/frontend/src/sky.ts",
]

SHARED_SKY_REEXPORT_RE = re.compile(
    r"""export\s+(?:\*|\{[\s\S]*?\})\s+from\s+["']\.\./\.\./\.\./shared-ui/sky(?:\.ts)?["']"""
)


def test_star_svgs_removed_and_shared_svgs_are_static_and_blur_free() -> None:
    """Dead stars-*.svg files must remain deleted and shared SVGs must stay static and blur-free."""
    for root in (
        REPO_ROOT / "cart-hub/frontend",
        REPO_ROOT / "pit-agent/dashboard",
        REPO_ROOT / "shared-ui",
    ):
        assert root.is_dir(), f"Expected directory {root}"
        for svg_name in LEGACY_STAR_SVG_NAMES:
            matches = [p for p in root.rglob(svg_name) if "node_modules" not in p.parts]
            assert not matches, f"Legacy starfield SVG must remain removed: {matches}"

    shared_svgs = sorted(SHARED_ASSETS_DIR.glob("*.svg"))
    assert shared_svgs, f"Expected at least one shared SVG asset in {SHARED_ASSETS_DIR}"
    for svg_path in shared_svgs:
        content = svg_path.read_text(encoding="utf-8")
        assert "@keyframes" not in content, f"{svg_path} contains @keyframes"
        assert "animation-name" not in content, f"{svg_path} contains animation-name"
        assert "feGaussianBlur" not in content, f"{svg_path} contains feGaussianBlur"


def test_css_uses_canvas_starfield_not_svg_backgrounds() -> None:
    """shared-ui/theme.css must mount .sky-canvas and no CSS file may reference stars-*.svg."""
    shared_css = SHARED_THEME_CSS.read_text(encoding="utf-8")
    assert ".sky-canvas" in shared_css, f"{SHARED_THEME_CSS} missing .sky-canvas rule"
    for css_path in (SHARED_THEME_CSS, *APP_CSS_SHIMS):
        content = css_path.read_text(encoding="utf-8")
        assert "stars-far.svg" not in content, f"{css_path} still references stars-far.svg"
        assert "stars-near.svg" not in content, f"{css_path} still references stars-near.svg"


def test_shared_starfield_files_stay_in_sync() -> None:
    """Pit Agent and Cart Hub must share identical shims pointing to shared-ui and pause when hidden."""
    sky_bytes = [p.read_bytes() for p in APP_SKY_SHIMS]
    assert sky_bytes[0] == sky_bytes[1]
    for shim_path in APP_SKY_SHIMS:
        shim_src = shim_path.read_text(encoding="utf-8")
        assert SHARED_SKY_REEXPORT_RE.search(shim_src), (
            f"{shim_path} must re-export from ../../../shared-ui/sky"
        )

    shared_sky_src = SHARED_SKY_TS.read_text(encoding="utf-8")
    assert "document.hidden" in shared_sky_src
    assert "prefers-reduced-motion: reduce" in shared_sky_src

    css_bytes = [p.read_bytes() for p in APP_CSS_SHIMS]
    assert css_bytes[0] == css_bytes[1]
    for shim_path in APP_CSS_SHIMS:
        shim_src = shim_path.read_text(encoding="utf-8")
        assert '@import "../../../shared-ui/theme.css";' in shim_src, (
            f"{shim_path} must import ../../../shared-ui/theme.css"
        )


def test_pit_parallax_toggle_persists_in_local_storage() -> None:
    """Pit UI exposes a persistent starfield parallax toggle wired to shared-ui/sky.ts."""
    sky_src = SHARED_SKY_TS.read_text(encoding="utf-8")
    assert "getParallaxEnabled" in sky_src
    assert "setParallaxEnabled" in sky_src
    assert "localStorage" in sky_src
    assert "team118.sky.parallax" in sky_src

    settings_src = (
        REPO_ROOT / "pit-agent/dashboard/src/components/PitSettingsModal.tsx"
    ).read_text(encoding="utf-8")
    assert "pit-toggle-parallax" in settings_src
    assert "setParallaxEnabled" in settings_src
    assert "getParallaxEnabled" in settings_src
