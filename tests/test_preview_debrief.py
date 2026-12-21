"""Tests for tools/preview_debrief.py synthetic title-card builder and preview FastAPI app."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tools.preview_debrief import (
    build_title_card_ffmpeg_args,
    create_preview_app,
    escape_ffmpeg_drawtext_path,
    escape_ffmpeg_drawtext_text,
    seed_preview_archive,
)


def test_seed_preview_archive_creates_events_matches_and_idempotently_reuses(tmp_path: Path) -> None:
    archive = tmp_path / "preview_archive"
    first = seed_preview_archive(archive, reset=False, ffmpeg_bin=None)
    assert first["seeded"] is True
    assert first["mode"] == "synthetic_webm_fallback"
    assert first["bundle_count"] == 7

    second = seed_preview_archive(archive, reset=False, ffmpeg_bin=None)
    assert second["seeded"] is False
    assert second["mode"] == "existing"
    assert second["bundle_count"] == 7

    reset_info = seed_preview_archive(archive, reset=True, ffmpeg_bin=None)
    assert reset_info["seeded"] is True
    assert reset_info["bundle_count"] == 7


def test_build_title_card_ffmpeg_args_escapes_paths_and_supports_fallback(tmp_path: Path) -> None:
    out_mp4 = tmp_path / "Q17_Field-side.mp4"
    win_font = r"C:\Windows\Fonts\arialbd.ttf"
    assert escape_ffmpeg_drawtext_path(win_font) == r"C\:/Windows/Fonts/arialbd.ttf"
    assert escape_ffmpeg_drawtext_text("Q17: Test 100%") == r"Q17\: Test 100\%"

    cmd = build_title_card_ffmpeg_args(
        out_mp4,
        ffmpeg_bin=Path("ffmpeg"),
        event_title="Houston District",
        match_label="Q17",
        view_label="Field-side",
        season_year=2026,
        duration_s=12.0,
        font_path=Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        use_drawtext=True,
    )
    assert "-filter_complex" in cmd
    assert "libx264" in cmd
    assert "yuv420p" in cmd
    assert "+faststart" in cmd
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "[0:v]color=" not in fc
    assert "[0:v]drawbox=" in fc
    assert "TEAM 118 ROBONAUTS" in fc
    assert "2026 - Houston District" in fc
    assert "Match Q17" in fc
    assert "Field-side" in fc
    assert "concat=n=2:v=1:a=0" in fc

    fallback_cmd = build_title_card_ffmpeg_args(
        out_mp4,
        ffmpeg_bin=Path("ffmpeg"),
        event_title="Houston District",
        match_label="Q17",
        view_label="Field-side",
        season_year=2026,
        use_drawtext=False,
    )
    fallback_fc = fallback_cmd[fallback_cmd.index("-filter_complex") + 1]
    assert "[0:v]color=" not in fallback_fc
    assert "[0:v]drawbox=" in fallback_fc
    assert "drawtext=" not in fallback_fc
    assert "concat=n=2:v=1:a=0" in fallback_fc


def test_create_preview_app_serves_events_matches_and_video_ranges(tmp_path: Path) -> None:
    archive = tmp_path / "preview_archive"
    seed_preview_archive(archive, reset=True, ffmpeg_bin=None)
    app = create_preview_app(archive, port=8095, host="127.0.0.1")

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["service"] == "debrief-agent"
        assert hdata["cart_active_event"] == "2026_Houston"

        events_resp = client.get("/api/events")
        assert events_resp.status_code == 200
        edata = events_resp.json()
        assert edata["active_event_dir"] == "2026_Houston"
        event_dirs = {e["event_dir"] for e in edata["events"]}
        assert {"2026_Houston", "2026_Waco"}.issubset(event_dirs)

        matches_resp = client.get("/api/events/2026_Houston/matches?sort=match")
        assert matches_resp.status_code == 200
        names = [m["display_name"] for m in matches_resp.json()["matches"]]
        assert names == ["P1", "Q7", "Q17", "Q42", "E1"]

        q42 = next(m for m in matches_resp.json()["matches"] if m["display_name"] == "Q42")
        assert len(q42["videos"]) == 4
        field_url = next(v["url"] for v in q42["videos"] if v["source_group"] == "field")

        full = client.get(field_url)
        assert full.status_code == 200
        assert full.headers.get("accept-ranges") == "bytes"
        assert len(full.content) > 100

        partial = client.get(field_url, headers={"Range": "bytes=0-63"})
        assert partial.status_code == 206
        assert partial.headers.get("content-range", "").startswith("bytes 0-63/")
        assert len(partial.content) == 64

        p1 = next(m for m in matches_resp.json()["matches"] if m["display_name"] == "P1")
        assert any(v["is_avi_only"] and not v["playable"] for v in p1["videos"])
