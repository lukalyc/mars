"""Seed isolated Pit Agent and Cart Hub instances for Playwright E2E tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import socket
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[2]
for pkg in (
    REPO_ROOT / "shared",
    REPO_ROOT / "pit-agent",
    REPO_ROOT / "cart-hub" / "backend",
):
    if str(pkg) not in sys.path:
        sys.path.insert(0, str(pkg))

import pit_agent.app as pit_app_mod  # noqa: E402
from cart_hub.app import CartHubController  # noqa: E402
from cart_hub.app import create_app as create_cart_app  # noqa: E402
from cart_hub.config import CartConfig  # noqa: E402
from cart_hub.state import STAGING_BUNDLE_ID  # noqa: E402
from frc_match_core.models import BundleFileEntry  # noqa: E402
from frc_match_core.storage import BundleStore  # noqa: E402
from frc_match_core.wpilog_inspector import build_synthetic_wpilog  # noqa: E402
from pit_agent.app import PitAgentController  # noqa: E402
from pit_agent.app import create_app as create_pit_app  # noqa: E402
from pit_agent.config import PitConfig  # noqa: E402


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
    match_dir: str | None = None,
    bundle_id: str | None = None,
    fms_match_label: str | None = None,
) -> None:
    bdir, _ = store.ensure_bundle(
        event_code=event_code,
        season_year=season_year,
        match_type=match_type,
        match_number=match_number,
        display_name=display_name,
        bundle_kind=bundle_kind,  # type: ignore[arg-type]
        match_dir=match_dir,
        bundle_id=bundle_id,
    )
    rel = f"robot/FRC_{display_name}.wpilog"
    dest = bdir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(template_bytes)
    entry = BundleFileEntry(
        relative_path=rel,
        category="robot_log",
        original_filename=f"FRC_{display_name}.wpilog",
        size_bytes=len(template_bytes),
        sha256=template_sha,
        source_device="roborio",
        captured_at=captured_at,
        ingested_at=captured_at,
        fms_match_label=fms_match_label,
        fms_event_code=event_code if fms_match_label else None,
        wpilog_was_enabled=True,
        wpilog_enabled_seconds=135.0,
        wpilog_had_auto=True,
        wpilog_had_teleop=True,
    )
    store.record_file(bdir, entry, reset_downstream_sync=False)


async def _main() -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="mars_e2e_"))
    pit_port = _free_port()
    cart_port = _free_port()

    dummy_ascope = tmp_root / "AdvantageScope.exe"
    dummy_ascope.write_bytes(b"MZ_E2E_DUMMY")

    template_wpilog = tmp_root / "template.wpilog"
    build_synthetic_wpilog(
        template_wpilog,
        enabled_segments=[(1.0, 16.0, True), (19.0, 139.0, False)],
        total_duration_s=145.0,
        fms_attached=True,
    )
    template_bytes = template_wpilog.read_bytes()
    template_sha = hashlib.sha256(template_bytes).hexdigest()

    # Disable host auto-detection of AdvantageScope unless explicitly configured in Pit Settings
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

    pit_cfg = PitConfig(
        archive_root=str(tmp_root / "pit_archive"),
        data_dir=str(tmp_root / "pit_data"),
        dashboard_port=pit_port,
        cart_hub_url=f"http://127.0.0.1:{cart_port}",
        rclone_enabled=False,
        enable_mdns=False,
        scan_system_drives=False,
        update_check_enabled=False,
        advantagescope_exe=None,
        active_event_code="Manor",
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    base_ts = datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc)
    # Seed 135 matches across 2 events (70 Manor + 65 TXCLE)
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

    # Seed 1 _UNSORTED bundle on Pit
    _seed_wpilog_bundle(
        pit_ctrl.store,
        template_bytes=template_bytes,
        template_sha=template_sha,
        event_code="_UNSORTED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="UNSORTED_PIT_01",
        captured_at=base_ts,
        bundle_kind="unsorted",
        match_dir="RUN_PIT_01",
    )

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

    # Seed 110 matches in Cart Archive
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

    # Seed 1 _UNSORTED bundle on Cart
    _seed_wpilog_bundle(
        cart_ctrl.store,
        template_bytes=template_bytes,
        template_sha=template_sha,
        event_code="_UNSORTED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="UNSORTED_CART_01",
        captured_at=base_ts,
        bundle_kind="unsorted",
        match_dir="RUN_CART_01",
    )

    # Seed 2 distinct staged runs in _STAGING_INBOX for StagedTriageModal E2E
    staging_dir, _ = cart_ctrl.store.ensure_bundle(
        event_code="_STAGING",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="STAGING_INBOX",
        bundle_kind="staged",
        match_dir="_STAGING_INBOX",
        bundle_id=STAGING_BUNDLE_ID,
    )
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

    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)

    pit_srv = uvicorn.Server(
        uvicorn.Config(pit_app, host="127.0.0.1", port=pit_port, log_level="warning")
    )
    cart_srv = uvicorn.Server(
        uvicorn.Config(cart_app, host="127.0.0.1", port=cart_port, log_level="warning")
    )

    pit_task = asyncio.create_task(pit_srv.serve())
    cart_task = asyncio.create_task(cart_srv.serve())

    while not (pit_srv.started and cart_srv.started):
        await asyncio.sleep(0.05)

    print(
        json.dumps(
            {
                "pitUrl": f"http://127.0.0.1:{pit_port}",
                "cartUrl": f"http://127.0.0.1:{cart_port}",
                "dummyAscopePath": str(dummy_ascope),
                "tempDir": str(tmp_root),
            }
        ),
        flush=True,
    )

    try:
        await asyncio.gather(pit_task, cart_task)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
