"""Seed isolated Pit Agent and Cart Hub instances for Playwright E2E tests."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUIRED_FRONTEND_BUILDS: tuple[tuple[str, Path, str], ...] = (
    (
        "Cart Hub frontend",
        REPO_ROOT / "cart-hub" / "frontend" / "dist" / "index.html",
        "npm --prefix cart-hub/frontend ci && npm --prefix cart-hub/frontend run build",
    ),
    (
        "Pit Agent dashboard",
        REPO_ROOT / "pit-agent" / "dashboard" / "dist" / "index.html",
        "npm --prefix pit-agent/dashboard ci && npm --prefix pit-agent/dashboard run build",
    ),
    (
        "Debrief Agent video player",
        REPO_ROOT / "debrief-agent" / "player" / "dist" / "index.html",
        "npm --prefix debrief-agent/player ci && npm --prefix debrief-agent/player run build",
    ),
)
E2E_READY_PREFIX = "E2E_READY:"


def _check_frontend_builds() -> None:
    """Fail fast before binding ports or allocating temp dirs if UI dist bundles are missing."""
    missing = [(label, path, cmd) for label, path, cmd in REQUIRED_FRONTEND_BUILDS if not path.is_file()]
    if not missing:
        return
    lines = ["ERROR: Missing built frontend dist bundle(s) required for Playwright E2E tests:"]
    for label, path, _ in missing:
        lines.append(f"  - {label}: {path}")
    lines.append("")
    lines.append("Build the missing frontend(s) first:")
    for _, _, cmd in missing:
        lines.append(f"  {cmd}")
    print("\n".join(lines), file=sys.stderr, flush=True)
    sys.exit(2)


for _pkg in (
    Path(__file__).resolve().parent,
    REPO_ROOT / "shared",
    REPO_ROOT / "pit-agent",
    REPO_ROOT / "cart-hub" / "backend",
    REPO_ROOT / "debrief-agent",
):
    if str(_pkg) not in sys.path:
        sys.path.insert(0, str(_pkg))

import pit_agent.app as pit_app_mod  # noqa: E402
import pit_agent.launcher as pit_launcher_mod  # noqa: E402
import uvicorn  # noqa: E402
from cart_hub.app import CartHubController  # noqa: E402
from cart_hub.app import create_app as create_cart_app  # noqa: E402
from cart_hub.config import CartConfig  # noqa: E402
from debrief_agent.app import DebriefAgentController  # noqa: E402
from debrief_agent.app import create_app as create_debrief_app  # noqa: E402
from debrief_agent.config import DebriefConfig  # noqa: E402
from frc_match_core.models import BundleFileEntry  # noqa: E402
from frc_match_core.parser import parse_manual_match_label  # noqa: E402
from frc_match_core.storage import BundleStore  # noqa: E402
from frc_match_core.wpilog_inspector import build_synthetic_wpilog  # noqa: E402
from pit_agent.app import PitAgentController  # noqa: E402
from pit_agent.app import create_app as create_pit_app  # noqa: E402
from pit_agent.config import PitConfig  # noqa: E402
from pit_agent.updater import ReleaseMetadata  # noqa: E402
from synthetic_video import build_synthetic_webm  # noqa: E402


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start seeded Pit Agent and Cart Hub servers for E2E tests.")
    parser.add_argument(
        "--active-match",
        default=None,
        help="Optional initial Active Match label on Cart Hub (e.g., Q42). Defaults to cold-start UNSET.",
    )
    return parser.parse_args(argv)


def _validate_active_match(active_match: str | None) -> tuple[str, int] | None:
    if not active_match:
        return None
    parsed = parse_manual_match_label(active_match)
    if parsed is None:
        print(
            f"ERROR: Invalid --active-match value {active_match!r} (expected e.g. Q42, P3, E1).",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(2)
    return parsed


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed_wpilog_bundle(
    store: BundleStore,
    *,
    template_bytes: bytes,
    template_sha: str,
    event_code: str,
    season_year: int,
    match_type: str | None,
    match_number: int | None,
    display_name: str,
    captured_at: datetime,
    bundle_kind: str | None = None,
    event_dir: str | None = None,
    match_dir: str | None = None,
    bundle_id: str | None = None,
    drive_approval: str | None = None,
    file_stem: str | None = None,
    fms_match_label: str | None = None,
    sort_confidence: str = "verified",
    sort_reason: str | None = None,
    suggested_match_label: str | None = None,
) -> None:
    bdir, _ = store.ensure_bundle(
        event_code=event_code,
        season_year=season_year,
        match_type=match_type,
        match_number=match_number,
        display_name=display_name,
        event_dir=event_dir,
        match_dir=match_dir,
        bundle_id=bundle_id,
        bundle_kind=bundle_kind,  # type: ignore[arg-type]
        drive_approval=drive_approval,  # type: ignore[arg-type]
    )
    stem = file_stem if file_stem is not None else display_name
    rel = f"robot/FRC_{stem}.wpilog"
    dest = bdir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(template_bytes)
    entry = BundleFileEntry(
        relative_path=rel,
        category="robot_log",
        original_filename=f"FRC_{stem}.wpilog",
        size_bytes=len(template_bytes),
        sha256=template_sha,
        source_device="roborio",
        captured_at=captured_at,
        ingested_at=captured_at,
        sort_confidence=sort_confidence,  # type: ignore[arg-type]
        sort_reason=sort_reason,
        suggested_match_label=suggested_match_label,
        fms_match_label=fms_match_label,
        fms_event_code=event_code if fms_match_label else None,
        wpilog_was_enabled=True,
        wpilog_enabled_seconds=135.0,
        wpilog_had_auto=True,
        wpilog_had_teleop=True,
    )
    store.record_file(bdir, entry, reset_downstream_sync=False)


def _seed_debrief_bundle(
    store: BundleStore,
    *,
    bundle_id: str,
    event_code: str,
    season_year: int,
    match_type: str | None,
    match_number: int | None,
    display_name: str,
    captured_at: datetime,
    media_files: list[tuple[str, str, str, bytes, str]],
    wpilog_bytes: bytes | None = None,
    wpilog_sha: str | None = None,
    bundle_kind: str = "match",
    event_dir: str | None = None,
    match_dir: str | None = None,
    drive_approval: str = "approved",
) -> None:
    bdir, _ = store.ensure_bundle(
        event_code=event_code,
        season_year=season_year,
        match_type=match_type,
        match_number=match_number,
        display_name=display_name,
        event_dir=event_dir,
        match_dir=match_dir,
        bundle_id=bundle_id,
        bundle_kind=bundle_kind,  # type: ignore[arg-type]
        drive_approval=drive_approval,  # type: ignore[arg-type]
    )
    for rel, category, source_device, raw_bytes, sha in media_files:
        dest = bdir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)
        entry = BundleFileEntry(
            relative_path=rel,
            category=category,  # type: ignore[arg-type]
            original_filename=Path(rel).name,
            size_bytes=len(raw_bytes),
            sha256=sha,
            source_device=source_device,
            captured_at=captured_at,
            ingested_at=captured_at,
            sort_confidence="verified",
        )
        store.record_file(bdir, entry, reset_downstream_sync=False)
    if wpilog_bytes is not None and wpilog_sha is not None:
        log_stem = match_dir if match_dir is not None else display_name
        rel = f"robot/FRC_20260401_{event_code}_{log_stem}.wpilog"
        dest = bdir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(wpilog_bytes)
        log_entry = BundleFileEntry(
            relative_path=rel,
            category="robot_log",
            original_filename=Path(rel).name,
            size_bytes=len(wpilog_bytes),
            sha256=wpilog_sha,
            source_device="roborio",
            captured_at=captured_at,
            ingested_at=captured_at,
            fms_match_label=display_name,
            fms_event_code=event_code,
            wpilog_was_enabled=True,
            wpilog_enabled_seconds=135.0,
            wpilog_had_auto=True,
            wpilog_had_teleop=True,
        )
        store.record_file(bdir, log_entry, reset_downstream_sync=False)
    manifest = store.load_manifest(bdir)
    if manifest is not None:
        manifest.created_at = captured_at
        manifest.updated_at = captured_at
        store.save_manifest(bdir, manifest)


def _seed_pit_install_and_migrations(pit_install_root: Path) -> None:
    """Seed a managed Pit install layout with Cart config migration schema (boolean + string + integer)."""
    deploy_dir = pit_install_root / "current" / "deploy"
    deploy_dir.mkdir(parents=True, exist_ok=True)
    (deploy_dir / "deploy.ps1").write_text("# E2E stub deploy script\n", encoding="utf-8")
    (pit_install_root / "current" / "release-manifest.json").write_text(
        json.dumps({"version": "1.1.0", "git_commit": "e2eseed"}),
        encoding="utf-8",
    )

    repo_migrations_path = REPO_ROOT / "deploy" / "cart-config-migrations.json"
    entries: list[dict[str, Any]] = json.loads(repo_migrations_path.read_text(encoding="utf-8-sig"))
    if not any(item.get("key") == "media_recency_minutes" for item in entries):
        entries.append(
            {
                "key": "media_recency_minutes",
                "label": "Media Recency Window (min)",
                "description": "Minutes within which field camera clips attach to the Active Match.",
                "type": "integer",
                "default": 45,
                "since_version": "1.2.0",
                "required_if_missing": True,
            }
        )
    (deploy_dir / "cart-config-migrations.json").write_text(
        json.dumps(entries, indent=2),
        encoding="utf-8",
    )


async def _main(parsed_active_match: tuple[str, int] | None) -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="mars_e2e_"))
    pit_ctrl: PitAgentController | None = None
    cart_ctrl: CartHubController | None = None
    debrief_cart_ctrl: CartHubController | None = None
    debrief_ctrl: DebriefAgentController | None = None
    installed_loop_signals: list[signal.Signals] = []
    loop = asyncio.get_running_loop()

    try:
        pit_port = _free_port()
        cart_port = _free_port()
        debrief_cart_port = _free_port()
        debrief_port = _free_port()

        dummy_ascope = tmp_root / "AdvantageScope.exe"
        if os.name == "nt":
            dummy_ascope.write_bytes(b"MZ_E2E_DUMMY")
        else:
            dummy_ascope.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            dummy_ascope.chmod(0o755)

        template_wpilog = tmp_root / "template.wpilog"
        build_synthetic_wpilog(
            template_wpilog,
            enabled_segments=[(1.0, 16.0, True), (19.0, 139.0, False)],
            total_duration_s=145.0,
            fms_attached=True,
        )
        template_bytes = template_wpilog.read_bytes()
        template_sha = hashlib.sha256(template_bytes).hexdigest()

        # Disable host auto-detection of AdvantageScope unless explicitly configured in Pit Settings.
        def _e2e_find_ascope(configured_path: str | None = None) -> Path | None:
            if not configured_path or not configured_path.strip():
                return None
            p = Path(configured_path.strip().strip('"'))
            if p.is_file():
                return p
            if p.is_dir() and (p / "AdvantageScope.exe").is_file():
                return p / "AdvantageScope.exe"
            return None

        pit_app_mod.find_advantagescope_executable = _e2e_find_ascope
        pit_launcher_mod.find_advantagescope_executable = _e2e_find_ascope

        pit_install_root = tmp_root / "pit_install"
        _seed_pit_install_and_migrations(pit_install_root)

        pit_cfg = PitConfig(
            archive_root=str(tmp_root / "pit_archive"),
            data_dir=str(tmp_root / "pit_data"),
            install_root=str(pit_install_root),
            dashboard_port=pit_port,
            cart_hub_url=f"http://127.0.0.1:{cart_port}",
            ffmpeg_enabled=False,
            rclone_enabled=False,
            enable_mdns=False,
            scan_system_drives=False,
            update_check_enabled=False,
            advantagescope_exe=None,
            active_event_code="Manor",
        )
        pit_ctrl = PitAgentController(pit_cfg, config_path=tmp_root / "pit-config.yaml")
        await pit_ctrl.initialize()

        base_ts = datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc)
        # Seed 135 matches across 2 events (70 Manor + 65 TXCLE).
        for idx in range(1, 71):
            _seed_wpilog_bundle(
                pit_ctrl.store,
                template_bytes=template_bytes,
                template_sha=template_sha,
                event_code="Manor",
                season_year=2026,
                match_type="Q",
                match_number=idx,
                display_name=f"Q{idx}",
                captured_at=base_ts + timedelta(minutes=idx * 6),
            )
        for idx in range(1, 66):
            _seed_wpilog_bundle(
                pit_ctrl.store,
                template_bytes=template_bytes,
                template_sha=template_sha,
                event_code="TXCLE",
                season_year=2026,
                match_type="Q",
                match_number=idx,
                display_name=f"Q{idx}",
                captured_at=base_ts + timedelta(days=-7, minutes=idx * 6),
            )

        # Seed 2 Needs Review bundles (Q71, Q72) so compute_drive_approval sets drive_approval="pending_review".
        for idx in (71, 72):
            _seed_wpilog_bundle(
                pit_ctrl.store,
                template_bytes=template_bytes,
                template_sha=template_sha,
                event_code="Manor",
                season_year=2026,
                match_type="Q",
                match_number=idx,
                display_name=f"Q{idx}",
                event_dir="2026_Manor",
                captured_at=base_ts + timedelta(minutes=idx * 6),
                sort_confidence="needs_review",
                sort_reason="Non-FMS log matched by timestamp",
                suggested_match_label=f"Q{idx}",
            )

        # Seed 1 local-only Test Run bundle in 2026_Manor (>10ms newer updated_at than Q72).
        time.sleep(0.015)
        _seed_wpilog_bundle(
            pit_ctrl.store,
            template_bytes=template_bytes,
            template_sha=template_sha,
            event_code="Manor",
            season_year=2026,
            match_type=None,
            match_number=None,
            display_name="Test 04-01 14:30",
            event_dir="2026_Manor",
            match_dir="Test_20260401_143000",
            file_stem="Test_20260401_143000",
            captured_at=base_ts + timedelta(minutes=30),
            bundle_kind="test",
            drive_approval="local_only",
        )

        # Seed 2 _UNSORTED bundles on Pit (supports recovery + 2-step delete cancel/confirm).
        for idx in (1, 2):
            _seed_wpilog_bundle(
                pit_ctrl.store,
                template_bytes=template_bytes,
                template_sha=template_sha,
                event_code="_UNSORTED",
                season_year=2026,
                match_type=None,
                match_number=None,
                display_name=f"UNSORTED_PIT_0{idx}",
                event_dir="_UNSORTED",
                match_dir=f"RUN_PIT_0{idx}",
                captured_at=base_ts + timedelta(minutes=idx),
                bundle_kind="unsorted",
                drive_approval="local_only",
            )
        pit_ctrl.cloud_uploader.refresh_review_counts()

        cart_cfg = CartConfig(
            data_dir=str(tmp_root / "cart_data"),
            http_host="127.0.0.1",
            http_port=cart_port,
            default_event_code="Manor",
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
            ffmpeg_enabled=False,
            limelights=[],
        )
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        await cart_ctrl.state.set_active_event("Manor", source="pit")

        if parsed_active_match is not None:
            m_type, m_num = parsed_active_match
            await cart_ctrl.state.set_manual_match(
                event_code="Manor",
                match_type=m_type,
                match_number=m_num,
            )

        # Seed OTA pending state on Pit with missing boolean + integer Cart config keys.
        pit_ctrl.status.cart_connected = True
        pit_ctrl.status.cart_url = f"http://127.0.0.1:{cart_port}"
        pit_ctrl.updater.latest = ReleaseMetadata(
            version="9.9.0",
            tag="v9.9.0",
            published_at="2026-04-01T12:00:00Z",
            release_notes="E2E seeded release",
            asset_name="team118-mars-v9.9.0-win64.zip",
            asset_size_mb=42.0,
        )
        pit_ctrl.updater.cart_version = "1.1.0"
        pit_ctrl.updater.cart_install_managed = True
        pit_ctrl.updater.state = "available"
        pit_ctrl.updater.cart_update_state = "available"
        pit_ctrl.updater.cart_config = {
            k: v
            for k, v in cart_cfg.to_public_dict().items()
            if k not in ("auto_pull_non_fms_logs", "media_recency_minutes")
        }
        pit_ctrl.updater._sync_live_status_fields()

        # Seed 110 matches in Cart Archive.
        for idx in range(1, 111):
            _seed_wpilog_bundle(
                cart_ctrl.store,
                template_bytes=template_bytes,
                template_sha=template_sha,
                event_code="Manor",
                season_year=2026,
                match_type="Q",
                match_number=idx,
                display_name=f"Q{idx}",
                captured_at=base_ts + timedelta(minutes=idx * 6),
            )

        # Seed 2 _UNSORTED bundles on Cart (supports recovery + 2-step delete cancel/confirm).
        for idx in (1, 2):
            _seed_wpilog_bundle(
                cart_ctrl.store,
                template_bytes=template_bytes,
                template_sha=template_sha,
                event_code="_UNSORTED",
                season_year=2026,
                match_type=None,
                match_number=None,
                display_name=f"UNSORTED_CART_0{idx}",
                event_dir="_UNSORTED",
                match_dir=f"RUN_CART_0{idx}",
                captured_at=base_ts + timedelta(minutes=idx),
                bundle_kind="unsorted",
                drive_approval="local_only",
            )

        # Seed 2 distinct staged runs in canonical _STAGING/INBOX for StagedTriageModal E2E.
        staging_dir, _ = cart_ctrl.state.ensure_staging_bundle()
        for run_idx, (match_num, offset_min) in enumerate(((40, 0), (42, 12)), start=1):
            rel = f"robot/FRC_20260401_Manor_Q{match_num}_r{run_idx}.wpilog"
            dest = staging_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(template_bytes)
            ts = base_ts + timedelta(hours=4, minutes=offset_min)
            cart_ctrl.store.record_file(
                staging_dir,
                BundleFileEntry(
                    relative_path=rel,
                    category="robot_log",
                    original_filename=f"FRC_20260401_Manor_Q{match_num}.wpilog",
                    size_bytes=len(template_bytes),
                    sha256=template_sha,
                    source_device="roborio",
                    captured_at=ts,
                    ingested_at=ts,
                    fms_match_label=f"Q{match_num}",
                    fms_event_code="Manor",
                    wpilog_was_enabled=True,
                    wpilog_enabled_seconds=135.0,
                    wpilog_had_auto=True,
                    wpilog_had_teleop=True,
                ),
                reset_downstream_sync=False,
            )

        debrief_cart_cfg = CartConfig(
            data_dir=str(tmp_root / "debrief_cart_data"),
            http_host="127.0.0.1",
            http_port=debrief_cart_port,
            default_event_code="Manor",
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
            ffmpeg_enabled=False,
            limelights=[],
        )
        debrief_cart_ctrl = CartHubController(debrief_cart_cfg)
        await debrief_cart_ctrl.initialize()
        await debrief_cart_ctrl.state.set_active_event("Manor", source="pit")

        debrief_cfg = DebriefConfig(
            archive_root=str(tmp_root / "debrief_archive"),
            data_dir=str(tmp_root / "debrief_data"),
            cart_url=f"http://127.0.0.1:{debrief_cart_port}",
            player_host="127.0.0.1",
            player_port=debrief_port,
            player_dist_dir=str(REPO_ROOT / "debrief-agent" / "player" / "dist"),
            auto_open_on_disconnect=False,
            auto_configure_usb_nic=False,
        )
        debrief_ctrl = DebriefAgentController(debrief_cfg)
        debrief_ctrl.sync_engine.cart_active_event = "2026_Manor"

        webm_bytes = build_synthetic_webm(duration_s=60.0)
        webm_sha = hashlib.sha256(webm_bytes).hexdigest()
        dummy_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        dummy_mp4_sha = hashlib.sha256(dummy_mp4).hexdigest()
        dummy_avi = b"RIFF\x10\x00\x00\x00AVI LIST"
        dummy_avi_sha = hashlib.sha256(dummy_avi).hexdigest()

        q42_media = [
            ("video/field_Q42.webm", "field_video", "field_camera", webm_bytes, webm_sha),
            ("limelight/intake/clip_intake.webm", "limelight_video", "limelight-intake", webm_bytes, webm_sha),
            ("limelight/shooter/clip_shooter.mp4", "limelight_video", "limelight-shooter", dummy_mp4, dummy_mp4_sha),
            ("limelight/shooter/clip_shooter.avi", "limelight_video", "limelight-shooter", dummy_avi, dummy_avi_sha),
            ("video/other/pit_cam.webm", "other", "overhead_cam", webm_bytes, webm_sha),
        ]
        e5_media = [
            ("video/field_E5.webm", "field_video", "field_camera", webm_bytes, webm_sha),
        ]
        txhou_q1_media = [
            ("video/field_Q1.webm", "field_video", "field_camera", webm_bytes, webm_sha),
        ]
        q43_media = [
            ("video/field_Q43.webm", "field_video", "field_camera", webm_bytes, webm_sha),
        ]
        test_run_media = [
            ("video/field_test.webm", "field_video", "field_camera", webm_bytes, webm_sha),
        ]

        # Seed Debrief local archive: active event 2026_Manor (Q42 older, E5 newer) + past event 2026_TXHOU (Q1).
        _seed_debrief_bundle(
            debrief_ctrl.store,
            bundle_id="2026_Manor_Q42",
            event_code="Manor",
            season_year=2026,
            match_type="Q",
            match_number=42,
            display_name="Q42",
            captured_at=base_ts + timedelta(minutes=10),
            media_files=q42_media,
            wpilog_bytes=template_bytes,
            wpilog_sha=template_sha,
        )
        _seed_debrief_bundle(
            debrief_ctrl.store,
            bundle_id="2026_Manor_E5",
            event_code="Manor",
            season_year=2026,
            match_type="E",
            match_number=5,
            display_name="E5",
            captured_at=base_ts + timedelta(minutes=20),
            media_files=e5_media,
            wpilog_bytes=template_bytes,
            wpilog_sha=template_sha,
        )
        _seed_debrief_bundle(
            debrief_ctrl.store,
            bundle_id="2026_TXHOU_Q1",
            event_code="TXHOU",
            season_year=2026,
            match_type="Q",
            match_number=1,
            display_name="Q1",
            captured_at=base_ts - timedelta(days=7),
            media_files=txhou_q1_media,
            wpilog_bytes=template_bytes,
            wpilog_sha=template_sha,
        )

        # Seed isolated Cart Hub for Debrief sync test: synced Q42+E5, unsynced Q43, and excluded Test_*.
        _seed_debrief_bundle(
            debrief_cart_ctrl.store,
            bundle_id="2026_Manor_Q42",
            event_code="Manor",
            season_year=2026,
            match_type="Q",
            match_number=42,
            display_name="Q42",
            captured_at=base_ts + timedelta(minutes=10),
            media_files=q42_media,
            wpilog_bytes=template_bytes,
            wpilog_sha=template_sha,
        )
        _seed_debrief_bundle(
            debrief_cart_ctrl.store,
            bundle_id="2026_Manor_E5",
            event_code="Manor",
            season_year=2026,
            match_type="E",
            match_number=5,
            display_name="E5",
            captured_at=base_ts + timedelta(minutes=20),
            media_files=e5_media,
            wpilog_bytes=template_bytes,
            wpilog_sha=template_sha,
        )
        _seed_debrief_bundle(
            debrief_cart_ctrl.store,
            bundle_id="2026_Manor_Q43",
            event_code="Manor",
            season_year=2026,
            match_type="Q",
            match_number=43,
            display_name="Q43",
            captured_at=base_ts + timedelta(minutes=30),
            media_files=q43_media,
            wpilog_bytes=template_bytes,
            wpilog_sha=template_sha,
        )
        _seed_debrief_bundle(
            debrief_cart_ctrl.store,
            bundle_id="2026_Manor_Test_20260401_143000",
            event_code="Manor",
            season_year=2026,
            match_type=None,
            match_number=None,
            display_name="Test 04-01 14:30",
            event_dir="2026_Manor",
            match_dir="Test_20260401_143000",
            captured_at=base_ts + timedelta(minutes=35),
            media_files=test_run_media,
            wpilog_bytes=template_bytes,
            wpilog_sha=template_sha,
            bundle_kind="test",
            drive_approval="local_only",
        )

        pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        debrief_cart_app = create_cart_app(
            debrief_cart_cfg, start_workers=False, controller=debrief_cart_ctrl
        )
        debrief_app = create_debrief_app(
            debrief_cfg, start_workers=False, controller=debrief_ctrl
        )

        pit_srv = uvicorn.Server(
            uvicorn.Config(pit_app, host="127.0.0.1", port=pit_port, log_level="warning")
        )
        cart_srv = uvicorn.Server(
            uvicorn.Config(cart_app, host="127.0.0.1", port=cart_port, log_level="warning")
        )
        debrief_cart_srv = uvicorn.Server(
            uvicorn.Config(debrief_cart_app, host="127.0.0.1", port=debrief_cart_port, log_level="warning")
        )
        debrief_srv = uvicorn.Server(
            uvicorn.Config(debrief_app, host="127.0.0.1", port=debrief_port, log_level="warning")
        )
        # Disable uvicorn's per-server signal hijacking so one handler cleanly stops all servers.
        pit_srv.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
        cart_srv.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
        debrief_cart_srv.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
        debrief_srv.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]

        def _request_shutdown() -> None:
            pit_srv.should_exit = True
            cart_srv.should_exit = True
            debrief_cart_srv.should_exit = True
            debrief_srv.should_exit = True

        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                loop.add_signal_handler(sig, _request_shutdown)
                installed_loop_signals.append(sig)
            except NotImplementedError:
                signal.signal(
                    sig,
                    lambda _signum, _frame: loop.call_soon_threadsafe(_request_shutdown),
                )

        pit_task = asyncio.create_task(pit_srv.serve())
        cart_task = asyncio.create_task(cart_srv.serve())
        debrief_cart_task = asyncio.create_task(debrief_cart_srv.serve())
        debrief_task = asyncio.create_task(debrief_srv.serve())

        while not (
            pit_srv.started
            and cart_srv.started
            and debrief_cart_srv.started
            and debrief_srv.started
        ):
            if (
                pit_task.done()
                or cart_task.done()
                or debrief_cart_task.done()
                or debrief_task.done()
            ):
                _request_shutdown()
                await asyncio.gather(pit_task, cart_task, debrief_cart_task, debrief_task)
                raise RuntimeError("E2E server exited before becoming ready.")
            await asyncio.sleep(0.05)

        payload = {
            "pitUrl": f"http://127.0.0.1:{pit_port}",
            "cartUrl": f"http://127.0.0.1:{cart_port}",
            "debriefUrl": f"http://127.0.0.1:{debrief_port}",
            "debriefCartUrl": f"http://127.0.0.1:{debrief_cart_port}",
            "dummyAscopePath": str(dummy_ascope),
            "tempDir": str(tmp_root),
        }
        print(f"{E2E_READY_PREFIX}{json.dumps(payload)}", flush=True)

        await asyncio.gather(pit_task, cart_task, debrief_cart_task, debrief_task)
    finally:
        for sig in installed_loop_signals:
            with contextlib.suppress(Exception):
                loop.remove_signal_handler(sig)
        if debrief_ctrl is not None:
            with contextlib.suppress(Exception):
                debrief_ctrl.close_sse_subscribers()
        if debrief_cart_ctrl is not None:
            with contextlib.suppress(Exception):
                await debrief_cart_ctrl.ledger.close()
        if pit_ctrl is not None:
            with contextlib.suppress(Exception):
                await pit_ctrl.ledger.close()
        if cart_ctrl is not None:
            with contextlib.suppress(Exception):
                await cart_ctrl.ledger.close()
        shutil.rmtree(tmp_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    parsed_active_match = _validate_active_match(args.active_match)
    _check_frontend_builds()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main(parsed_active_match))


if __name__ == "__main__":
    main()
