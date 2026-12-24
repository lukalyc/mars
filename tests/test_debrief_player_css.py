"""Regression tests for Debrief Player thumbnail color fidelity and source-view layout bounds."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_player_css() -> str:
    return (REPO_ROOT / "debrief-agent/player/src/index.css").read_text(encoding="utf-8")


def _extract_rule_body(css: str, selector: str) -> str:
    pattern = re.compile(re.escape(selector) + r"\s*\{([^}]*)\}", re.MULTILINE)
    match = pattern.search(css)
    assert match is not None, f"CSS rule not found for selector {selector!r}"
    return match.group(1)


def test_debrief_thumbnails_render_in_full_color() -> None:
    css = _read_player_css()
    body = _extract_rule_body(css, ".view-frame img")
    assert "grayscale(" not in body
    assert "filter:" not in body


def test_single_video_and_main_source_views_constrain_width_to_viewport_height() -> None:
    css = _read_player_css()
    single_sheet = _extract_rule_body(css, '.source-sheet[data-split="false"]')
    assert "max-width:" in single_sheet
    assert "100dvh" in single_sheet
    assert "16 / 9" in single_sheet

    source_main = _extract_rule_body(css, ".source-main")
    assert "max-width:" in source_main
    assert "100dvh" in source_main
    assert "16 / 9" in source_main
