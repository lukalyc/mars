"""Requirement-driven, strictly opaque-box 4-Tier Acceptance Test Suite (Items 1-20).

Methodology & Tier Mapping
--------------------------
- **Tier 1 — Feature Coverage (`TestTier1FeatureCoverage`)**:
  Isolated happy-path acceptance verification of user-facing contracts spanning
  all 20 items in ``ORIGINAL_REQUEST.md``.
- **Tier 2 — Boundary & Corner Cases (`TestTier2BoundaryAndCornerCases`)**:
  Overflow, truncation, injection, malformed input, path/auth bypass, and
  cross-platform hardware/script corner cases.
- **Tier 3 — Cross-Feature Combinations (`TestTier3CrossFeatureCombinations`)**:
  End-to-end pairwise and multi-subsystem workflows across Cart Hub, Pit Agent,
  Shuttle SSD, Google Drive (`rclone` local remote), OTA updates, companion tools,
  and CI/Release/Platform/Docs contracts.
- **Tier 4 — Real-World Application Scenarios**:
  Implemented in Playwright headless Chromium against real Cart Hub + Pit Agent
  FastAPI servers and built React UIs in:
    - ``e2e/tests/cart-kiosk.spec.ts``
    - ``e2e/tests/pit-dashboard.spec.ts``

Collection & CI Safety Notes
----------------------------
- All tests for post-``60333ee`` security/API symbols import those symbols lazily
  inside test bodies (or assert raw HTTP header/route contracts) so
  ``pytest --collect-only`` succeeds cleanly before and after M1-M6 merge.
- Authorized Pit HTTP calls always bind ``client=("127.0.0.1", 50000)`` so tests
  remain compatible with Pit ``require_local_pit``.
- Zero dependency on ``web-portal/node_modules``; POSIX-only shell syntax checks
  (``bash -n``) are guarded on non-Windows platforms.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import concurrent.futures
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import inspect
import io
import json
import os
import platform
import re
import shutil
import subprocess
import time
import tokenize
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from cart_hub.state import STAGING_BUNDLE_ID
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from frc_match_core import (
    BundleEditOp,
    BundleFileEntry,
    BundleStore,
    LimelightConfig,
    MatchManifest,
    ShuttleMarker,
    StagedFileItem,
    Team118Defaults,
    TransferLedger,
    build_synthetic_wpilog,
    compute_file_sha256,
    eject_volume,
    extract_capture_timestamp,
    group_staged_runs,
    inspect_wpilog,
    parse_video_match_label,
    parse_wpilog_filename,
    sign_release_digest,
    validate_cart_config_overrides,
)
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.cloud_uploader import CloudUploadWorker, _QueuedUpload
from pit_agent.config import PitConfig, load_pit_config
from pit_agent.updater import ReleaseMetadata
from starlette.testclient import TestClient

from tools.debrief_sync_client import DebriefSyncClient
from tools.ds_log_pusher import DsLogPusher
from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_roborio_sftp import MockRoboRioServer

REPO_ROOT = Path(__file__).resolve().parents[1]
LOOPBACK_CLIENT = ("127.0.0.1", 50000)
REMOTE_CLIENT = ("10.1.18.50", 50000)
_SKIP_PS_DIRS = {
    ".git",
    ".venv",
    "venv",
    ".build-cache",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
}


def _strip_python_comments(src: str) -> str:
    """Return Python source with COMMENT tokens blanked out (preserving line layout)."""
    out = [list(line) for line in src.splitlines(keepends=True)]
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            row, col = tok.start
            _, end_col = tok.end
            for i in range(col, min(end_col, len(out[row - 1]))):
                out[row - 1][i] = " "
    return "".join("".join(chars) for chars in out)


# ---------------------------------------------------------------------------
# Shared test builders (pure data / fixture helpers; never mock behavior away)
# ---------------------------------------------------------------------------


def _make_ed25519_keypair() -> tuple[str, str]:
    priv = Ed25519PrivateKey.generate()
    priv_b64 = base64.b64encode(
        priv.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    ).decode("ascii")
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
    ).decode("ascii")
    return priv_b64, pub_b64


def _make_release_zip(dest: Path, version: str) -> tuple[Path, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("deploy/deploy.ps1", "Write-Host 'stub deploy'\n")
        zf.writestr(
            "deploy/cart-config-migrations.json",
            (REPO_ROOT / "deploy" / "cart-config-migrations.json").read_text(encoding="utf-8-sig"),
        )
        zf.writestr(
            "release-manifest.json",
            json.dumps({"version": version, "git_commit": "e2etest"}),
        )
    return dest, compute_file_sha256(dest).lower()


def _seed_managed_install(install_root: Path, version: str) -> None:
    cur = install_root / "current"
    (cur / "deploy").mkdir(parents=True, exist_ok=True)
    (cur / "deploy" / "deploy.ps1").write_text("# stub\n", encoding="utf-8")
    (cur / "release-manifest.json").write_text(
        json.dumps({"version": version, "git_commit": "e2ebase"}),
        encoding="utf-8",
    )


def _offline_cart_config(
    tmp_path: Path,
    *,
    subdir: str = "cart_data",
    **overrides: Any,
) -> CartConfig:
    defaults: dict[str, Any] = {
        "data_dir": str(tmp_path / subdir / "cart_hub"),
        "default_event_code": "Manor",
        "limelights": [],
        "scan_system_drives": False,
        "enable_mdns": False,
        "enable_adb_adapter": False,
        "enable_ifuse_adapter": False,
        "enable_mass_storage_adapter": False,
        "ffmpeg_enabled": False,
    }
    defaults.update(overrides)
    return CartConfig(**defaults)


def _offline_pit_config(
    tmp_path: Path,
    *,
    archive_subdir: str = "pit_archive",
    data_subdir: str = "pit_data",
    **overrides: Any,
) -> PitConfig:
    defaults: dict[str, Any] = {
        "archive_root": str(tmp_path / archive_subdir),
        "data_dir": str(tmp_path / data_subdir / "pit_agent"),
        "enable_mdns": False,
        "ffmpeg_enabled": False,
        "rclone_enabled": False,
        "scan_system_drives": False,
        "update_check_enabled": False,
        "active_event_code": "Manor",
    }
    defaults.update(overrides)
    return PitConfig(**defaults)


def _seed_bundle_with_wpilog(
    store: BundleStore,
    *,
    event_code: str = "Manor",
    season_year: int = 2026,
    match_type: str | None = "Q",
    match_number: int | None = 1,
    display_name: str = "Q1",
    event_dir: str | None = None,
    match_dir: str | None = None,
    bundle_id: str | None = None,
    bundle_kind: str | None = None,
    drive_approval: str | None = None,
    filename: str | None = None,
    content: bytes | None = None,
    captured_at: datetime | None = None,
) -> tuple[Path, MatchManifest, BundleFileEntry]:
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
    fname = filename or f"FRC_{match_dir or display_name}.wpilog"
    rel = f"robot/{fname}"
    dest = bdir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = content if content is not None else (b"WPILOG\x00\x01\x00\x00\x00\x00" + b"X" * 2048)
    dest.write_bytes(raw)
    ts = captured_at or datetime.now(timezone.utc)
    entry = BundleFileEntry(
        relative_path=rel,
        category="robot_log",
        source_device="roborio",
        original_filename=fname,
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        captured_at=ts,
        ingested_at=ts,
        wpilog_was_enabled=True,
        wpilog_enabled_seconds=135.0,
    )
    manifest = store.record_file(bdir, entry, reset_downstream_sync=False)
    return bdir, manifest, entry


def _init_shuttle_dir(shuttle_dir: Path, *, with_bom: bool = False) -> Path:
    shuttle_dir.mkdir(parents=True, exist_ok=True)
    marker_json = ShuttleMarker(team_number=118, shuttle_id="e2e-shuttle").model_dump_json()
    marker_path = shuttle_dir / ".frc-shuttle.json"
    if with_bom:
        marker_path.write_bytes(b"\xef\xbb\xbf" + marker_json.encode("utf-8"))
    else:
        marker_path.write_text(marker_json, encoding="utf-8")
    return marker_path


# ===========================================================================
# TIER 1 — FEATURE COVERAGE (Isolated Happy-Path Acceptance, Items 1-20)
# ===========================================================================


class TestTier1FeatureCoverage:
    """Isolated opaque-box happy-path acceptance tests covering Items 1-20."""

    def test_item01_pit_config_and_event_persist_via_create_app(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "pit-config.yaml"
        cfg = _offline_pit_config(tmp_path, rclone_root_folder="FRC_Initial")

        sig = inspect.signature(create_pit_app)
        assert "config_path" in sig.parameters, "create_app must accept config_path (Item 1)"

        app = create_pit_app(cfg, config_path=cfg_path, start_workers=False)
        with TestClient(app, client=LOOPBACK_CLIENT) as client:
            put_res = client.put(
                "/api/config",
                json={"rclone_root_folder": "FRC_Persisted_2026", "active_event_code": "Manor"},
            )
            assert put_res.status_code == 200
            ev_res = client.post("/api/event", json={"event_code": "Manor", "season_year": 2026})
            assert ev_res.status_code == 200

        assert cfg_path.is_file(), "PUT /api/config must write pit-config.yaml to disk"
        reloaded = load_pit_config(cfg_path)
        assert reloaded.rclone_root_folder == "FRC_Persisted_2026"
        assert reloaded.active_event_code == "Manor"

    def test_item02_cart_and_pit_reassign_and_move_to_test_run_and_unsorted(
        self, tmp_path: Path
    ) -> None:
        # Verify BundleEditOp exposes optional target_event_dir & target_match_dir
        op = BundleEditOp(
            op_id="op-item02-test",
            origin="cart",
            op_type="reassign_bundle",
            src_bundle_id="2026_Manor_Q5",
            target_event_dir="2026_Manor",
            target_match_dir="Test_20260401_143000",
            target_display_name="Test 04-01 14:30",
            target_bundle_kind="test",
        )
        assert op.target_event_dir == "2026_Manor"
        assert op.target_match_dir == "Test_20260401_143000"

        # Cart Hub: reassign Q5 -> Test Run, then move a file from Q6 into that Test Run & _UNSORTED
        cart_cfg = _offline_cart_config(tmp_path)
        cart_app = create_cart_app(cart_cfg, start_workers=False)
        with TestClient(cart_app, client=LOOPBACK_CLIENT) as cart_client:
            cart_ctrl: CartHubController = cart_app.state.controller
            _seed_bundle_with_wpilog(cart_ctrl.store, match_number=5, display_name="Q5")
            _seed_bundle_with_wpilog(cart_ctrl.store, match_number=6, display_name="Q6")

            r_test = cart_client.post(
                "/api/bundles/2026_Manor_Q5/reassign",
                json={"bundle_kind": "test"},
            )
            assert r_test.status_code == 200, r_test.text
            test_manifest = r_test.json()
            assert test_manifest["bundle_kind"] == "test"
            assert test_manifest["drive_approval"] == "local_only"
            assert test_manifest["event_dir"] == "2026_Manor"
            assert test_manifest["match_dir"].startswith("Test_")
            assert ":" not in test_manifest["match_dir"]

            r_move_test = cart_client.post(
                "/api/bundles/2026_Manor_Q6/move-file",
                json={
                    "relative_path": "robot/FRC_Q6.wpilog",
                    "target_bundle_id": test_manifest["bundle_id"],
                },
            )
            assert r_move_test.status_code == 200, r_move_test.text

            _seed_bundle_with_wpilog(cart_ctrl.store, match_number=8, display_name="Q8")
            _, cart_unsorted, _ = _seed_bundle_with_wpilog(
                cart_ctrl.store,
                event_code="_UNSORTED",
                match_type=None,
                match_number=None,
                display_name="Unsorted 04-01 14:35",
                event_dir="_UNSORTED",
                match_dir="RUN_01",
                bundle_kind="unsorted",
                drive_approval="local_only",
                filename="existing_cart_unsorted.wpilog",
            )
            r_move_unsorted = cart_client.post(
                "/api/bundles/2026_Manor_Q8/move-file",
                json={
                    "relative_path": "robot/FRC_Q8.wpilog",
                    "target_bundle_id": cart_unsorted.bundle_id,
                },
            )
            assert r_move_unsorted.status_code == 200, r_move_unsorted.text
            assert r_move_unsorted.json()["event_dir"] == "_UNSORTED"
            assert not (cart_ctrl.store.root / "2026__UNSORTED").exists()

        # Pit Agent: reassign Q7 -> Test Run
        pit_cfg = _offline_pit_config(tmp_path)
        pit_app = create_pit_app(pit_cfg, start_workers=False)
        with TestClient(pit_app, client=LOOPBACK_CLIENT) as pit_client:
            pit_ctrl: PitAgentController = pit_app.state.controller
            _seed_bundle_with_wpilog(pit_ctrl.store, match_number=7, display_name="Q7")

            p_test = pit_client.post(
                "/api/matches/2026_Manor_Q7/reassign",
                json={"bundle_kind": "test"},
            )
            assert p_test.status_code == 200, p_test.text
            pit_test_manifest = p_test.json()
            assert pit_test_manifest["bundle_kind"] == "test"
            assert pit_test_manifest["drive_approval"] == "local_only"
            assert pit_test_manifest["event_dir"] == "2026_Manor"
            assert pit_test_manifest["match_dir"].startswith("Test_")
            assert ":" not in pit_test_manifest["match_dir"]

    def test_item03_ota_install_update_only_rollback_and_provisioners_contract(self) -> None:
        install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
        update_ps1 = (REPO_ROOT / "deploy" / "update.ps1").read_text(encoding="utf-8")
        uninstall_ps1 = (REPO_ROOT / "deploy" / "uninstall.ps1").read_text(encoding="utf-8")
        kiosk_ps1 = (REPO_ROOT / "deploy" / "enable-cart-kiosk.ps1").read_text(encoding="utf-8")
        prov_cart = (REPO_ROOT / "deploy" / "provision-cart-win11.ps1").read_text(encoding="utf-8")
        prov_pit = (REPO_ROOT / "deploy" / "provision-pit-win11.ps1").read_text(encoding="utf-8")
        deploy_ps1 = (REPO_ROOT / "deploy" / "deploy.ps1").read_text(encoding="utf-8")

        # UAC elevation forwards custom parameters (including -Repo, -DataRoot, -ConfigOverridesJson, etc.)
        uac_block = install_ps1.split("Re-launch", 1)[1].split("Start-Process", 1)[0]
        for flag in (
            "-Repo",
            "-InstallRoot",
            "-DataRoot",
            "-ArchiveRoot",
            "-GitHubToken",
            "-NonInteractive",
            "-ForceConfig",
            "-SkipShortcuts",
            "-ProgressFile",
            "-ConfigOverridesJson",
            "-ReplaceAddress",
        ):
            assert flag in uac_block, f"UAC relaunch missing forwarded param {flag}"

        assert re.search(r"\$ExistingMeta\s*\.\s*repo\b", install_ps1, re.IGNORECASE)

        # Local -Package resolves version from release-manifest.json
        pkg_ver_block = install_ps1.split("$BootstrapDir = Join-Path", 1)[1].split(
            'if ($Mode -eq "Update"', 1
        )[0]
        assert "release-manifest.json" in pkg_ver_block and "ResolvedVersion" in pkg_ver_block

        # -UpdateOnly block: leave service alive until swap, refresh WinSW, capture Start-And-WaitService,
        # check verify-node.ps1 $LASTEXITCODE, and auto-rollback on failure.
        upd_block = install_ps1.split('if ($Mode -eq "Update"', 1)[1].split(
            "# Step 3: Stage release", 1
        )[0]
        assert "Stop-Service" not in upd_block and "Stop-ScheduledTask" not in upd_block
        assert re.search(r"if\s*\(\s*\$OldTarget\s*-or\s*-not\s*\$NoStart\s*\)", deploy_ps1)
        assert "SkipServiceRegistration = $true" not in upd_block
        assert "try" in upd_block and "catch" in upd_block and "-Rollback" in upd_block
        assert "Start-And-WaitService" in upd_block
        start_wait_line = upd_block.split("Start-And-WaitService", 1)[1].splitlines()[0]
        assert "| Out-Null" not in start_wait_line
        assert "verify-node.ps1" in upd_block
        assert "$LASTEXITCODE" in upd_block.split("verify-node.ps1", 1)[1]

        # deploy/update.ps1 wraps install.ps1 invocation in try/catch
        assert re.search(
            r"try\s*\{.*(?:\$InstallScript|install\.ps1).*\}\s*catch",
            update_ps1,
            re.DOTALL | re.IGNORECASE,
        )

        # deploy/uninstall.ps1 & enable-cart-kiosk.ps1 enforce Administrator elevation / UAC
        assert "WindowsBuiltInRole]::Administrator" in uninstall_ps1 and "-Verb RunAs" in uninstall_ps1
        assert re.search(r"Start-Process[^\r\n]*-Verb\s+RunAs", kiosk_ps1, re.IGNORECASE)

        # Provisioners auto-resolve ffmpeg.exe / adb.exe, use MatchEvaluator on ffmpeg_executable,
        # anchor YAML override regexes to column 0 (no \s*), and apply overrides at top level.
        assert r"current\bin\ffmpeg.exe" in prov_cart and r"platform-tools" in prov_cart
        assert re.search(
            r"\[regex\]::Replace\([^\r\n]*ffmpeg_executable[^\r\n]*\{\s*param\(",
            prov_cart,
            re.IGNORECASE,
        )
        for prov_name, prov_src in (
            ("provision-cart-win11.ps1", prov_cart),
            ("provision-pit-win11.ps1", prov_pit),
        ):
            assert not re.search(r"\(\?m[i]*\)\^\\s\*", prov_src), (
                f"Unanchored ^\\s* regex remains in {prov_name}"
            )
            assert re.search(r"\(\?m[i]*\)\^(?!\\s)", prov_src), (
                f"Expected column-0 (?m)^ regex in {prov_name}"
            )
            assert re.search(r"(?m)^if\s*\(\s*\$ConfigOverridesJson", prov_src), (
                f"ConfigOverridesJson must run outside Keep-existing branch in {prov_name}"
            )

    @pytest.mark.asyncio
    async def test_item04_cloud_upload_worker_happy_path_and_queue_hygiene(
        self, tmp_path: Path
    ) -> None:
        cfg = _offline_pit_config(tmp_path, rclone_enabled=True, rclone_remote="team118-gdrive:")
        store = BundleStore(cfg.archive_path)
        ledger = TransferLedger(cfg.ledger_db_path)
        await ledger.init()
        worker: CloudUploadWorker | None = None
        try:
            from pit_agent.sync_engine import PitLiveStatus

            uploaded: list[tuple[Path, str]] = []

            async def _fake_upload(local_path: Path, remote_dest: str) -> None:
                uploaded.append((local_path, remote_dest))

            status = PitLiveStatus()
            worker = CloudUploadWorker(cfg, store, ledger, status, upload_executor=_fake_upload)
            bdir, manifest, entry = _seed_bundle_with_wpilog(store, match_number=1, display_name="Q1")

            queued = await worker.enqueue_bundle(bdir, manifest)
            assert queued >= 1
            processed = await worker.drain_queue()
            assert processed >= 1
            assert any(p.name == entry.original_filename for p, _ in uploaded)
            assert await ledger.is_synced(
                manifest.bundle_id, entry.relative_path, "google_drive", entry.sha256
            )

            # Behavioral queue hygiene check (opaque-box): after clearing ledger sync state
            # (e.g. delete & recreate of identical file), worker must re-enqueue and re-upload it.
            uploaded.clear()
            await ledger.delete_bundle_records(manifest.bundle_id)
            requeued = await worker.enqueue_bundle(bdir, manifest)
            assert requeued >= 1
            await worker.drain_queue()
            assert any(p.name == entry.original_filename for p, _ in uploaded), (
                "Completed upload key must be discarded so identical files can be re-uploaded after delete/recreate"
            )
        finally:
            if worker is not None:
                worker.stop()
            await ledger.close()

    @pytest.mark.asyncio
    async def test_item05_fms_zero_second_enabled_not_buried_in_unsorted(
        self, tmp_path: Path
    ) -> None:
        rio_logs = tmp_path / "rio_logs"
        rio_logs.mkdir()
        log_path = build_synthetic_wpilog(
            rio_logs / "FRC_20260401_140000_TXMAN_Q12.wpilog",
            enabled_segments=[],
            total_duration_s=30.0,
            fms_attached=True,
        )
        assert inspect_wpilog(log_path).was_enabled is False

        async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
            cart_cfg = _offline_cart_config(
                tmp_path,
                roborio_host=rio_srv.host,
                roborio_port=rio_srv.port,
                min_log_size_bytes=0,
            )
            cart_ctrl = CartHubController(cart_cfg)
            await cart_ctrl.initialize()
            try:
                await cart_ctrl.state.set_active_event("Manor", source="pit")
                await cart_ctrl.state.set_manual_match(
                    event_code="Manor", match_type="Q", match_number=12
                )
                pulled = await cart_ctrl.robot_worker.sync_once()
                assert pulled == 1

                unsorted = [
                    b for b in cart_ctrl.store.list_bundles() if b.bundle_kind == "unsorted"
                ]
                assert unsorted == [], "Official FMS match log with 0s enabled must NOT be buried in _UNSORTED"

                q12 = cart_ctrl.store.get_bundle("2026_Manor_Q12")
                staged = cart_ctrl.store.get_bundle(STAGING_BUNDLE_ID)
                held = (q12[1].files if q12 else []) + (staged[1].files if staged else [])
                assert len(held) == 1
                assert any(
                    "0s" in (f.sort_reason or "").lower() or "disabled" in (f.sort_reason or "").lower()
                    for f in held
                )
            finally:
                await cart_ctrl.ledger.close()

    @pytest.mark.asyncio
    async def test_item06_limelight_post_connect_probe_and_pit_shuttle_safety(
        self, tmp_path: Path
    ) -> None:
        # 1. Cart Limelight post-connect probe gates robot_safe_to_power_off until probed.
        rio_logs = tmp_path / "rio_empty_logs"
        rio_logs.mkdir()
        ll_dir = tmp_path / "ll_recordings"
        seed_sample_recordings(ll_dir)
        async with (
            MockRoboRioServer(logs_dir=rio_logs) as rio_srv,
            MockLimelightServer(recordings_dir=ll_dir) as ll_srv,
        ):
            cart_cfg = _offline_cart_config(
                tmp_path,
                roborio_host=rio_srv.host,
                roborio_port=rio_srv.port,
                limelights=[LimelightConfig(name="ll-front", host=ll_srv.host, port=ll_srv.port)],
                limelight_flush_poll_interval=0.01,
                limelight_flush_max_wait=0.5,
            )
            cart_ctrl = CartHubController(cart_cfg)
            await cart_ctrl.initialize()
            try:
                # Real roboRIO connect via SFTP before enabled Limelight has completed a post-connect probe.
                await cart_ctrl.robot_worker.sync_once()
                status_before = await cart_ctrl.state.build_live_status()
                assert status_before.robot_safe_to_power_off is False, (
                    "Must NOT declare robot safe to power off before enabled Limelight completes post-connect probe"
                )

                await cart_ctrl.limelight_worker.sync_once()
                status_after = await cart_ctrl.state.build_live_status()
                assert status_after.robot_safe_to_power_off is True
            finally:
                await cart_ctrl.ledger.close()

        # 2. Pit Shuttle sync leaves shuttle_syncing=False and shuttle_safe_to_remove=True
        shuttle_dir = tmp_path / "shuttle"
        _init_shuttle_dir(shuttle_dir)
        shuttle_store = BundleStore(shuttle_dir)
        _seed_bundle_with_wpilog(shuttle_store, match_number=19, display_name="Q19")

        pit_cfg = _offline_pit_config(tmp_path)
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()
        try:
            pulled = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
            assert pulled == 1
            assert pit_ctrl.status.shuttle_syncing is False
            assert pit_ctrl.status.shuttle_safe_to_remove is True
        finally:
            await pit_ctrl.ledger.close()

    @pytest.mark.asyncio
    async def test_item07_deleted_bundle_can_be_recreated_and_resynced(
        self, tmp_path: Path
    ) -> None:
        ledger = TransferLedger(tmp_path / "ledger.db")
        await ledger.init()
        try:
            t_delete = datetime(2026, 4, 1, 14, 0, 0, tzinfo=timezone.utc)
            t_recreate = t_delete + timedelta(minutes=5)
            await ledger.record_edit(
                BundleEditOp(
                    op_id="op-del-q15",
                    origin="cart",
                    op_type="delete_bundle",
                    src_bundle_id="2026_Manor_Q15",
                    created_at=t_delete,
                )
            )
            params = list(inspect.signature(ledger.is_bundle_superseded).parameters.values())
            assert len(params) >= 2, (
                "is_bundle_superseded must accept bundle updated_at timestamp (Item 7)"
            )
            ts_param = params[1]

            async def _check_superseded(bundle_id: str, ts: datetime) -> bool:
                if ts_param.kind is inspect.Parameter.KEYWORD_ONLY:
                    return await ledger.is_bundle_superseded(bundle_id, **{ts_param.name: ts})
                return await ledger.is_bundle_superseded(bundle_id, ts)

            assert (
                await _check_superseded("2026_Manor_Q15", t_delete - timedelta(seconds=10))
                is True
            )
            assert await _check_superseded("2026_Manor_Q15", t_recreate) is False
        finally:
            await ledger.close()

    def test_item08_powershell51_safe_stderr_hive_and_network_scripts(self) -> None:
        lan_ps1 = (REPO_ROOT / "deploy" / "lan-address.ps1").read_text(encoding="utf-8")
        kiosk_ps1 = (REPO_ROOT / "deploy" / "enable-cart-kiosk.ps1").read_text(encoding="utf-8")
        deploy_ps1 = (REPO_ROOT / "deploy" / "deploy.ps1").read_text(encoding="utf-8")
        verify_ps1 = (REPO_ROOT / "deploy" / "verify-node.ps1").read_text(encoding="utf-8")
        diag_ps1 = (REPO_ROOT / "deploy" / "diagnose-link.ps1").read_text(encoding="utf-8")

        # Every 2>&1 in lan-address.ps1 and enable-cart-kiosk.ps1 must run under Continue (12-line window).
        for ps_name, ps_src in (("lan-address.ps1", lan_ps1), ("enable-cart-kiosk.ps1", kiosk_ps1)):
            lines = ps_src.splitlines()
            saw_redirect = False
            for idx, line in enumerate(lines):
                if "2>&1" not in line:
                    continue
                saw_redirect = True
                window = "\n".join(lines[max(0, idx - 12) : idx + 1])
                assert re.search(
                    r"\$ErrorActionPreference\s*=\s*[\"']Continue[\"']",
                    window,
                    re.IGNORECASE,
                ), f"{ps_name}:{idx + 1} uses 2>&1 without ErrorActionPreference = Continue guard"
            assert saw_redirect

        # Registry hive load/unload guarded by try/finally with [GC]::Collect() (supports Invoke-RegHiveCommand).
        assert re.search(
            r"\btry\s*\{.*?(?:reg(?:\.exe)?\s+load|Invoke-RegHiveCommand[^\r\n]*load)"
            r".*?\bfinally\s*\{.*?\[(?:System\.)?GC\]::Collect\(\)"
            r".*?(?:reg(?:\.exe)?\s+unload|Invoke-RegHiveCommand[^\r\n]*unload)",
            kiosk_ps1,
            re.DOTALL | re.IGNORECASE,
        )

        # lan-address.ps1: Step 6 static-IP rollback, multi-DNS loop, and -ReplaceAddress health/Ok.
        step6 = lan_ps1.split("# 6.", 1)[1].split("function Read-TeamLanState", 1)[0]
        assert "$before.Dhcp" in step6 and "Set-AdapterPinnedLan" in step6

        dns_fn = lan_ps1.split("function Test-TeamLanInternet", 1)[1].split("\nfunction ", 1)[0]
        assert "$DnsServers[0]" not in dns_fn and "foreach" in dns_fn.lower()

        replace_block = lan_ps1.split("if ($ReplaceAddress)", 1)[1].split(
            "$before = Get-TeamLanSnapshot", 1
        )[0]
        assert re.search(r"-Ok\s+\$true\b", replace_block)
        assert not re.search(r"\$State\.mode\s*-eq\s*['\"]replaced['\"]", lan_ps1)

        # deploy.ps1 passes -InstallRoot on every verify-node.ps1 invocation and cleans t118_unpack.
        verify_calls = [ln for ln in deploy_ps1.splitlines() if "$verifyScript" in ln and "-File" in ln]
        assert len(verify_calls) >= 2 and all("-InstallRoot" in c for c in verify_calls)
        assert re.search(r"Remove-Item[^\r\n]*t118_unpack", deploy_ps1, re.IGNORECASE)

        # verify-node.ps1 uses $DataRoot for bin/platform-tools and checks Team118-* Public firewall rules.
        assert re.search(r"Join-Path\s+\$DataRoot\s+[\"']bin[\"']", verify_ps1)
        assert re.search(r"Join-Path\s+\$DataRoot\s+[\"']platform-tools[\"']", verify_ps1)
        assert "Team118-" in verify_ps1 and "Get-NetFirewallRule" in verify_ps1

        # diagnose-link.ps1: shared Test-TcpPorts deadline & -Scan prefers $robotPrefix NIC.
        test_tcp_fn = diag_ps1.split("function Test-TcpPorts", 1)[1].split("Write-Section", 1)[0]
        assert re.search(r"AddMilliseconds|Stopwatch", test_tcp_fn)
        scan_block = diag_ps1.split("if ($Scan)", 1)[1]
        assert "$robotPrefix" in scan_block

    def test_item09_web_portal_head_logout_portal_manifest_and_ds_view_contracts(self) -> None:
        logs_fn = (REPO_ROOT / "web-portal" / "functions" / "api" / "logs" / "[[path]].ts").read_text(
            encoding="utf-8"
        )
        media_fn = (REPO_ROOT / "web-portal" / "functions" / "api" / "media" / "[[path]].ts").read_text(
            encoding="utf-8"
        )
        auth_fn = (REPO_ROOT / "web-portal" / "functions" / "api" / "auth.ts").read_text(
            encoding="utf-8"
        )
        build_ascope = (REPO_ROOT / "web-portal" / "scripts" / "build-ascope-lite.mjs").read_text(
            encoding="utf-8"
        )
        portal_app = (REPO_ROOT / "web-portal" / "src" / "App.tsx").read_text(encoding="utf-8")
        portal_css = (REPO_ROOT / "web-portal" / "src" / "index.css").read_text(encoding="utf-8")
        portal_vite = (REPO_ROOT / "web-portal" / "vite.config.ts").read_text(encoding="utf-8")
        ds_view = (
            REPO_ROOT / "cart-hub" / "frontend" / "src" / "components" / "DriverStationView.tsx"
        ).read_text(encoding="utf-8")

        assert "onRequestHead" in logs_fn
        assert "onRequestHead" in media_fn
        assert "onRequestDelete" in auth_fn
        assert "portal-manifest.json" in build_ascope
        assert "portal-manifest.json" in portal_app and "ascope === true" in portal_app
        assert 'method: "HEAD"' not in portal_app
        assert "AbortController" in portal_app
        assert "authChecked" in portal_app
        # Immutable iframe src + ascope-ready postMessage handshake (never ?log= src mutation)
        assert 'src="/ascope/index.html"' in portal_app
        assert "encodeURIComponent(selectedLogPath)" not in portal_app
        assert "ascope-ready" in portal_app
        assert '"DELETE"' in portal_app or "'DELETE'" in portal_app
        assert "key={v.relative_path}" not in portal_app
        video_matches = list(re.finditer(r"<video\b[^>]*>", portal_app, re.DOTALL))
        keyed_video_matches = [m for m in video_matches if re.search(r"\bkey=\{", m.group(0))]
        assert len(keyed_video_matches) >= 4 and len(keyed_video_matches) == len(video_matches), (
            "Every <video> element in web-portal/src/App.tsx must declare an explicit React key"
        )
        for idx, vid_m in enumerate(video_matches, start=1):
            key_m = re.search(r"\bkey=\{((?:[^{}]|\{[^{}]*\})+)\}", vid_m.group(0))
            assert key_m is not None, f"<video> #{idx} missing React key prop"
            key_expr = key_m.group(1).strip() if key_m is not None else ""
            if "bundle_id" in key_expr and "relative_path" in key_expr:
                continue
            defs = (
                list(
                    re.finditer(
                        rf"\b(?:const|let)\s+{re.escape(key_expr)}\s*=([^\n;]+)",
                        portal_app[: vid_m.start()],
                    )
                )
                if key_expr
                else []
            )
            key_rhs = defs[-1].group(1) if defs else ""
            assert "bundle_id" in key_rhs and "relative_path" in key_rhs, (
                f"<video> #{idx} key={{{key_expr}}} must compose bundle_id and relative_path"
            )
        assert 'original_filename.endsWith(".mp4")' not in portal_app
        assert portal_app.count('.toLowerCase().endsWith(".mp4")') >= 2
        assert "h-dvh" in portal_app
        assert "backdrop-blur" not in portal_app
        # will-change: transform was in web-portal/src/index.css, not App.tsx
        assert "will-change" not in portal_css
        # Vite dev middleware parity
        assert "driverstation/" in portal_vite and "isSafePathSegment" in portal_vite
        assert '"HEAD"' in portal_vite
        # "h-screen" is a substring of buggy "min-h-screen" — assert min-h-screen is gone
        assert "min-h-screen" not in ds_view
        assert re.search(r"(?<![a-z-])h-screen\b", ds_view) and "select-text" in ds_view
        assert "/api/status" in ds_view and "_STAGING_INBOX" in ds_view
        assert "files/${f.relative_path}" not in ds_view
        assert re.search(r"""split\(\s*["']/["']\s*\)[\s\S]{0,160}encodeURIComponent""", ds_view)
        assert "catch" in ds_view.split("const load", 1)[1].split("useEffect", 1)[0]
        assert "127.0.0.1" in ds_view and ("searchQuery" in ds_view or 'type="search"' in ds_view)

    @pytest.mark.asyncio
    async def test_item10_challenge_response_pairing_health_and_nonce_endpoints(
        self, tmp_path: Path
    ) -> None:
        token = "mars-pairing-secret-118"
        cart_cfg = _offline_cart_config(tmp_path, pairing_token=token)
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        try:
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            transport = httpx.ASGITransport(app=cart_app, client=REMOTE_CLIENT)
            async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
                # 1. Health without challenge MUST NOT leak static pairing_proof.
                h_plain = await api.get("/api/health")
                assert h_plain.status_code == 200
                plain_body = h_plain.json()
                assert plain_body["pairing_required"] is True
                assert not plain_body.get("pairing_proof")

                # 2. Health with valid 32-hex challenge returns HMAC challenge proof.
                from frc_match_core.http_security import (
                    compute_cart_challenge_proof,
                    compute_pit_request_signature,
                )

                challenge = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
                h_chal = await api.get("/api/health", params={"challenge": challenge})
                assert h_chal.status_code == 200
                assert h_chal.json()["pairing_proof"] == compute_cart_challenge_proof(token, challenge)

                # 3. Nonce endpoint issues single-use nonce; unsigned ?role=pit is rejected (403).
                unsigned = await api.get("/api/bundles", params={"role": "pit"})
                assert unsigned.status_code == 403

                nonce_res = await api.get("/api/pairing/nonce")
                assert nonce_res.status_code == 200
                nonce = nonce_res.json()["nonce"]
                assert len(nonce) >= 32

                sig = compute_pit_request_signature(
                    token,
                    nonce,
                    "GET",
                    "/api/bundles",
                    query="role=pit",
                    challenge=challenge,
                )
                signed = await api.get(
                    "/api/bundles",
                    params={"role": "pit"},
                    headers={
                        "X-Team118-Pair-Nonce": nonce,
                        "X-Team118-Pair-Challenge": challenge,
                        "X-Team118-Pair-Signature": sig,
                    },
                )
                assert signed.status_code == 200
                assert signed.headers.get("X-Team118-Pair-Response")
        finally:
            await cart_ctrl.ledger.close()

    def test_item11_strict_ota_config_overrides_and_disk_persistence(
        self, tmp_path: Path
    ) -> None:
        cleaned = validate_cart_config_overrides(
            {
                "default_event_code": "Manor",
                "roborio_host": "10.1.18.2",
                "auto_pull_non_fms_logs": True,
                "media_recency_minutes": 45,
            }
        )
        assert cleaned["default_event_code"] in ("Manor", "MANOR")
        assert cleaned["auto_pull_non_fms_logs"] is True
        assert cleaned["media_recency_minutes"] == 45

        pit_cfg = _offline_pit_config(tmp_path)
        pit_app = create_pit_app(pit_cfg, start_workers=False)
        with TestClient(pit_app, client=LOOPBACK_CLIENT) as client:
            res = client.post(
                "/api/updates/cart-config-overrides",
                json={
                    "overrides": {
                        "auto_pull_non_fms_logs": True,
                        "media_recency_minutes": 60,
                    }
                },
            )
            assert res.status_code == 200, res.text
            assert res.json()["cart_config_overrides"]["media_recency_minutes"] == 60

        overrides_file = pit_cfg.data_root_dir / "updates" / "cart-config-overrides.json"
        assert overrides_file.is_file(), "Item 11 requires persisting cart_config_overrides to disk"

        # Fresh Pit controller must reload persisted overrides from disk.
        pit_app_restarted = create_pit_app(pit_cfg, start_workers=False)
        with TestClient(pit_app_restarted, client=LOOPBACK_CLIENT) as client2:
            snap = client2.get("/api/updates").json()
            assert snap["cart_config_overrides"].get("media_recency_minutes") == 60
            assert snap["cart_config_overrides"].get("auto_pull_non_fms_logs") is True

    def test_item12_windows_session0_launcher_uses_windll_and_user_profile(self) -> None:
        win_session_src = (
            REPO_ROOT / "shared" / "frc_match_core" / "win_session.py"
        ).read_text(encoding="utf-8")
        pit_launcher_src = (REPO_ROOT / "pit-agent" / "pit_agent" / "launcher.py").read_text(
            encoding="utf-8"
        )
        debrief_launcher_src = (
            REPO_ROOT / "debrief-agent" / "debrief_agent" / "launcher.py"
        ).read_text(encoding="utf-8")

        assert "frc_match_core.win_session" in pit_launcher_src
        assert "frc_match_core.win_session" in debrief_launcher_src

        tree = ast.parse(win_session_src)
        code_only = _strip_python_comments(win_session_src)
        pit_code = _strip_python_comments(pit_launcher_src)
        debrief_code = _strip_python_comments(debrief_launcher_src)

        assert "WinDLL" in code_only  # Accepts WinDLL(...) and getattr(ctypes, "WinDLL")(...)
        assert "use_last_error=True" in code_only
        assert "get_last_error" in code_only
        assert "GetUserProfileDirectoryW" in code_only
        assert ".argtypes" in code_only
        assert re.search(
            r"WTSGetActiveConsoleSessionId\.restype\s*=\s*(?:wintypes\.DWORD|ctypes\.c_uint32)",
            code_only,
        )
        assert re.search(r"systemroot|windir", pit_code, re.IGNORECASE)

        for mod_tree, mod_code in (
            (tree, code_only),
            (ast.parse(pit_launcher_src), pit_code),
            (ast.parse(debrief_launcher_src), debrief_code),
        ):
            attr_names = {node.attr for node in ast.walk(mod_tree) if isinstance(node, ast.Attribute)}
            ident_names = {node.id for node in ast.walk(mod_tree) if isinstance(node, ast.Name)}
            assert "windll" not in attr_names
            assert "GetLastError" not in attr_names
            assert "CREATE_NEW_CONSOLE" not in (ident_names | attr_names)
            assert not re.search(r"\b0x0*10\b", mod_code)

    @pytest.mark.asyncio
    async def test_item13_localsystem_rclone_config_and_utf8_sig_shuttle(
        self, tmp_path: Path
    ) -> None:
        winsw_xml = (REPO_ROOT / "deploy" / "winsw" / "Team118-PitAgent.xml").read_text(
            encoding="utf-8"
        )
        assert "RCLONE_CONFIG" in winsw_xml
        assert r"C:\ProgramData\Team118\rclone.conf" in winsw_xml

        rclone_doc = (
            REPO_ROOT / "pit-agent" / "windows" / "rclone-shared-drive-setup.md"
        ).read_text(encoding="utf-8")
        assert "pit-config.yaml" in rclone_doc and "pit-agent.yaml" not in rclone_doc

        prov_pit = (REPO_ROOT / "deploy" / "provision-pit-win11.ps1").read_text(encoding="utf-8")
        verify_ps1 = (REPO_ROOT / "deploy" / "verify-node.ps1").read_text(encoding="utf-8")
        uploader_py = (REPO_ROOT / "pit-agent" / "pit_agent" / "cloud_uploader.py").read_text(
            encoding="utf-8"
        )
        assert "RCLONE_CONFIG" in prov_pit
        assert '"--config"' in verify_ps1 and "rclone_config_file" in verify_ps1
        assert "--config" in uploader_py

        assert "rclone_config_file" in PitConfig.model_fields, (
            "PitConfig must expose rclone_config_file (Item 13)"
        )

        shuttle_dir = tmp_path / "bom_shuttle"
        _init_shuttle_dir(shuttle_dir, with_bom=True)
        pit_cfg = _offline_pit_config(tmp_path)
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()
        try:
            marker = pit_ctrl.sync_engine.validate_shuttle_marker(shuttle_dir)
            assert marker is not None, "validate_shuttle_marker must parse UTF-8 BOM .frc-shuttle.json"
            assert marker.label == "FRC_SHUTTLE"
        finally:
            await pit_ctrl.ledger.close()

    def test_item14_bundle_store_concurrency_avi_sibling_move_and_staging_persistence(
        self, tmp_path: Path
    ) -> None:
        store = BundleStore(tmp_path / "archive")
        bdir, _ = store.ensure_bundle(
            event_code="Manor",
            season_year=2026,
            match_type="Q",
            match_number=20,
            display_name="Q20",
        )

        # 1. Concurrent record_file writes from multiple threads must not corrupt manifest.json.
        def _record_one(idx: int) -> None:
            rel = f"robot/file_{idx}.wpilog"
            p = bdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            data = f"LOG_{idx}".encode("ascii") * 64
            p.write_bytes(data)
            store.record_file(
                bdir,
                BundleFileEntry(
                    relative_path=rel,
                    category="robot_log",
                    source_device="roborio",
                    original_filename=f"file_{idx}.wpilog",
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                ),
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(_record_one, range(12)))
        reloaded = store.load_manifest(bdir)
        assert reloaded is not None
        assert len(reloaded.files) == 12

        # 2. Moving a Limelight .mp4 must symmetrically move its companion .avi sibling too.
        src_dir, src_m = store.ensure_bundle(
            event_code="Manor",
            season_year=2026,
            match_type="Q",
            match_number=21,
            display_name="Q21",
        )
        for ext, payload in ((".mp4", b"MP4_BYTES"), (".avi", b"AVI_BYTES")):
            rel = f"limelight/ll-front/clip_01{ext}"
            dest = src_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
            store.record_file(
                src_dir,
                BundleFileEntry(
                    relative_path=rel,
                    category="limelight_video",
                    source_device="limelight:ll-front",
                    original_filename=f"clip_01{ext}",
                    size_bytes=len(payload),
                    sha256=hashlib.sha256(payload).hexdigest(),
                ),
            )

        move_res = store.move_file(
            src_m.bundle_id,
            "limelight/ll-front/clip_01.mp4",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=22,
            target_display_name="Q22",
        )
        dst_dir, dst_m = move_res[0], move_res[1]
        dst_rels = {f.relative_path for f in dst_m.files}
        assert "limelight/ll-front/clip_01.mp4" in dst_rels
        assert "limelight/ll-front/clip_01.avi" in dst_rels
        assert (dst_dir / "limelight" / "ll-front" / "clip_01.avi").is_file()

        # 3. prune_empty_bundles() preserves empty _STAGING/INBOX while pruning other empty bundles.
        s_dir, _ = store.ensure_bundle(
            event_code="_STAGING",
            season_year=2026,
            match_type=None,
            match_number=None,
            display_name="STAGING",
            event_dir="_STAGING",
            match_dir="INBOX",
            bundle_id=STAGING_BUNDLE_ID,
            bundle_kind="staged",
        )
        e_dir, e_m = store.ensure_bundle(
            event_code="Manor",
            season_year=2026,
            match_type="Q",
            match_number=24,
            display_name="Q24",
        )
        pruned = store.prune_empty_bundles()
        assert STAGING_BUNDLE_ID not in pruned
        assert e_m.bundle_id in pruned
        assert s_dir.is_dir(), "_STAGING/INBOX directory must remain persistent when empty"
        assert (s_dir / "manifest.json").is_file()
        assert not e_dir.exists()

    def test_item15_theme_parity_web_portal_spring_and_pit_status_fields(
        self, tmp_path: Path
    ) -> None:
        # Shared theme byte-identity (regression invariant)
        for fname in ("index.css", "sky.ts"):
            cart_bytes = (REPO_ROOT / "cart-hub" / "frontend" / "src" / fname).read_bytes()
            pit_bytes = (REPO_ROOT / "pit-agent" / "dashboard" / "src" / fname).read_bytes()
            assert cart_bytes == pit_bytes, f"{fname} must remain byte-identical across Cart and Pit"

        # M6 sky.ts pauses timer loops when hidden/detached
        cart_sky = (REPO_ROOT / "cart-hub" / "frontend" / "src" / "sky.ts").read_text(
            encoding="utf-8"
        )
        every_fn = cart_sky.split("function every", 1)[1].split("export function startSkyEvents", 1)[0]
        assert "clearTimeout" in every_fn

        # Web Portal spring 4 ms sub-stepping + dynamic relative clamping (no bare "4" or "Math.max(")
        wp_spring = (REPO_ROOT / "web-portal" / "src" / "motion" / "spring.tsx").read_text(
            encoding="utf-8"
        )
        assert "0.004" in wp_spring
        assert re.search(r"while\s*\(\s*remaining", wp_spring)
        assert re.search(r"Math\.min\(\s*MAX_STEP_SECONDS", wp_spring)
        assert re.search(
            r"Math\.abs\(\s*safeTarget\s*-\s*safeStart\s*\)"
            r"|Math\.abs\(\s*targetRef\.current\s*-\s*startRef\.current\s*\)",
            wp_spring,
        )
        assert re.search(
            r"Math\.min\([^\n]*(?:safeStart|startRef\.current)[^\n]*(?:safeTarget|targetRef\.current)",
            wp_spring,
        )
        assert re.search(
            r"Math\.max\([^\n]*(?:safeStart|startRef\.current)[^\n]*(?:safeTarget|targetRef\.current)",
            wp_spring,
        )

        # Pit /api/status and /ws/status expose consistent fields including rclone_enabled & rclone_path
        # plus matching bundle/unsorted counts across HTTP and WebSocket (Item 15 refresh_status_counts).
        pit_cfg = _offline_pit_config(tmp_path)
        pit_app = create_pit_app(pit_cfg, start_workers=False)
        pit_ctrl: PitAgentController = pit_app.state.controller
        _seed_bundle_with_wpilog(pit_ctrl.store, match_number=1, display_name="Q1")
        _seed_bundle_with_wpilog(
            pit_ctrl.store,
            event_code="_UNSORTED",
            match_type=None,
            match_number=None,
            display_name="UNSORTED_01",
            event_dir="_UNSORTED",
            match_dir="RUN_01",
            bundle_kind="unsorted",
            drive_approval="local_only",
        )
        with TestClient(pit_app, client=LOOPBACK_CLIENT) as client:
            with client.websocket_connect("/ws/status") as ws:
                ws_status = ws.receive_json()
            http_status = client.get("/api/status").json()
            assert "rclone_enabled" in http_status
            assert "rclone_path" in http_status
            assert ws_status["rclone_enabled"] == http_status["rclone_enabled"]
            assert "rclone_path" in ws_status
            assert http_status["matches_total"] == ws_status["matches_total"] == 1
            assert http_status["unsorted_file_count"] == ws_status["unsorted_file_count"] == 1

    def test_item16_ci_release_workflows_and_e2e_harness_contracts(self) -> None:
        ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        rel_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        build_rel = (REPO_ROOT / "deploy" / "build-release.ps1").read_text(encoding="utf-8")
        servers_ts = (REPO_ROOT / "e2e" / "helpers" / "servers.ts").read_text(encoding="utf-8")
        todo_py = (REPO_ROOT / "tests" / "test_todo_fixes.py").read_text(encoding="utf-8")

        ci_data = yaml.safe_load(ci_yml)
        rel_data = yaml.safe_load(rel_yml)

        def _job_uses_os(job: dict[str, Any], os_name: str) -> bool:
            if os_name in str(job.get("runs-on", "")):
                return True
            return os_name in str(job.get("strategy", {}).get("matrix", {}))

        def _job_runs_cmd(job: dict[str, Any], cmd_sub: str) -> bool:
            return any(cmd_sub in str(s.get("run", "")) for s in job.get("steps", []))

        pytest_jobs = [j for j in ci_data.get("jobs", {}).values() if _job_runs_cmd(j, "pytest")]
        assert any(_job_uses_os(j, "ubuntu-latest") for j in pytest_jobs), (
            "CI must run pytest on ubuntu-latest (not only windows-latest)"
        )
        assert any(_job_uses_os(j, "windows-latest") for j in pytest_jobs)
        assert any("playwright" in yaml.dump(j).lower() for j in ci_data.get("jobs", {}).values())
        assert "test-lan-policy.ps1" in ci_yml
        assert re.search(r"bash\s+-n\s+[^\r\n]*install-ubuntu\.sh", ci_yml)
        assert re.search(r"\btest:api\b|\bnpm\s+test\b|test-api\.mjs", ci_yml)
        assert re.search(r"ruff\s+check[^\r\n]*\be2e\b", ci_yml)

        build_job = rel_data["jobs"]["build-and-publish"]
        assert any(
            str(s.get("uses", "")).startswith("actions/setup-python@") for s in build_job["steps"]
        ), "release.yml build-and-publish must include actions/setup-python"
        assert ".build-cache\\python\\python.exe" not in rel_yml
        verify_dump = yaml.dump(rel_data["jobs"]["verify"])
        assert "web-portal" in verify_dump
        assert re.search(r"\btest:api\b|\bnpm\s+test\b|test-api\.mjs", verify_dump)

        zip_check_text = "\n".join(
            str(s.get("run", "")) for s in build_job["steps"] if "ZipFile" in str(s.get("run", ""))
        )
        for required_asset in (
            "cart-config-migrations.json",
            "provision-cart-win11.ps1",
            "provision-pit-win11.ps1",
            "enable-cart-kiosk.ps1",
            "verify-node.ps1",
            "update.ps1",
            "uninstall.ps1",
            "deploy/winsw",
            "index.html",
            "python/python.exe",
            "wheelhouse",
        ):
            assert required_asset in zip_check_text, (
                f"Release zip assertion in release.yml missing {required_asset}"
            )

        assert re.search(
            r"Expected(?:Sha256|Hash)|Get-FileHash|Sha256.*mismatch", build_rel, re.IGNORECASE
        )
        assert "lryam" not in servers_ts.lower()
        assert "E2E_READY:" in servers_ts
        assert 'if platform.system() == "Windows":' not in todo_py

    def test_item17_web_portal_csp_headers_and_strict_patch_script(self) -> None:
        headers = (REPO_ROOT / "web-portal" / "public" / "_headers").read_text(encoding="utf-8")
        for directive in (
            "default-src",
            "script-src",
            "style-src",
            "img-src",
            "media-src",
            "connect-src",
            "worker-src",
            "frame-src",
            "'wasm-unsafe-eval'",
        ):
            assert directive in headers, f"CSP _headers missing {directive}"
        assert "/ascope/*" in headers

        patch_script = (REPO_ROOT / "web-portal" / "scripts" / "patch-ascope-lite.mjs").read_text(
            encoding="utf-8"
        )
        build_ascope = (REPO_ROOT / "web-portal" / "scripts" / "build-ascope-lite.mjs").read_text(
            encoding="utf-8"
        )
        test_patch = (REPO_ROOT / "web-portal" / "scripts" / "test-patch.mjs").read_text(
            encoding="utf-8"
        )

        assert re.search(r"MOBILE_WARNING[^\r\n]*/g", patch_script)
        assert "assert.throws" in test_patch
        assert "npm install" not in build_ascope
        assert "origin tag" not in build_ascope and "--branch" not in build_ascope

        if shutil.which("node"):
            script_uri = (REPO_ROOT / "web-portal" / "scripts" / "patch-ascope-lite.mjs").as_uri()
            node_js = (
                f"import {{ patchLiteMainTs }} from '{script_uri}';\n"
                "const full = [\n"
                "  'fetch(`logs?folder=${encodeURIComponent(path)}`);',\n"
                "  'sendMessage(hubPort, \"show-when-ready\");',\n"
                "  'fetch(`logs/${encodeURIComponent(path)}?folder=${encodeURIComponent(prefs.remotePath)}`);',\n"
                "  'TOO_SMALL_WARNING.hidden = false;',\n"
                "  'MOBILE_WARNING.hidden = true || false;',\n"
                "  'MOBILE_WARNING.hidden = false;',\n"
                "].join('\\n');\n"
                "const out = patchLiteMainTs(full);\n"
                "if ((out.match(/MOBILE_WARNING\\.hidden\\s*=\\s*true;/g) || []).length !== 2) process.exit(2);\n"
                "for (const rm of [\n"
                "  'TOO_SMALL_WARNING.hidden = false;',\n"
                "  'MOBILE_WARNING.hidden = true || false;\\nMOBILE_WARNING.hidden = false;',\n"
                "  'fetch(`logs?folder=${encodeURIComponent(path)}`);',\n"
                "  'fetch(`logs/${encodeURIComponent(path)}?folder=${encodeURIComponent(prefs.remotePath)}`);',\n"
                "  'sendMessage(hubPort, \"show-when-ready\");',\n"
                "]) {\n"
                "  let threw = false;\n"
                "  try { patchLiteMainTs(full.replace(rm, '// missing')); } catch { threw = true; }\n"
                "  if (!threw) process.exit(3);\n"
                "}\n"
            )
            proc = subprocess.run(
                ["node", "--input-type=module", "-e", node_js],
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert proc.returncode == 0, (
                f"patchLiteMainTs strict contract probe failed ({proc.returncode}): {proc.stderr}"
            )

    @pytest.mark.asyncio
    async def test_item18_ds_upload_dedup_and_companion_tools_stop(self, tmp_path: Path) -> None:
        cart_cfg = _offline_cart_config(tmp_path)
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        try:
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            transport = httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT)
            async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
                payload = b"DSLOG_PAYLOAD_DEDUP_TEST_12345"
                r1 = await api.post(
                    "/api/ds/upload",
                    files={"file": ("2026_04_01_14_00_00.dslog", payload, "application/octet-stream")},
                )
                assert r1.status_code == 200
                status1 = (await api.get("/api/status")).json()
                assert status1["ds_logs_ingested"] == 1

                r2 = await api.post(
                    "/api/ds/upload",
                    files={"file": ("2026_04_01_14_00_00.dslog", payload, "application/octet-stream")},
                )
                assert r2.status_code == 200
                # Deduplicated upload must not increment ds_logs_ingested twice or duplicate manifest files.
                status2 = (await api.get("/api/status")).json()
                assert status2["ds_logs_ingested"] == 1, (
                    f"Duplicate .dslog upload must be deduplicated via ledger, got ds_logs_ingested={status2['ds_logs_ingested']}"
                )
                staged = cart_ctrl.store.get_bundle(STAGING_BUNDLE_ID)
                assert staged is not None
                assert len(staged[1].files) == 1
        finally:
            await cart_ctrl.ledger.close()

        # Both companion clients expose .stop() and terminate run() cleanly.
        debrief = DebriefSyncClient(
            device_id="debrief-stop-test",
            label="Debrief Stop",
            archive_root=tmp_path / "debrief_archive",
            poll_interval=60.0,
        )
        pusher = DsLogPusher(
            log_dir=tmp_path / "ds_logs",
            poll_interval=60.0,
        )
        assert callable(getattr(debrief, "stop", None)), "DebriefSyncClient must provide stop()"
        assert callable(getattr(pusher, "stop", None)), "DsLogPusher must provide stop()"

        debrief.stop()
        pusher.stop()
        await asyncio.wait_for(debrief.run(), timeout=2.0)
        await asyncio.wait_for(pusher.run(), timeout=2.0)

    def test_item19_tooling_and_mock_test_v12_alignment(self) -> None:
        for rel_dir in ("tools", "e2e", "mock-test"):
            base = REPO_ROOT / rel_dir
            for path in base.rglob("*"):
                if not path.is_file() or any(part in _SKIP_PS_DIRS for part in path.parts):
                    continue
                if path.suffix.lower() not in {".py", ".ts", ".ps1", ".md", ".json", ".yaml", ".yml"}:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                assert "lryam" not in text.lower(), f"Hardcoded personal path found in {path}"

        mock_sftp = (REPO_ROOT / "tools" / "mock_roborio_sftp.py").read_text(encoding="utf-8")
        assert "ctre-logs" in mock_sftp

        mock_ll = _strip_python_comments(
            (REPO_ROOT / "tools" / "mock_limelight_http.py").read_text(encoding="utf-8")
        )
        assert "self.started_at" not in mock_ll

        sandbox_ctl = (REPO_ROOT / "tools" / "sandbox_ctl.py").read_text(encoding="utf-8")
        assert not re.search(r'["\']tba_enabled["\']\s*:\s*True\b', sandbox_ctl)
        assert not re.search(r'\.get\(\s*["\']tba_enabled["\']\s*,\s*True\b', sandbox_ctl)
        assert re.search(
            r'(?:["\']tba_enabled["\']\s*:\s*False|tba_enabled\s*=\s*False|\.get\(\s*["\']tba_enabled["\']\s*,\s*False)',
            sandbox_ctl,
        )
        assert "driverstation/" in sandbox_ctl and not re.search(r'["\']ds/', sandbox_ctl)
        assert "build_synthetic_wpilog" in sandbox_ctl and "active_event.json" in sandbox_ctl

        comp_sim = (REPO_ROOT / "tools" / "competition_sim.py").read_text(encoding="utf-8")
        assert not re.search(r"""@app\.on_event\(\s*["']startup["']\s*\)""", comp_sim)
        assert "build_synthetic_wpilog" in comp_sim
        assert '"schedule_status") == "fresh"' not in comp_sim

        hw_tests = (REPO_ROOT / "tools" / "run_hw_tests.py").read_text(encoding="utf-8")
        assert "shlex.quote" in hw_tests

        readme = (REPO_ROOT / "mock-test" / "README.md").read_text(encoding="utf-8")
        runbook = (REPO_ROOT / "mock-test" / "FLIGHT-CREW-DRILL-RUNBOOK.md").read_text(
            encoding="utf-8"
        )
        # Permit legitimate /api/ds/upload & /api/media/upload while rejecting bare /upload
        assert not re.search(r"(?<!/ds)(?<!/media)/upload\b", readme)
        assert not re.search(r"(?<!/ds)(?<!/media)/upload\b", runbook)
        assert "SAFE TO PULL SHUTTLE SSD" not in readme
        assert "TBA & Event Schedule" not in runbook

        cart_mock = (REPO_ROOT / "mock-test" / "cart-mock-config.yaml").read_text(encoding="utf-8")
        pit_drill = (REPO_ROOT / "mock-test" / "start-pit-drill.ps1").read_text(encoding="utf-8")
        assert "ctre-logs" in cart_mock
        assert not re.search(
            r'"tba_enabled"\s*:\s*true|tba_enabled:\s*true', pit_drill, re.IGNORECASE
        )

    def test_item20_defaults_platform_scripts_docs_and_no_unapproved_license(self, tmp_path: Path) -> None:
        import cart_hub
        import pit_agent

        assert Team118Defaults().cart_robot_ip == "10.1.18.250"
        assert PitConfig().ffmpeg_enabled is False
        assert not (REPO_ROOT / "LICENSE").exists(), "Do not add LICENSE without explicit user sign-off"

        assert cart_hub.__version__ != "0.1.0"
        assert pit_agent.__version__ != "0.1.0"
        assert create_cart_app(_offline_cart_config(tmp_path), start_workers=False).version != "0.1.0"
        assert create_pit_app(_offline_pit_config(tmp_path), start_workers=False).version != "0.1.0"

        env_yml = (REPO_ROOT / "environment.yml").read_text(encoding="utf-8")
        assert "cryptography" in env_yml and "pydantic-settings" not in env_yml
        shared_toml = (REPO_ROOT / "shared" / "pyproject.toml").read_text(encoding="utf-8")
        assert "pydantic-settings" not in shared_toml
        matcher_py = (REPO_ROOT / "shared" / "frc_match_core" / "matcher.py").read_text(
            encoding="utf-8"
        )
        matcher_code = _strip_python_comments(matcher_py)
        assert matcher_code.count("if parsed_wpilog is not None and not parsed_wpilog.is_fms:") == 1, (
            "Duplicate unreachable non-FMS wpilog branch (matcher.py:384-396) must be removed"
        )
        cart_state = (REPO_ROOT / "cart-hub" / "backend" / "cart_hub" / "state.py").read_text(
            encoding="utf-8"
        )
        assert "def resolve_bundle_for_fms_log" not in cart_state

        ubuntu_sh = REPO_ROOT / "cart-hub" / "system" / "install-ubuntu.sh"
        ubuntu_text = ubuntu_sh.read_text(encoding="utf-8")
        assert "ffmpeg" in ubuntu_text
        if platform.system() != "Windows" and shutil.which("bash"):
            res = subprocess.run(["bash", "-n", str(ubuntu_sh)], capture_output=True, text=True, timeout=10)
            assert res.returncode == 0, f"bash -n failed on install-ubuntu.sh: {res.stderr}"


# ===========================================================================
# TIER 2 — BOUNDARY & CORNER CASES (Overflow, Injection, Security, Limits)
# ===========================================================================


class TestTier2BoundaryAndCornerCases:
    """Boundary, overflow, malformed input, injection, and platform corner cases."""

    @pytest.mark.asyncio
    async def test_item04_cloud_uploader_attempt_700_no_overflow_and_skips_deleted_and_local_only(
        self, tmp_path: Path
    ) -> None:
        from pit_agent.sync_engine import PitLiveStatus

        cfg = _offline_pit_config(
            tmp_path,
            rclone_enabled=True,
            rclone_remote="team118-gdrive:",
            rclone_base_backoff_seconds=5.0,
            rclone_max_backoff_seconds=120.0,
        )
        store = BundleStore(cfg.archive_path)
        ledger = TransferLedger(cfg.ledger_db_path)
        await ledger.init()
        worker: CloudUploadWorker | None = None
        worker2: CloudUploadWorker | None = None
        try:
            attempts_called: list[str] = []

            async def _always_fail(local_path: Path, remote_dest: str) -> None:
                attempts_called.append(local_path.name)
                raise RuntimeError("offline network unreachable")

            status = PitLiveStatus()
            worker = CloudUploadWorker(cfg, store, ledger, status, upload_executor=_always_fail)

            # 1. attempt=700 must NOT raise OverflowError (3**646 overflows float).
            bdir, manifest, entry = _seed_bundle_with_wpilog(store, match_number=1, display_name="Q1")
            await worker._queue.put(
                _QueuedUpload(
                    priority=10,
                    seq=next(worker._seq),
                    bundle_id=manifest.bundle_id,
                    event_dir=manifest.event_dir,
                    match_dir=manifest.match_dir,
                    local_path=bdir / entry.relative_path,
                    relative_path=entry.relative_path,
                    sha256=entry.sha256,
                    attempt=700,
                )
            )
            did_work = await worker.process_next()
            assert did_work is True
            worker.stop()  # Cancel scheduled retry timers cleanly.

            # 2. Pre-upload re-checks skip deleted files AND bundles transitioned to local_only (opaque-box).
            uploaded_w2: list[tuple[Path, str]] = []

            async def _record_upload(local_path: Path, remote_dest: str) -> None:
                uploaded_w2.append((local_path, remote_dest))

            worker2 = CloudUploadWorker(cfg, store, ledger, PitLiveStatus(), upload_executor=_record_upload)
            del_dir, del_m, del_e = _seed_bundle_with_wpilog(
                store, match_number=2, display_name="Q2", drive_approval="approved"
            )
            assert await worker2.enqueue_bundle(del_dir, del_m) >= 1
            (del_dir / del_e.relative_path).unlink()  # Delete file after enqueueing.

            loc_dir, loc_m, loc_e = _seed_bundle_with_wpilog(
                store, match_number=3, display_name="Q3", drive_approval="approved"
            )
            assert await worker2.enqueue_bundle(loc_dir, loc_m) >= 1
            # Transition queued bundle to local_only Test Run on disk before worker drains.
            loc_m.bundle_kind = "test"
            loc_m.drive_approval = "local_only"
            store.save_manifest(loc_dir, loc_m)

            await worker2.drain_queue()
            uploaded_names = [p.name for p, _ in uploaded_w2]
            assert del_e.original_filename not in uploaded_names, "Deleted file must be skipped before upload"
            assert loc_e.original_filename not in uploaded_names, "local_only bundle must be skipped before upload"
            assert not any(f"/{loc_m.match_dir}/" in dest for _, dest in uploaded_w2), (
                "No files (including manifest.json) from a local_only bundle may be uploaded"
            )
        finally:
            if worker is not None:
                worker.stop()
            if worker2 is not None:
                worker2.stop()
            await ledger.close()

    def test_item05_truncated_wpilog_returns_none_and_hoot_prefers_enabled_cluster(
        self, tmp_path: Path
    ) -> None:
        # Truncate a disabled-so-far synthetic .wpilog mid-record (power-loss scenario).
        full = build_synthetic_wpilog(
            tmp_path / "powerloss.wpilog",
            enabled_segments=[],
            total_duration_s=30.0,
            fms_attached=False,
        )
        raw = full.read_bytes()
        truncated = tmp_path / "truncated.wpilog"
        truncated.write_bytes(raw[:-8])
        insp = inspect_wpilog(truncated)
        assert insp.valid_wpilog is True
        assert insp.was_enabled is None, "Truncated .wpilog before EOF must return was_enabled=None"

        # .hoot clustering must prefer an enabled cluster over a nearby disabled bench boot.
        now = datetime(2026, 4, 1, 15, 0, 0, tzinfo=timezone.utc)
        files = [
            StagedFileItem(
                relative_path="robot/bench_disabled.wpilog",
                original_filename="bench_disabled.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=80_000,
                captured_at=now - timedelta(seconds=20),
                wpilog_was_enabled=False,
                wpilog_enabled_seconds=0.0,
            ),
            StagedFileItem(
                relative_path="robot/practice_enabled.wpilog",
                original_filename="practice_enabled.wpilog",
                category="robot_log",
                source_device="roborio",
                size_bytes=120_000,
                captured_at=now,
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=45.0,
            ),
            StagedFileItem(
                relative_path="robot/canivore_run.hoot",
                original_filename="canivore_run.hoot",
                category="hoot_log",
                source_device="roborio",
                size_bytes=60_000,
                captured_at=now - timedelta(seconds=12),
            ),
        ]
        groups = group_staged_runs(files, active_match_label=None, now=now + timedelta(seconds=30))
        enabled_group = next(g for g in groups if g.was_enabled is True)
        assert any(f.original_filename == "canivore_run.hoot" for f in enabled_group.files), (
            ".hoot must prefer enabled cluster over disabled bench boot"
        )

    def test_item02_colon_display_name_and_unsafe_path_returns_400_on_pit(
        self, tmp_path: Path
    ) -> None:
        pit_cfg = _offline_pit_config(tmp_path)
        pit_app = create_pit_app(pit_cfg, start_workers=False)
        with TestClient(pit_app, client=LOOPBACK_CLIENT, raise_server_exceptions=False) as client:
            pit_ctrl: PitAgentController = pit_app.state.controller
            _, m_src, _ = _seed_bundle_with_wpilog(pit_ctrl.store, match_number=10, display_name="Q10")
            _, m_test, _ = _seed_bundle_with_wpilog(
                pit_ctrl.store,
                match_type=None,
                match_number=None,
                display_name="Test 04-01 14:30",
                event_dir="2026_Manor",
                match_dir="Test_20260401_143000",
                bundle_kind="test",
                drive_approval="local_only",
                filename="existing_test.wpilog",
            )
            _, m_unsorted, _ = _seed_bundle_with_wpilog(
                pit_ctrl.store,
                event_code="_UNSORTED",
                match_type=None,
                match_number=None,
                display_name="Unsorted 04-01 14:35",
                event_dir="_UNSORTED",
                match_dir="RUN_01",
                bundle_kind="unsorted",
                drive_approval="local_only",
                filename="unsorted_existing.wpilog",
            )

            from frc_match_core.storage import UnsafePathError

            # Pit FastAPI app MUST register @app.exception_handler(UnsafePathError) returning HTTP 400 (never 500).
            assert UnsafePathError in pit_app.exception_handlers, (
                "Pit FastAPI app must register @app.exception_handler(UnsafePathError) (Item 2)"
            )
            bad_sched = client.post("/api/schedule/event", json={"event_code": "../escape"})
            assert bad_sched.status_code == 400, (
                f"POST /api/schedule/event must map UnsafePathError to 400, got {bad_sched.status_code}"
            )
            bad_reassign = client.post(
                f"/api/matches/{m_src.bundle_id}/reassign",
                json={"match_label": "Q99", "event_code": "../escape"},
            )
            assert bad_reassign.status_code in (400, 422), (
                f"POST /api/matches/{{id}}/reassign with unsafe event_code must return 400/422, got {bad_reassign.status_code}"
            )

            # Moving into an existing colon-named Test Run bundle succeeds cleanly.
            move_to_test = client.post(
                f"/api/matches/{m_src.bundle_id}/move-file",
                json={
                    "relative_path": "robot/FRC_Q10.wpilog",
                    "target_bundle_id": m_test.bundle_id,
                },
            )
            assert move_to_test.status_code == 200, move_to_test.text
            assert (pit_ctrl.store.root / "2026_Manor" / "Test_20260401_143000").is_dir()

            # Moving into an existing _UNSORTED bundle keeps event_dir == "_UNSORTED" (never 2026__UNSORTED).
            _, m_q11, _ = _seed_bundle_with_wpilog(pit_ctrl.store, match_number=11, display_name="Q11")
            move_to_unsorted = client.post(
                f"/api/matches/{m_q11.bundle_id}/move-file",
                json={
                    "relative_path": "robot/FRC_Q11.wpilog",
                    "target_bundle_id": m_unsorted.bundle_id,
                },
            )
            assert move_to_unsorted.status_code == 200, move_to_unsorted.text
            assert not (pit_ctrl.store.root / "2026__UNSORTED").exists()

    @pytest.mark.asyncio
    async def test_item11_ota_yaml_injection_and_wrong_types_rejected_before_transferring(
        self, tmp_path: Path
    ) -> None:
        # 1. Direct validator boundary checks: CR/LF/NUL injection, wrong types (bool-as-int), unknown keys.
        bad_payloads: list[dict[str, Any]] = [
            {"default_event_code": "Manor\npairing_token: evil"},
            {"roborio_host": "10.1.18.2\r\nhttp_port: 9999"},
            {"default_event_code": "Manor\x00null"},
            {"auto_pull_fms_logs": "true"},
            {"media_recency_minutes": True},
            {"media_recency_minutes": "45"},
            {"pairing_token": "hijack"},
            {"roborio_password": "secret"},
        ]
        for bad in bad_payloads:
            with pytest.raises((ValueError, TypeError)):
                validate_cart_config_overrides(bad)

        # 2. Cart POST /api/update/apply MUST validate config_overrides BEFORE setting update_state="transferring".
        cart_install = tmp_path / "cart_install"
        _seed_managed_install(cart_install, "1.0.0")
        priv_b64, pub_b64 = _make_ed25519_keypair()
        pkg_zip, pkg_sha = _make_release_zip(tmp_path / "pkg.zip", "1.1.0")
        pkg_sig = sign_release_digest("1.1.0", pkg_sha, priv_b64)

        cart_cfg = _offline_cart_config(
            tmp_path,
            install_root=str(cart_install),
            release_signing_public_key=pub_b64,
        )
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        try:
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            transport = httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT)
            async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
                # Notify offer and confirm on Cart touchscreen so state == "requested".
                n_res = await api.post(
                    "/api/update/notify",
                    json={"latest_version": "1.1.0", "pit_version": "1.1.0"},
                )
                assert n_res.status_code == 200
                req_res = await api.post("/api/update/request")
                assert req_res.status_code == 200
                assert cart_ctrl.state.update_state == "requested"

                injected_overrides = json.dumps({"default_event_code": "Manor\npairing_token: bad"})
                apply_res = await api.post(
                    "/api/update/apply",
                    data={
                        "version": "1.1.0",
                        "sha256": pkg_sha,
                        "signature": pkg_sig,
                        "config_overrides": injected_overrides,
                    },
                    files={"package": ("pkg.zip", pkg_zip.read_bytes(), "application/zip")},
                )
                assert apply_res.status_code == 400
                assert cart_ctrl.state.update_state != "transferring", (
                    "Invalid config_overrides must fail BEFORE transitioning update_state to transferring"
                )
        finally:
            await cart_ctrl.ledger.close()

    def test_item13_zero_utf8_bom_or_em_dash_in_powershell_scripts(self) -> None:
        ps_files = sorted(
            p for p in REPO_ROOT.rglob("*.ps1") if not any(part in _SKIP_PS_DIRS for part in p.parts)
        )
        assert ps_files, "Expected PowerShell scripts in repo"
        bom_write_re = re.compile(
            r"(?:Set-Content|Out-File|Add-Content)[^\r\n]*-Encoding\s+['\"]?utf8['\"]?\b",
            re.IGNORECASE,
        )
        for ps_path in ps_files:
            raw = ps_path.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {ps_path}"
            text = raw.decode("utf-8")
            non_ascii = [ch for ch in text if ord(ch) > 127]
            assert not non_ascii, f"Non-ASCII chars found in {ps_path}: {non_ascii[:5]}"
            assert not bom_write_re.search(text), f"PS 5.1 UTF-8 BOM write found in {ps_path}"

        updater_src = (REPO_ROOT / "shared" / "frc_match_core" / "updater.py").read_text(
            encoding="utf-8"
        )
        assert not bom_write_re.search(updater_src), (
            "PS 5.1 UTF-8 BOM write found in shared/frc_match_core/updater.py"
        )

    @pytest.mark.asyncio
    async def test_item07_edit_log_exceeds_500_ops_and_reassign_cleans_orphaned_records(
        self, tmp_path: Path
    ) -> None:
        ledger = TransferLedger(tmp_path / "edits.db")
        await ledger.init()
        try:
            for idx in range(550):
                await ledger.record_edit(
                    BundleEditOp(
                        op_id=f"op-{idx:04d}",
                        origin="cart",
                        op_type="set_drive_approval",
                        src_bundle_id=f"2026_Manor_Q{idx + 1}",
                        drive_approval="approved",
                    )
                )
            edits = await ledger.list_edits()
            assert len(edits) == 550, "list_edits must not silently drop ops past 500"

            # Overlapping sync_records on old & new bundle_id -> reassign must leave ZERO old rows.
            await ledger.mark_sync_status(
                bundle_id="2026_Manor_Q1",
                relative_path="robot/a.wpilog",
                target="pit_pc",
                sha256="aaa",
                status="complete",
            )
            await ledger.mark_sync_status(
                bundle_id="2026_Manor_Q2",
                relative_path="robot/a.wpilog",
                target="pit_pc",
                sha256="bbb",
                status="complete",
            )
            await ledger.reassign_bundle_records("2026_Manor_Q1", "2026_Manor_Q2")
            leftover = await ledger.get_sync_status("2026_Manor_Q1", "robot/a.wpilog", "pit_pc")
            assert leftover is None, "reassign_bundle_records must delete leftover old_bundle_id rows"
        finally:
            await ledger.close()

    def test_item09_web_portal_batching_unsorted_manifest_rejection_and_security(self) -> None:
        gdrive_ts = (
            REPO_ROOT / "web-portal" / "functions" / "api" / "_lib" / "gdrive.ts"
        ).read_text(encoding="utf-8")
        matches_ts = (REPO_ROOT / "web-portal" / "functions" / "api" / "matches.ts").read_text(
            encoding="utf-8"
        )
        events_ts = (REPO_ROOT / "web-portal" / "functions" / "api" / "events.ts").read_text(
            encoding="utf-8"
        )
        logs_idx = (REPO_ROOT / "web-portal" / "functions" / "api" / "logs" / "index.ts").read_text(
            encoding="utf-8"
        )

        resolve_body = gdrive_ts.split("export async function resolvePathToItem", 1)[1].split(
            "export async function ", 1
        )[0]
        list_matches_body = gdrive_ts.split("export async function listMatchesForEvent", 1)[1].split(
            "export async function ", 1
        )[0]
        list_wpilog_body = gdrive_ts.split("export async function listAllWpilogPaths", 1)[1].split(
            "export async function ", 1
        )[0]

        # Segment validation enforced in resolvePathToItem, listMatchesForEvent, listAllWpilogPaths & routes
        assert "isSafePathSegment" in resolve_body
        assert "isSafePathSegment" in list_matches_body
        assert "isSafePathSegment" in list_wpilog_body
        assert 'seg === "."' in gdrive_ts and 'seg === ".."' in gdrive_ts
        assert 'seg.startsWith("_")' in gdrive_ts and 'seg.startsWith(".")' in gdrive_ts
        assert '"manifest.json"' in gdrive_ts.split("function isSafe", 1)[1].split(
            "export async function", 1
        )[0]

        assert "isSafePathSegment" in matches_ts and "refresh" in matches_ts
        assert "refresh" in events_ts
        assert "isSafePathSegment" in logs_idx
        assert "ALLOWED_LOG_EXTENSIONS" in gdrive_ts and "ALLOWED_MEDIA_EXTENSIONS" in gdrive_ts
        assert "isAllowedExtensionForKind" in gdrive_ts

        # >23 match subrequest batching, concurrency cap, isolate TTL caches, token dedup & 401 retry
        assert '.join(" or ")' in gdrive_ts
        assert "MAX_DRIVE_CONCURRENCY" in gdrive_ts and "mapWithConcurrency" in gdrive_ts
        assert "rootFolderCache" in gdrive_ts and "eventMatchesCache" in gdrive_ts
        assert "parsedManifestCache" in gdrive_ts and "pathItemCache" in gdrive_ts
        assert (
            "inFlightTokenPromise" in gdrive_ts
            and "401" in gdrive_ts
            and "invalidateAccessToken" in gdrive_ts
        )
        assert "summaries.push(parsed)" not in gdrive_ts and "try {" in list_matches_body
        assert "driverstation/" in gdrive_ts
        assert "updated_at" in gdrive_ts.split(".sort((a, b)", 1)[1].split("});", 1)[0]

        test_api_script = REPO_ROOT / "web-portal" / "scripts" / "test-api.mjs"
        assert test_api_script.is_file()
        assert list((REPO_ROOT / "web-portal" / "tests").glob("*.test.mjs"))

        # Run zero-dep web-portal/scripts/test-patch.mjs; run test-api.mjs when esbuild is installed.
        if shutil.which("node"):
            proc = subprocess.run(
                ["node", str(REPO_ROOT / "web-portal" / "scripts" / "test-patch.mjs")],
                cwd=str(REPO_ROOT / "web-portal"),
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert proc.returncode == 0, f"test-patch.mjs failed: {proc.stdout}\n{proc.stderr}"
            if (REPO_ROOT / "web-portal" / "node_modules" / "esbuild").exists():
                api_proc = subprocess.run(
                    ["node", str(test_api_script)],
                    cwd=str(REPO_ROOT / "web-portal"),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert api_proc.returncode == 0, (
                    f"test-api.mjs failed: {api_proc.stdout}\n{api_proc.stderr}"
                )

    @pytest.mark.asyncio
    async def test_item18_ds_upload_128mb_cap_non_dslog_rejection_and_16_device_debrief_cap(
        self, tmp_path: Path
    ) -> None:
        cart_cfg = _offline_cart_config(tmp_path)
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        try:
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            transport = httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT)
            async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
                # 1. Non-DS extension rejected.
                bad_ext = await api.post(
                    "/api/ds/upload",
                    files={"file": ("evil.exe", b"MZ_NOT_DSLOG", "application/octet-stream")},
                )
                assert bad_ext.status_code in (400, 415)

                # 2. >128 MB .dslog rejected with HTTP 413 using a sparse temp file (<5 MB RAM).
                sparse_file = tmp_path / "oversize_129mb.dslog"
                with open(sparse_file, "wb") as fh:
                    fh.truncate(129 * 1024 * 1024)
                with open(sparse_file, "rb") as fh:
                    oversize_res = await api.post(
                        "/api/ds/upload",
                        files={"file": ("oversize_129mb.dslog", fh, "application/octet-stream")},
                    )
                assert oversize_res.status_code == 413

                # 3. 20 distinct debrief tablets -> debrief_devices capped at <= 16.
                for idx in range(20):
                    hb = await api.post(
                        "/api/debrief/heartbeat",
                        json={"device_id": f"tablet-{idx:02d}", "label": f"Tablet {idx}", "status": "idle"},
                    )
                    assert hb.status_code == 200
                status = (await api.get("/api/status")).json()
                assert len(status["debrief_devices"]) <= 16
        finally:
            await cart_ctrl.ledger.close()

    def test_item14_parser_wpilog_inspector_and_linux_non_mount_eject_edge_cases(
        self, tmp_path: Path
    ) -> None:
        # match_num == 0 must NOT be treated as an official FMS match.
        p_q0 = parse_wpilog_filename("FRC_20260401_140000_TXMAN_Q0.wpilog")
        assert p_q0 is not None
        assert p_q0.is_fms is False

        # AdvantageKit and collision-suffixed wpilogs must parse.
        p_akit = parse_wpilog_filename("akit_26-04-01_14-30-00_TXMAN_Q12.wpilog")
        assert p_akit is not None
        assert p_akit.match_number == 12
        p_coll = parse_wpilog_filename("FRC_20260401_140000_TXMAN_Q12_1.wpilog")
        assert p_coll is not None
        assert p_coll.match_number == 12

        # Limelight 1970 RTC timestamp must parse (not skipped by 20xx-only regex).
        ts_1970, _ = extract_capture_timestamp("rewind_19700101_000010.avi")
        assert ts_1970 is not None and ts_1970.year == 1970

        # Filename video timestamp must take precedence over fallback_mtime_epoch.
        fallback_epoch = datetime(2026, 4, 5, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        ts_vid, _ = extract_capture_timestamp(
            "VID_20260401_143000.mp4", fallback_mtime_epoch=fallback_epoch
        )
        assert ts_vid is not None and ts_vid.day == 1

        # FPS tokens _P60_ / _P30_ must NOT falsely parse as Practice match 60 / 30.
        assert parse_video_match_label("DJI_20260401_P60_0001.MP4") is None
        assert parse_video_match_label("VID_20260401_P30_0002.MP4") is None

        # Linux eject_volume on a plain non-mount directory must detect os.path.ismount == False
        # and succeed cleanly without invoking umount (matching Windows local-dir behavior).
        if platform.system() == "Linux":
            plain_dir = tmp_path / "not_a_mount"
            plain_dir.mkdir()
            ok, msg = eject_volume(plain_dir)
            assert ok is True, f"eject_volume on non-mount dir must return (True, ...), got ({ok!r}, {msg!r})"
            assert msg
            assert "umount" not in msg.lower()

    def test_item12_session0_0xffffffff_dword_and_no_startfile_in_session0(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        import pit_agent.launcher as launcher_mod

        def _set_out_ptr(ptr: Any, value: Any) -> None:
            if hasattr(ptr, "_obj"):
                ptr._obj.value = value
            elif hasattr(ptr, "contents"):
                ptr.contents.value = value
            else:
                raise AssertionError(f"Unsupported ctypes out-pointer: {type(ptr)!r}")

        class _FakeFunc:
            def __init__(self, impl: Any) -> None:
                self._impl = impl
                self.argtypes: Any = None
                self.restype: Any = None

            def __call__(self, *args: Any) -> Any:
                return self._impl(*args)

        class _FakeDll:
            def __getattr__(self, name: str) -> Any:
                if name.startswith("__") and name.endswith("__"):
                    raise AttributeError(name)
                stub = _FakeFunc(lambda *_a: 0)
                setattr(self, name, stub)
                return stub

        active_session = [0xFFFFFFFF]
        create_proc_calls: list[tuple[Any, ...]] = []

        class _FakeKernel32(_FakeDll):
            def __init__(self) -> None:
                self.WTSGetActiveConsoleSessionId = _FakeFunc(lambda: active_session[0])
                self.GetCurrentProcessId = _FakeFunc(lambda: 1234)
                self.ProcessIdToSessionId = _FakeFunc(self._pid_to_sid)
                self.CloseHandle = _FakeFunc(lambda _h: 1)

            @staticmethod
            def _pid_to_sid(_pid: int, sid_ptr: Any) -> int:
                # Session 0 (LocalSystem Windows service)
                _set_out_ptr(sid_ptr, 0)
                return 1

        class _FakeWtsapi32(_FakeDll):
            def __init__(self) -> None:
                self.WTSEnumerateSessionsW = _FakeFunc(lambda *_a: 0)
                self.WTSFreeMemory = _FakeFunc(lambda *_a: None)
                self.WTSQueryUserToken = _FakeFunc(self._query_user_token)

            @staticmethod
            def _query_user_token(_sid: Any, tok_ptr: Any) -> int:
                _set_out_ptr(tok_ptr, 0x1001)
                return 1

        class _FakeAdvapi32(_FakeDll):
            def __init__(self) -> None:
                self.DuplicateTokenEx = _FakeFunc(self._dup_token)
                self.CreateProcessAsUserW = _FakeFunc(self._create_proc)

            @staticmethod
            def _dup_token(_tok: Any, _acc: Any, _attr: Any, _imp: Any, _ttype: Any, out_ptr: Any) -> int:
                _set_out_ptr(out_ptr, 0x1002)
                return 1

            @staticmethod
            def _create_proc(*args: Any) -> int:
                create_proc_calls.append(args)
                return 1

        class _FakeUserenv(_FakeDll):
            def __init__(self) -> None:
                self.CreateEnvironmentBlock = _FakeFunc(self._create_env)
                self.DestroyEnvironmentBlock = _FakeFunc(lambda _env: 1)

            @staticmethod
            def _create_env(env_ptr: Any, _tok: Any, _inherit: Any) -> int:
                _set_out_ptr(env_ptr, 0x1003)
                return 1

        fake_dlls: dict[str, _FakeDll] = {
            "kernel32": _FakeKernel32(),
            "wtsapi32": _FakeWtsapi32(),
            "advapi32": _FakeAdvapi32(),
            "userenv": _FakeUserenv(),
        }

        def _fake_windll(name: str, use_last_error: bool = False) -> Any:
            assert use_last_error is True, (
                f"launcher.py must instantiate WinDLL({name!r}) with use_last_error=True"
            )
            key = name.lower().removesuffix(".dll")
            return fake_dlls.setdefault(key, _FakeDll())

        fake_sysroot = tmp_path / "FakeWindows"
        fake_sysroot.mkdir()
        (fake_sysroot / "explorer.exe").write_bytes(b"MZ")
        monkeypatch.setenv("SystemRoot", str(fake_sysroot))
        monkeypatch.setenv("WINDIR", str(fake_sysroot))
        monkeypatch.setattr(launcher_mod.platform, "system", lambda: "Windows")
        monkeypatch.setattr(ctypes, "WinDLL", _fake_windll, raising=False)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 0, raising=False)
        startfile_called: list[str] = []
        monkeypatch.setattr(os, "startfile", lambda p: startfile_called.append(str(p)), raising=False)

        # Scenario A: Session 0 with NO active interactive user session (0xFFFFFFFF)
        launcher_mod.open_folder_in_explorer(tmp_path)
        assert startfile_called == [], (
            "open_folder_in_explorer must NEVER fall back to os.startfile in Session 0"
        )
        assert fake_dlls["kernel32"].WTSGetActiveConsoleSessionId.restype in (
            wintypes.DWORD,
            ctypes.c_uint32,
        )

        fake_exe = tmp_path / "AdvantageScope.exe"
        fake_exe.write_bytes(b"MZ")
        fake_log = tmp_path / "match.wpilog"
        fake_log.write_bytes(b"WPILOG")
        launched = launcher_mod.open_wpilog_in_advantagescope(fake_log, configured_exe=str(fake_exe))
        assert launched is False
        assert startfile_called == []

        # Scenario B: Session 0 WITH active interactive session 1 -> CreateProcessAsUserW must pass
        # explicit %SystemRoot%\explorer.exe as lpApplicationName and omit CREATE_NEW_CONSOLE (0x10).
        active_session[0] = 1
        launcher_mod.open_folder_in_explorer(tmp_path)
        assert len(create_proc_calls) == 1
        app_raw = create_proc_calls[0][1]
        app_str = str(getattr(app_raw, "value", app_raw) or "")
        assert app_str, "CreateProcessAsUserW must pass explicit lpApplicationName (not None)"
        assert app_str.lower().endswith("explorer.exe")
        assert app_str.lower() != "explorer.exe", "Must pass full %SystemRoot%\\explorer.exe path"
        flags_raw = create_proc_calls[0][6]
        flags_int = int(getattr(flags_raw, "value", flags_raw))
        assert (flags_int & 0x00000010) == 0, (
            f"CreateProcessAsUserW must NOT set CREATE_NEW_CONSOLE (0x10); got flags={flags_int:#x}"
        )
        assert startfile_called == []

    def test_item17_wcag_aa_contrast_zero_low_contrast_red_badges(self) -> None:
        same_str_alert_inv = re.compile(
            r"""[`"'][^`"'\?:]*\bbg-hig-alert(?![-\w])[^`"'\?:]*\btext-hig-ink-inverse(?![-\w])[^`"'\?:]*[`"']"""
            r"""|[`"'][^`"'\?:]*\btext-hig-ink-inverse(?![-\w])[^`"'\?:]*\bbg-hig-alert(?![-\w])[^`"'\?:]*[`"']"""
        )
        same_str_err_prim = re.compile(
            r"""[`"'][^`"'\?:]*\bbg-hig-err(?![-\w])[^`"'\?:]*\btext-hig-ink-primary(?![-\w])[^`"'\?:]*[`"']"""
            r"""|[`"'][^`"'\?:]*\btext-hig-ink-primary(?![-\w])[^`"'\?:]*\bbg-hig-err(?![-\w])[^`"'\?:]*[`"']"""
        )
        obj_prop_alert_inv = re.compile(
            r'"[^"]*\bbg-hig-alert(?![-\w])[^"]*"\s*,\s*\w+\s*:\s*"[^"]*\btext-hig-ink-inverse(?![-\w])[^"]*"'
            r'|"[^"]*\btext-hig-ink-inverse(?![-\w])[^"]*"\s*,\s*\w+\s*:\s*"[^"]*\bbg-hig-alert(?![-\w])[^"]*"',
            re.DOTALL,
        )
        obj_prop_err_prim = re.compile(
            r'"[^"]*\bbg-hig-err(?![-\w])[^"]*"\s*,\s*\w+\s*:\s*"[^"]*\btext-hig-ink-primary(?![-\w])[^"]*"'
            r'|"[^"]*\btext-hig-ink-primary(?![-\w])[^"]*"\s*,\s*\w+\s*:\s*"[^"]*\bbg-hig-err(?![-\w])[^"]*"',
            re.DOTALL,
        )

        frontend_roots = (
            REPO_ROOT / "cart-hub" / "frontend" / "src",
            REPO_ROOT / "pit-agent" / "dashboard" / "src",
            REPO_ROOT / "web-portal" / "src",
        )
        for root in frontend_roots:
            for src_file in sorted(list(root.rglob("*.tsx")) + list(root.rglob("*.ts"))):
                text = src_file.read_text(encoding="utf-8")
                assert "backdrop-blur" not in text, f"backdrop-blur found in {src_file}"
                assert not same_str_alert_inv.search(text) and not obj_prop_alert_inv.search(text), (
                    f"Low-contrast bg-hig-alert + text-hig-ink-inverse in {src_file}"
                )
                assert not same_str_err_prim.search(text) and not obj_prop_err_prim.search(text), (
                    f"Low-contrast bg-hig-err + text-hig-ink-primary in {src_file}"
                )
                for lineno, line in enumerate(text.splitlines(), start=1):
                    assert not (
                        re.search(r"\bbg-hig-alert(?![-\w])", line)
                        and re.search(r"\btext-hig-ink-inverse(?![-\w])", line)
                    ), f"Low-contrast bg-hig-alert + text-hig-ink-inverse at {src_file}:{lineno}"
                    assert not (
                        re.search(r"\bbg-hig-err(?![-\w])", line)
                        and re.search(r"\btext-hig-ink-primary(?![-\w])", line)
                    ), f"Low-contrast bg-hig-err + text-hig-ink-primary at {src_file}:{lineno}"

    @pytest.mark.asyncio
    async def test_item10_fail_open_role_pit_bypass_closed_and_pit_config_injection_blocked(
        self, tmp_path: Path
    ) -> None:
        # 1. Unpaired Cart Hub (pairing_token==""): non-loopback ?role=pit MUST be denied (403).
        cart_cfg = _offline_cart_config(tmp_path, pairing_token="")
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        try:
            _, q1_m, _ = _seed_bundle_with_wpilog(cart_ctrl.store, match_number=1, display_name="Q1")
            _, uns_m, uns_e = _seed_bundle_with_wpilog(
                cart_ctrl.store,
                event_code="_UNSORTED",
                match_type=None,
                match_number=None,
                display_name="UNSORTED_SECRET",
                event_dir="_UNSORTED",
                match_dir="RUN_SECRET",
                bundle_kind="unsorted",
                drive_approval="local_only",
            )
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            ota_log = cart_cfg.data_root_dir / "logs" / "ota-update-cart.log"
            ota_log.parent.mkdir(parents=True, exist_ok=True)
            ota_log.write_text("SECRET_OTA_DIAG_LINE\n", encoding="utf-8")
            cart_ctrl.state.update_state = "error"

            remote_transport = httpx.ASGITransport(app=cart_app, client=REMOTE_CLIENT)
            async with httpx.AsyncClient(transport=remote_transport, base_url="http://cart-hub") as remote:
                assert (await remote.get("/api/config", params={"role": "pit"})).status_code == 403
                assert (await remote.get("/api/edits", params={"role": "pit"})).status_code == 403
                assert (await remote.get("/api/bundles", params={"include_unsorted": "true"})).status_code == 403
                assert (await remote.get(f"/api/bundles/{uns_m.bundle_id}")).status_code == 403
                assert (
                    await remote.get(f"/api/bundles/{uns_m.bundle_id}/files/{uns_e.relative_path}")
                ).status_code == 403
                ver_remote = await remote.get("/api/version")
                assert ver_remote.status_code == 200
                assert ver_remote.json()["update_log_tail"] == [], (
                    "Remote unpaired GET /api/version must NOT leak update_log_tail"
                )
                ver_remote_pit = await remote.get("/api/version", params={"role": "pit"})
                if ver_remote_pit.status_code == 200:
                    assert ver_remote_pit.json()["update_log_tail"] == []
                else:
                    assert ver_remote_pit.status_code == 403

            # 2. Manifest membership blocks manifest.json and .part downloads even on loopback.
            local_transport = httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT)
            async with httpx.AsyncClient(transport=local_transport, base_url="http://cart-hub") as local:
                assert (
                    await local.get(f"/api/bundles/{q1_m.bundle_id}/files/manifest.json")
                ).status_code == 404
                q1_dir = cart_ctrl.store.bundle_path(q1_m.event_dir, q1_m.match_dir)
                (q1_dir / "robot" / ".secret.part").write_bytes(b"partial")
                assert (
                    await local.get(f"/api/bundles/{q1_m.bundle_id}/files/robot/.secret.part")
                ).status_code == 404
                ver_local = await local.get("/api/version")
                assert ver_local.status_code == 200
                assert "SECRET_OTA_DIAG_LINE" in ver_local.json()["update_log_tail"]
        finally:
            await cart_ctrl.ledger.close()

        # 3. Pit require_local_pit + PUT /api/config validation against injection/UNC/SSRF.
        pit_cfg = _offline_pit_config(tmp_path, allowed_cart_hosts=["10.1.18.250"])
        pit_app = create_pit_app(pit_cfg, start_workers=False)
        with TestClient(pit_app, client=REMOTE_CLIENT) as remote_pit:
            assert remote_pit.put("/api/config", json={"rclone_enabled": False}).status_code == 403

        with TestClient(pit_app, client=LOOPBACK_CLIENT) as local_pit:
            for bad_cfg in (
                {"advantagescope_exe": r"\\attacker\share\AdvantageScope.exe"},
                {"advantagescope_exe": "/bin/sh"},
                {"rclone_remote": "--config=/etc/passwd:"},
                {"rclone_remote": "local:/tmp/pwn"},
                {"rclone_remote": "missing-colon"},
                {"rclone_root_folder": "../escape"},
                {"cart_hub_url": "http://169.254.169.254:8080"},
            ):
                resp = local_pit.put("/api/config", json=bad_cfg)
                assert resp.status_code in (400, 403, 422), (
                    f"Expected rejection for {bad_cfg}, got {resp.status_code}"
                )


# ===========================================================================
# TIER 3 — CROSS-FEATURE COMBINATIONS (Multi-Subsystem E2E Workflows)
# ===========================================================================


class TestTier3CrossFeatureCombinations:
    """Multi-subsystem pairwise & end-to-end workflows across Cart, Pit, Shuttle, Drive, Tools & OTA."""

    @pytest.mark.asyncio
    async def test_combo01_pit_cart_challenge_response_pairing_across_all_routes(
        self, tmp_path: Path
    ) -> None:
        token = "mars-combo-pair-token-118"
        cart_cfg = _offline_cart_config(tmp_path, pairing_token=token)
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()

        pit_cfg = _offline_pit_config(
            tmp_path,
            pairing_token=token,
            allowed_cart_hosts=["cart-hub"],
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()
        try:
            _, q1_m, q1_e = _seed_bundle_with_wpilog(cart_ctrl.store, match_number=1, display_name="Q1")
            await cart_ctrl.state.set_active_event("Manor", source="cart")
            pit_ctrl.updater.latest = ReleaseMetadata(version="9.9.0", tag="v9.9.0")
            # Seed a Pit-originated edit op so POST /api/edits is genuinely exercised under pairing (Item 7 + 10).
            pit_edit = BundleEditOp(
                op_id="op-pit-combo01-approve",
                origin="pit",
                op_type="set_drive_approval",
                src_bundle_id=q1_m.bundle_id,
                drive_approval="approved",
            )
            await pit_ctrl.ledger.record_edit(pit_edit)

            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            seen_raw_token_headers: list[str] = []
            seen_statuses: list[tuple[str, str, int]] = []

            async def _audit_request(request: httpx.Request) -> None:
                if "x-team118-pair-token" in {k.lower() for k in request.headers}:
                    seen_raw_token_headers.append(f"{request.method} {request.url.path}")

            async def _audit_response(response: httpx.Response) -> None:
                seen_statuses.append(
                    (response.request.method, response.request.url.path, response.status_code)
                )

            transport = httpx.ASGITransport(app=cart_app, client=REMOTE_CLIENT)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://cart-hub",
                event_hooks={"request": [_audit_request], "response": [_audit_response]},
            ) as cart_api:
                pulled = await pit_ctrl.sync_engine.sync_from_cart_http(
                    "http://cart-hub", http_client=cart_api
                )
                sync_statuses = list(seen_statuses)  # Snapshot before intentional 403 replay & 404 checks below!

                assert pulled == 1
                assert seen_raw_token_headers == [], (
                    f"Raw X-Team118-Pair-Token must NEVER be transmitted: {seen_raw_token_headers}"
                )
                forbidden_hits = [item for item in sync_statuses if item[2] == 403]
                assert forbidden_hits == [], (
                    f"No Pit->Cart route may fail with HTTP 403 during paired sync: {forbidden_hits}"
                )
                seen_method_paths = {(m, p) for m, p, _ in sync_statuses}
                for expected_req in (
                    ("GET", "/api/pairing/nonce"),
                    ("GET", "/api/edits"),
                    ("POST", "/api/edits"),
                    ("POST", "/api/event"),
                    ("GET", "/api/bundles"),
                    ("GET", f"/api/bundles/{q1_m.bundle_id}/files/{q1_e.relative_path}"),
                    ("POST", f"/api/bundles/{q1_m.bundle_id}/ack-pit-sync"),
                    ("GET", "/api/version"),
                    ("GET", "/api/config"),
                    ("POST", "/api/update/notify"),
                ):
                    assert expected_req in seen_method_paths, (
                        f"Expected paired Pit->Cart call {expected_req}; saw {sorted(seen_method_paths)}"
                    )

                # Verify post-conditions proving every swallowed-error route succeeded on Cart Hub.
                assert pit_ctrl.store.get_bundle(q1_m.bundle_id) is not None
                assert await cart_ctrl.ledger.has_edit(pit_edit.op_id)
                assert cart_ctrl.state.active_event.source == "pit"
                cart_q1 = cart_ctrl.store.get_bundle(q1_m.bundle_id)
                assert cart_q1 is not None and cart_q1[1].sync_state.pit_pc == "complete"
                assert pit_ctrl.updater.cart_config is not None
                assert cart_ctrl.state.update_available_version == "9.9.0"

                # Verify single-use nonce replay is rejected across Pit->Cart routes.
                from frc_match_core.http_security import compute_pit_request_signature

                nonce = (await cart_api.get("/api/pairing/nonce")).json()["nonce"]
                sig = compute_pit_request_signature(
                    token, nonce, "GET", "/api/config", query="role=pit"
                )
                hdrs = {"X-Team118-Pair-Nonce": nonce, "X-Team118-Pair-Signature": sig}
                first = await cart_api.get("/api/config", params={"role": "pit"}, headers=hdrs)
                assert first.status_code == 200
                replay = await cart_api.get("/api/config", params={"role": "pit"}, headers=hdrs)
                assert replay.status_code == 403, "Replaying a used pairing nonce must fail with 403"

                # Even with a fresh signed Pit request, manifest.json download must return 404.
                nonce2 = (await cart_api.get("/api/pairing/nonce")).json()["nonce"]
                m_path = f"/api/bundles/{q1_m.bundle_id}/files/manifest.json"
                sig2 = compute_pit_request_signature(token, nonce2, "GET", m_path, query="role=pit")
                m_res = await cart_api.get(
                    m_path,
                    params={"role": "pit"},
                    headers={"X-Team118-Pair-Nonce": nonce2, "X-Team118-Pair-Signature": sig2},
                )
                assert m_res.status_code == 404
        finally:
            await cart_ctrl.ledger.close()
            await pit_ctrl.ledger.close()

    def test_combo02_pit_settings_event_case_preservation_and_restart_roundtrip(
        self, tmp_path: Path
    ) -> None:
        cfg_path = tmp_path / "pit-config.yaml"
        cfg1 = _offline_pit_config(tmp_path, active_event_code="TXHOU", rclone_enabled=True)

        app1 = create_pit_app(cfg1, config_path=cfg_path, start_workers=False)
        with TestClient(app1, client=LOOPBACK_CLIENT) as client1:
            r_put = client1.put(
                "/api/config",
                json={
                    "active_event_code": "Manor",
                    "rclone_root_folder": "FRC_2026_Manor",
                    "rclone_enabled": False,
                },
            )
            assert r_put.status_code == 200, r_put.text
            assert r_put.json()["active_event_code"] == "Manor"
            ev_now = client1.get("/api/event").json()
            assert ev_now["event_code"] == "Manor"

        active_event_file = Path(cfg1.data_dir) / "active_event.json"
        assert active_event_file.is_file()
        assert json.loads(active_event_file.read_text(encoding="utf-8"))["event_code"] == "Manor"

        # Restart Pit Agent from persisted config_path.
        cfg2 = load_pit_config(cfg_path)
        app2 = create_pit_app(cfg2, config_path=cfg_path, start_workers=False)
        with TestClient(app2, client=LOOPBACK_CLIENT) as client2:
            c2 = client2.get("/api/config").json()
            assert c2["active_event_code"] == "Manor"
            assert c2["rclone_root_folder"] == "FRC_2026_Manor"
            assert c2["rclone_enabled"] is False
            assert client2.get("/api/event").json()["event_code"] == "Manor"

    @pytest.mark.asyncio
    async def test_combo03_test_run_unsorted_edit_sync_delete_recreate_shuttle_and_drive_purge(
        self, tmp_path: Path
    ) -> None:
        mock_drive = tmp_path / "mock_drive"
        shuttle_dir = tmp_path / "shuttle"
        _init_shuttle_dir(shuttle_dir)

        cart_cfg = _offline_cart_config(tmp_path, shuttle_mount_paths=[str(shuttle_dir)])
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()

        pit_cfg = _offline_pit_config(
            tmp_path,
            rclone_enabled=True,
            rclone_remote=f"local:{mock_drive}",
            rclone_root_folder="FRC_Combo",
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()
        try:
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)

            await cart_ctrl.state.set_active_event("Manor", source="pit")

            # 1. Stage a file + rescue a recent match file into a Test Run via /api/staging/assign.
            _, q29_m, q29_e = _seed_bundle_with_wpilog(cart_ctrl.store, match_number=29, display_name="Q29")
            staging_dir, _ = cart_ctrl.state.ensure_staging_bundle()
            staged_rel = "robot/staged_test.wpilog"
            staged_file = staging_dir / staged_rel
            staged_file.parent.mkdir(parents=True, exist_ok=True)
            staged_bytes = b"WPILOG\x00\x01\x00\x00\x00\x00" + b"S" * 1024
            staged_file.write_bytes(staged_bytes)
            cart_ctrl.store.record_file(
                staging_dir,
                BundleFileEntry(
                    relative_path=staged_rel,
                    category="robot_log",
                    source_device="roborio",
                    original_filename="staged_test.wpilog",
                    size_bytes=len(staged_bytes),
                    sha256=hashlib.sha256(staged_bytes).hexdigest(),
                ),
            )

            cart_transport = httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT)
            pit_transport = httpx.ASGITransport(app=pit_app, client=LOOPBACK_CLIENT)
            async with (
                httpx.AsyncClient(transport=cart_transport, base_url="http://cart-hub") as cart_api,
                httpx.AsyncClient(transport=pit_transport, base_url="http://127.0.0.1:8090") as pit_api,
            ):
                assign_res = await cart_api.post(
                    "/api/staging/assign",
                    json={
                        "relative_paths": [staged_rel],
                        "target_mode": "test",
                        "also_move_recent_from_bundle_id": q29_m.bundle_id,
                        "also_move_recent_paths": [q29_e.relative_path],
                    },
                )
                assert assign_res.status_code == 200, assign_res.text
                test_bundle = assign_res.json()
                assert test_bundle["bundle_kind"] == "test"
                assert test_bundle["event_dir"] == "2026_Manor"
                assert test_bundle["match_dir"].startswith("Test_")

                # Rescued file edit op must include file_sha256 and safe target_match_dir (no ':').
                cart_edits = await cart_ctrl.ledger.list_edits()
                move_ops = [op for op in cart_edits if op.op_type == "move_file"]
                assert move_ops
                assert move_ops[-1].file_sha256 == q29_e.sha256
                assert move_ops[-1].target_match_dir and ":" not in move_ops[-1].target_match_dir

                # 2. Seed Q30 on Cart -> mirror to Shuttle -> sync to Pit -> upload to Drive.
                _, q30_m, q30_e = _seed_bundle_with_wpilog(
                    cart_ctrl.store, match_number=30, display_name="Q30"
                )
                await cart_ctrl.shuttle_worker.mirror_once()
                await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)
                await pit_ctrl.cloud_uploader.drain_queue()

                drive_root = mock_drive / "FRC_Combo"
                assert (drive_root / "2026_Manor" / "Q30" / "robot" / q30_e.original_filename).is_file()
                assert not (drive_root / "2026_Manor" / test_bundle["match_dir"]).exists(), (
                    "local_only Test Run must NOT upload to Drive"
                )

                # 3. Move last file out of Q30 on Pit -> Q31 -> Drive purges Q30 (no ghost manifest.json!).
                mv_res = await pit_api.post(
                    f"/api/matches/{q30_m.bundle_id}/move-file",
                    json={
                        "relative_path": q30_e.relative_path,
                        "match_label": "Q31",
                        "event_code": "Manor",
                    },
                )
                assert mv_res.status_code == 200, mv_res.text
                await pit_ctrl.cloud_uploader.drain_queue()
                assert not (drive_root / "2026_Manor" / "Q30" / "manifest.json").exists(), (
                    "Moving last file out of bundle must purge ghost manifest.json on Drive"
                )
                assert (drive_root / "2026_Manor" / "Q31" / "robot" / q30_e.original_filename).is_file()

                # 4. Delete & recreate Q31 on Cart -> Shuttle non-thrash + Pit non-blackhole re-sync.
                _, q31_old, _ = _seed_bundle_with_wpilog(
                    cart_ctrl.store, match_number=31, display_name="Q31", filename="old_q31.wpilog"
                )
                del_res = await cart_api.delete(f"/api/bundles/{q31_old.bundle_id}")
                assert del_res.status_code == 200

                # Recreate Q31 with newer timestamp + fresh content.
                await asyncio.sleep(0.02)
                _seed_bundle_with_wpilog(
                    cart_ctrl.store,
                    match_number=31,
                    display_name="Q31",
                    filename="recreated_q31.wpilog",
                    content=b"WPILOG\x00\x01\x00\x00\x00\x00" + b"R" * 2048,
                )
                # Mirror twice: recreated bundle must survive and NOT be deleted+recopied every pass.
                first_copied = await cart_ctrl.shuttle_worker.mirror_once()
                assert first_copied >= 1
                second_copied = await cart_ctrl.shuttle_worker.mirror_once()
                assert second_copied == 0, "ShuttleMirrorWorker must not thrash recreated bundles"
                assert (shuttle_dir / "2026_Manor" / "Q31" / "robot" / "recreated_q31.wpilog").is_file()

                # Pit syncs the recreated Q31 (not blackholed by prior delete_bundle edit!).
                await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)
                pit_q31 = pit_ctrl.store.get_bundle("2026_Manor_Q31")
                assert pit_q31 is not None
                assert any(f.original_filename == "recreated_q31.wpilog" for f in pit_q31[1].files)
        finally:
            await cart_ctrl.ledger.close()
            await pit_ctrl.ledger.close()

    @pytest.mark.asyncio
    async def test_combo04_ds_upload_staging_vs_active_match_with_ds_pusher_and_debrief_client(
        self, tmp_path: Path
    ) -> None:
        async def _dummy_transcode(_src: Path, part_dest: Path) -> bool:
            part_dest.write_bytes(b"FAKE_H264_MP4_DATA" * 16)
            return True

        cart_cfg = _offline_cart_config(tmp_path, ffmpeg_enabled=True)
        cart_ctrl = CartHubController(cart_cfg, transcode_executor=_dummy_transcode)
        await cart_ctrl.initialize()
        try:
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            ds_dir = tmp_path / "ds_logs"
            ds_dir.mkdir()
            debrief_dir = tmp_path / "debrief_archive"

            pusher = DsLogPusher(cart_url="http://cart-hub", log_dir=ds_dir, poll_interval=10.0)
            debrief = DebriefSyncClient(
                device_id="debrief-combo",
                label="Debrief Combo",
                cart_url="http://cart-hub",
                archive_root=debrief_dir,
                poll_interval=10.0,
            )

            transport = httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT)
            async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
                # 1. Active Match UNSET: DsLogPusher waits 2 stability polls, then uploads to _STAGING_INBOX.
                f1 = ds_dir / "2026_04_01_14_00_00.dslog"
                f1.write_bytes(b"DSLOG_MATCH_1" * 16)
                assert await pusher.sync_once(http_client=api) == 0, "First poll must wait for size/mtime stability"
                assert await pusher.sync_once(http_client=api) == 1, "Second stable poll must upload .dslog"
                staged = cart_ctrl.store.get_bundle(STAGING_BUNDLE_ID)
                assert staged is not None and any(e.original_filename == f1.name for e in staged[1].files)

                # 2. Park staged & set Active Match Q50 -> next stable .dslog lands directly in 2026_Manor_Q50.
                assert (await api.post("/api/staging/park-remaining")).status_code == 200
                assert (
                    await api.post("/api/session/match", json={"match_label": "Q50", "event_code": "Manor"})
                ).status_code == 200
                f2 = ds_dir / "2026_04_01_14_10_00.dslog"
                f2.write_bytes(b"DSLOG_MATCH_2" * 16)
                assert await pusher.sync_once(http_client=api) == 0
                assert await pusher.sync_once(http_client=api) == 1
                q50 = cart_ctrl.store.get_bundle("2026_Manor_Q50")
                assert q50 is not None and any(e.original_filename == f2.name for e in q50[1].files)

                # 3. DebriefSyncClient keeps in-progress .avi while transcoding until .mp4 lands, then prunes on empty.
                q50_dir, _ = q50
                avi_rel = "limelight/ll-front/rewind_20260401_141000.avi"
                avi_path = q50_dir / avi_rel
                avi_path.parent.mkdir(parents=True, exist_ok=True)
                avi_bytes = b"RIFF_AVI_TEST_DATA" * 32
                avi_path.write_bytes(avi_bytes)
                cart_ctrl.store.record_file(
                    q50_dir,
                    BundleFileEntry(
                        relative_path=avi_rel,
                        category="limelight_video",
                        source_device="limelight:ll-front",
                        original_filename="rewind_20260401_141000.avi",
                        size_bytes=len(avi_bytes),
                        sha256=hashlib.sha256(avi_bytes).hexdigest(),
                    ),
                )
                assert await debrief.sync_once(http_client=api) >= 1
                local_avi = debrief_dir / "2026_Manor" / "Q50" / avi_rel
                assert local_avi.is_file()

                # Enqueue transcode via public HTTP API (start_workers=False keeps job queued so header advertises Q50).
                tc_res = await api.post(
                    "/api/bundles/2026_Manor_Q50/transcode",
                    json={"relative_path": avi_rel},
                )
                assert tc_res.status_code == 202, tc_res.text
                assert tc_res.json().get("queued") is True

                bundles_hdr_res = await api.get("/api/bundles", params={"role": "debrief"})
                assert bundles_hdr_res.status_code == 200
                pending_hdr = bundles_hdr_res.headers.get("x-cart-transcode-pending-bundles", "")
                assert "2026_Manor_Q50" in pending_hdr, (
                    f"Expected 2026_Manor_Q50 in X-Cart-Transcode-Pending-Bundles, got {pending_hdr!r}"
                )

                await debrief.sync_once(http_client=api)
                assert local_avi.is_file(), "Debrief client must retain local .avi until converted .mp4 lands"

                # Complete queued transcode -> .mp4 lands on Cart and syncs to Debrief cleanly.
                assert await cart_ctrl.transcode_worker.drain_once() == 1
                await debrief.sync_once(http_client=api)
                local_mp4 = debrief_dir / "2026_Manor" / "Q50" / "limelight" / "ll-front" / "rewind_20260401_141000.mp4"
                assert local_mp4.is_file()

                # Delete all bundles on Cart -> manifests == [] -> Debrief client must prune stale local archive.
                for b in list(cart_ctrl.store.list_bundles()):
                    cart_ctrl.store.delete_bundle(b.bundle_id)
                await debrief.sync_once(http_client=api)
                assert debrief.store.list_bundles() == [], "Debrief client must prune local bundles when Cart is empty"
        finally:
            await cart_ctrl.ledger.close()

    @pytest.mark.asyncio
    async def test_combo05_limelight_probe_gate_and_pit_shuttle_bom_idempotency_and_error_recovery(
        self, tmp_path: Path
    ) -> None:
        # 1. End-to-end Cart Limelight probe gate -> UTF-8 BOM Shuttle mirror -> Pit Shuttle BOM ingest,
        # unchanged .frc-event.json rewrite skip, and try/finally reset + per-file error isolation.
        rio_logs = tmp_path / "rio_logs_combo05"
        rio_logs.mkdir()
        build_synthetic_wpilog(
            rio_logs / "FRC_20260401_140000_TXMAN_Q40.wpilog",
            enabled_segments=[(2.0, 20.0, True)],
            total_duration_s=25.0,
            fms_attached=True,
        )
        ll_dir = tmp_path / "ll_recordings_combo05"
        seed_sample_recordings(ll_dir, clip_name="rewind_20260401_140000")

        shuttle_dir = tmp_path / "shuttle_bom"
        _init_shuttle_dir(shuttle_dir, with_bom=True)

        cart_ctrl: CartHubController | None = None
        pit_ctrl: PitAgentController | None = None
        async with (
            MockRoboRioServer(logs_dir=rio_logs) as rio_srv,
            MockLimelightServer(recordings_dir=ll_dir) as ll_srv,
        ):
            cart_cfg = _offline_cart_config(
                tmp_path,
                roborio_host=rio_srv.host,
                roborio_port=rio_srv.port,
                min_log_size_bytes=0,
                limelights=[LimelightConfig(name="ll-front", host=ll_srv.host, port=ll_srv.port)],
                limelight_flush_poll_interval=0.01,
                limelight_flush_max_wait=0.5,
                shuttle_mount_paths=[str(shuttle_dir)],
            )
            cart_ctrl = CartHubController(cart_cfg)
            await cart_ctrl.initialize()
            pit_cfg = _offline_pit_config(tmp_path)
            pit_ctrl = PitAgentController(pit_cfg)
            await pit_ctrl.initialize()
            try:
                await cart_ctrl.state.set_active_event("Manor", source="pit")
                await cart_ctrl.state.set_manual_match(
                    event_code="Manor", match_type="Q", match_number=40
                )

                assert await cart_ctrl.robot_worker.sync_once() == 1
                status_before_ll = await cart_ctrl.state.build_live_status()
                assert status_before_ll.robot_safe_to_power_off is False, (
                    "robot_safe_to_power_off must stay False until enabled Limelight completes post-connect probe"
                )

                await cart_ctrl.limelight_worker.sync_once()
                status_after_ll = await cart_ctrl.state.build_live_status()
                assert status_after_ll.robot_safe_to_power_off is True

                mirrored = await cart_ctrl.shuttle_worker.mirror_once()
                assert mirrored >= 1

                # Pit Shuttle BOM marker ingest pulls 2026_Manor_Q40, then skips unchanged .frc-event.json rewrite.
                pulled1 = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
                assert pulled1 >= 1
                assert pit_ctrl.store.get_bundle("2026_Manor_Q40") is not None
                ev_file = shuttle_dir / ".frc-event.json"
                assert ev_file.is_file()
                mtime_before = ev_file.stat().st_mtime_ns
                time.sleep(0.02)

                pulled2 = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
                assert pulled2 == 0
                assert ev_file.stat().st_mtime_ns == mtime_before, (
                    "sync_from_shuttle_dir must skip rewriting unchanged .frc-event.json"
                )

                # Inject a broken bundle (corrupted sha256 mismatch) alongside a healthy bundle Q42.
                shuttle_store = BundleStore(shuttle_dir)
                bad_dir, _, bad_e = _seed_bundle_with_wpilog(
                    shuttle_store, match_number=41, display_name="Q41", filename="corrupt.wpilog"
                )
                (bad_dir / bad_e.relative_path).write_bytes(b"TAMPERED_BYTES_SHA_MISMATCH")
                _, healthy_m, _ = _seed_bundle_with_wpilog(
                    shuttle_store, match_number=42, display_name="Q42", filename="healthy.wpilog"
                )

                await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
                assert pit_ctrl.status.shuttle_syncing is False, (
                    "shuttle_syncing MUST reset to False in finally even on copy error"
                )
                assert pit_ctrl.store.get_bundle(healthy_m.bundle_id) is not None, (
                    "Per-file shuttle copy error must not prevent subsequent healthy bundles from syncing"
                )
            finally:
                if cart_ctrl is not None:
                    await cart_ctrl.ledger.close()
                if pit_ctrl is not None:
                    await pit_ctrl.ledger.close()

    @pytest.mark.asyncio
    async def test_combo06_ota_overrides_persistence_strict_cart_apply_and_apply_all_contract(
        self, tmp_path: Path
    ) -> None:
        pit_install = tmp_path / "pit_install"
        cart_install = tmp_path / "cart_install"
        _seed_managed_install(pit_install, "1.0.0")
        _seed_managed_install(cart_install, "1.0.0")

        priv_b64, pub_b64 = _make_ed25519_keypair()
        pkg_zip, pkg_sha = _make_release_zip(tmp_path / "team118-mars-1.2.0.zip", "1.2.0")
        pkg_sig = sign_release_digest("1.2.0", pkg_sha, priv_b64)

        cart_deploys: list[dict[str, Any]] = []
        pit_deploys: list[dict[str, Any]] = []

        def _fake_cart_deploy(**kwargs: Any) -> Path:
            cart_deploys.append(kwargs)
            return tmp_path / "cart-ota.log"

        def _fake_pit_deploy(**kwargs: Any) -> Path:
            pit_deploys.append(kwargs)
            return tmp_path / "pit-ota.log"

        async def _fake_fetch() -> ReleaseMetadata:
            return ReleaseMetadata(
                version="1.2.0",
                tag="v1.2.0",
                asset_name=pkg_zip.name,
                sha256=pkg_sha,
                signature=pkg_sig,
            )

        async def _fake_download(_rel: ReleaseMetadata) -> tuple[Path, str]:
            return pkg_zip, pkg_sha

        cart_cfg = _offline_cart_config(
            tmp_path,
            install_root=str(cart_install),
            release_signing_public_key=pub_b64,
        )
        cart_ctrl = CartHubController(cart_cfg, deploy_executor=_fake_cart_deploy)
        await cart_ctrl.initialize()

        pit_cfg = _offline_pit_config(
            tmp_path,
            install_root=str(pit_install),
            update_check_enabled=True,
            release_signing_public_key=pub_b64,
        )
        pit_ctrl = PitAgentController(
            pit_cfg,
            release_fetcher=_fake_fetch,
            package_downloader=_fake_download,
            deploy_executor=_fake_pit_deploy,
        )
        await pit_ctrl.initialize()
        try:
            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)

            cart_transport = httpx.ASGITransport(app=cart_app, client=LOOPBACK_CLIENT)
            pit_transport = httpx.ASGITransport(app=pit_app, client=LOOPBACK_CLIENT)
            async with (
                httpx.AsyncClient(transport=cart_transport, base_url="http://cart-hub") as cart_api,
                httpx.AsyncClient(transport=pit_transport, base_url="http://127.0.0.1:8090") as pit_api,
            ):
                # 1. Pit discovers release, saves valid Cart overrides (persisted to disk), and notifies Cart.
                await pit_ctrl.updater.check_for_updates()
                ov_res = await pit_api.post(
                    "/api/updates/cart-config-overrides",
                    json={"overrides": {"auto_pull_non_fms_logs": True, "media_recency_minutes": 45}},
                )
                assert ov_res.status_code == 200
                overrides_file = pit_cfg.data_root_dir / "updates" / "cart-config-overrides.json"
                assert overrides_file.is_file()

                await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)
                assert pit_ctrl.updater.cart_update_available is True

                # 2. Isolated Pit controller tests POST /api/updates/apply-all while Cart hasn't confirmed ->
                #    must report awaiting_cart_confirmation without racing Step 3 or leaking a background task.
                pit_cfg_apply = _offline_pit_config(
                    tmp_path,
                    archive_subdir="pit_archive_apply_all",
                    data_subdir="pit_data_apply_all",
                    install_root=str(pit_install),
                    update_check_enabled=True,
                    release_signing_public_key=pub_b64,
                )
                pit_ctrl_apply = PitAgentController(
                    pit_cfg_apply,
                    release_fetcher=_fake_fetch,
                    package_downloader=_fake_download,
                    deploy_executor=_fake_pit_deploy,
                )
                await pit_ctrl_apply.initialize()
                spawned_tasks: set[asyncio.Task[Any]] = set()
                try:
                    pit_app_apply = create_pit_app(
                        pit_cfg_apply, start_workers=False, controller=pit_ctrl_apply
                    )
                    await pit_ctrl_apply.updater.check_for_updates()
                    await pit_ctrl_apply.sync_engine.sync_from_cart_http(
                        "http://cart-hub", http_client=cart_api
                    )
                    assert pit_ctrl_apply.updater.cart_update_available is True

                    pit_apply_transport = httpx.ASGITransport(app=pit_app_apply, client=LOOPBACK_CLIENT)
                    async with httpx.AsyncClient(
                        transport=pit_apply_transport, base_url="http://127.0.0.1:8090"
                    ) as pit_api_apply:
                        tasks_before = set(asyncio.all_tasks())
                        apply_all_res = await pit_api_apply.post("/api/updates/apply-all")
                        spawned_tasks = set(asyncio.all_tasks()) - tasks_before
                        assert apply_all_res.status_code == 202, apply_all_res.text
                        apply_all_body = apply_all_res.json()
                        assert (
                            apply_all_body.get("cart", {}).get("status")
                            == "awaiting_cart_confirmation"
                        )
                finally:
                    pit_ctrl_apply.updater.stop()
                    for task in spawned_tasks:
                        task.cancel()
                    if spawned_tasks:
                        await asyncio.gather(*spawned_tasks, return_exceptions=True)
                    await pit_ctrl_apply.ledger.close()

                # 3. Operator confirms on Cart -> primary Pit pushes verified package + overrides -> overrides cleared.
                assert (await cart_api.post("/api/update/request")).status_code == 200
                await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=cart_api)
                assert len(cart_deploys) == 1
                assert cart_deploys[0]["config_overrides"]["auto_pull_non_fms_logs"] is True
                assert cart_deploys[0]["config_overrides"]["media_recency_minutes"] == 45
                assert pit_ctrl.updater.cart_config_overrides == {}
        finally:
            await cart_ctrl.ledger.close()
            await pit_ctrl.ledger.close()

    def test_combo07_release_ci_ps51_platform_and_docs_coherence(self) -> None:
        install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
        cut_release_ps1 = (REPO_ROOT / "tools" / "cut-release.ps1").read_text(encoding="utf-8")
        pit_win_ps1 = (REPO_ROOT / "pit-agent" / "windows" / "install-pit-agent.ps1").read_text(
            encoding="utf-8"
        )
        config_example = (REPO_ROOT / "cart-hub" / "backend" / "config.example.yaml").read_text(
            encoding="utf-8"
        )
        readme_root = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        arch_doc = (REPO_ROOT / "docs" / "02-architecture-and-networking.md").read_text(
            encoding="utf-8"
        )
        stack_doc = (REPO_ROOT / "docs" / "03-tech-stack.md").read_text(encoding="utf-8")
        deploy_doc = (REPO_ROOT / "docs" / "06-testing-and-deployment.md").read_text(
            encoding="utf-8"
        )
        bom_doc = (REPO_ROOT / "docs" / "07-cart-hardware-and-bom.md").read_text(
            encoding="utf-8"
        )
        quick_doc = (REPO_ROOT / "docs" / "08-operator-quick-reference.md").read_text(
            encoding="utf-8"
        )

        # Fail-closed .sha256 & .sig checks in install.ps1 (M3 / Item 16)
        assert re.search(r"if\s*\(\s*\$null\s*-eq\s*\$shaAsset\s*\)", install_ps1)
        assert re.search(r"if\s*\(\s*\$null\s*-eq\s*\$sigAsset\s*\)", install_ps1)
        assert "require_valid_release_signature" in install_ps1

        # cut-release.ps1 checks web-portal & ruff e2e
        assert "web-portal" in cut_release_ps1
        assert re.search(r"ruff\s+check[^\r\n]*\be2e\b", cut_release_ps1)

        # Pit Windows installer cleanups (Item 20)
        assert "--no-deps" not in pit_win_ps1
        assert ".Trim()" in pit_win_ps1
        assert "ffmpeg not found" not in pit_win_ps1
        assert 'TargetPath = "http://' not in pit_win_ps1

        # Ubuntu kiosk & platform scripts (Item 20)
        kiosk_files = list((REPO_ROOT / "cart-hub" / "system").rglob("*"))
        kiosk_joined = "\n".join(
            p.read_text(encoding="utf-8", errors="replace") for p in kiosk_files if p.is_file()
        )
        assert "%U" in kiosk_joined or "SUDO_USER" in kiosk_joined
        kiosk_svc = (
            REPO_ROOT / "cart-hub" / "system" / "systemd" / "carthub-kiosk.service"
        ).read_text(encoding="utf-8")
        backend_svc = (
            REPO_ROOT / "cart-hub" / "system" / "systemd" / "carthub-backend.service"
        ).read_text(encoding="utf-8")
        udev_rules = (
            REPO_ROOT / "cart-hub" / "system" / "udev" / "99-carthub-media.rules"
        ).read_text(encoding="utf-8")
        netplan_yml = (
            REPO_ROOT / "cart-hub" / "system" / "netplan" / "99-team118-carthub.yaml"
        ).read_text(encoding="utf-8")
        ubuntu_sh = (REPO_ROOT / "cart-hub" / "system" / "install-ubuntu.sh").read_text(
            encoding="utf-8"
        )
        assert "/run/user/1000" not in kiosk_svc
        assert "miniconda3" not in backend_svc
        assert "name: en*" not in netplan_yml
        assert "uid=1000,gid=1000" not in udev_rules or re.search(
            r"sed[^\r\n]*99-carthub-media\.rules|CARTHUB_UID", ubuntu_sh
        )

        # Docs & config.example.yaml v1.2+ alignment (Item 20)
        assert "auto_pull_non_fms_logs: true" in config_example
        assert "ctre-logs" in config_example
        assert "auto_pull_hoot_logs" in config_example and "pairing_token" in config_example

        assert "1.1.2" not in readme_root and "1.1.0" not in readme_root
        assert re.search(r"ruff\s+check[^\r\n]*\be2e\b", readme_root)
        assert "cart_state.db" in arch_doc and "pit_state.db" in arch_doc
        assert "No Router/DHCP" not in arch_doc and "No Router/DHCP" not in bom_doc
        assert "ctre-logs" in stack_doc
        assert not re.search(r"(?<!/ds)(?<!/media)/upload\b", stack_doc)
        assert "Remove-Item" in deploy_doc and "Test-Path" in deploy_doc
        assert re.search(r"ruff\s+check[^\r\n]*\be2e\b", deploy_doc)
        assert "stays in the bundle" not in quick_doc
        assert "Tuner X" not in quick_doc
        assert any(
            ".hoot" in line
            and "AdvantageScope" in line
            and "Tuner X" not in line
            and "stays in the bundle" not in line
            for line in quick_doc.splitlines()
        )
