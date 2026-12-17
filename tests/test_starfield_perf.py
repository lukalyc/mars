"""Regression tests preventing Firefox multi-core CPU burn in the Team 118 starfield theme.

Root cause documented: animated SVG files used as CSS ``background-image`` (288 per-star
``@keyframes`` + 50 ``<feGaussianBlur>`` filters) force Firefox to CPU re-rasterize giant
1720x1180 and 1560x1060 canvases at 60 FPS across multiple threads (~5+ CPU cores).
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

STAR_SVGS = [
    REPO_ROOT / "pit-agent/dashboard/src/assets/stars-far.svg",
    REPO_ROOT / "pit-agent/dashboard/src/assets/stars-near.svg",
    REPO_ROOT / "cart-hub/frontend/src/assets/stars-far.svg",
    REPO_ROOT / "cart-hub/frontend/src/assets/stars-near.svg",
]

THEME_CSS_FILES = [
    REPO_ROOT / "pit-agent/dashboard/src/index.css",
    REPO_ROOT / "cart-hub/frontend/src/index.css",
]

SKY_TS_FILES = [
    REPO_ROOT / "pit-agent/dashboard/src/sky.ts",
    REPO_ROOT / "cart-hub/frontend/src/sky.ts",
]


def test_star_svgs_are_static_and_blur_free() -> None:
    """Star SVGs must never contain per-element CSS animations or Gaussian blur filters."""
    for svg_path in STAR_SVGS:
        content = svg_path.read_text(encoding="utf-8")
        assert "@keyframes" not in content, f"{svg_path} contains @keyframes"
        assert "animation-name" not in content, f"{svg_path} contains animation-name"
        assert "feGaussianBlur" not in content, f"{svg_path} contains feGaussianBlur"


def test_css_uses_canvas_starfield_not_svg_backgrounds() -> None:
    """Theme CSS must mount .sky-canvas instead of tiled animated SVG background-images."""
    for css_path in THEME_CSS_FILES:
        content = css_path.read_text(encoding="utf-8")
        assert ".sky-canvas" in content, f"{css_path} missing .sky-canvas rule"
        assert "stars-far.svg" not in content, f"{css_path} still references stars-far.svg"
        assert "stars-near.svg" not in content, f"{css_path} still references stars-near.svg"


def test_shared_starfield_files_stay_in_sync() -> None:
    """Pit Agent and Cart Hub must share identical sky.ts & index.css."""
    sky_contents = [p.read_text(encoding="utf-8") for p in SKY_TS_FILES]
    assert sky_contents[0] == sky_contents[1]
    assert "document.hidden" in sky_contents[0]
    assert "prefers-reduced-motion: reduce" in sky_contents[0]

    pit_css = (REPO_ROOT / "pit-agent/dashboard/src/index.css").read_text(encoding="utf-8")
    cart_css = (REPO_ROOT / "cart-hub/frontend/src/index.css").read_text(encoding="utf-8")
    assert pit_css == cart_css


def test_pit_parallax_toggle_persists_in_local_storage() -> None:
    """Pit UI exposes a persistent starfield parallax toggle wired to sky.ts."""
    sky_src = SKY_TS_FILES[0].read_text(encoding="utf-8")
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
