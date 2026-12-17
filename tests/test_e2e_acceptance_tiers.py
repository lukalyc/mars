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

import asyncio
import base64
import concurrent.futures
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import inspect
import json
import os
import platform
import re
import shutil
import subprocess
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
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

        assert "release-manifest.json" in install_ps1
        assert "-Rollback" in install_ps1
        assert "$LASTEXITCODE" in install_ps1
        assert re.search(r"\.\s*repo\b", install_ps1)
        assert re.search(r"try\s*\{.*install\.ps1.*\}\s*catch", update_ps1, re.DOTALL | re.IGNORECASE)
        assert "Administrator" in uninstall_ps1
        assert "Administrator" in kiosk_ps1
        assert "ffmpeg.exe" in prov_cart and "adb.exe" in prov_cart
        assert "(?m)^" in prov_cart and "(?m)^" in prov_pit

    @pytest.mark.asyncio
    async def test_item04_cloud_upload_worker_happy_path_and_queue_hygiene(
        self, tmp_path: Path
    ) -> None:
        cfg = _offline_pit_config(tmp_path, rclone_enabled=True, rclone_remote="team118-gdrive:")
        store = BundleStore(cfg.archive_path)
        ledger = TransferLedger(cfg.ledger_db_path)
        await ledger.init()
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
            assert not worker._enqueued_keys, "_enqueued_keys must discard completed items"
        finally:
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
        raw = log_path.read_bytes()
        if len(raw) < 60_000:
            log_path.write_bytes(raw + b"\x00" * (60_000 - len(raw)))

        async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
            cart_cfg = _offline_cart_config(
                tmp_path,
                roborio_host=rio_srv.host,
                roborio_port=rio_srv.port,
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

        assert re.search(r"try\s*\{.*reg\s+load.*\}\s*finally\s*\{.*reg\s+unload", kiosk_ps1, re.DOTALL | re.IGNORECASE)
        assert "[GC]::Collect()" in kiosk_ps1
        assert 'ErrorActionPreference = "Continue"' in lan_ps1 or "ErrorActionPreference = 'Continue'" in lan_ps1
        assert "$before.Dhcp" in lan_ps1
        assert "-InstallRoot" in deploy_ps1
        assert "Team118-" in verify_ps1
        assert "10." in diag_ps1

    def test_item09_web_portal_head_logout_portal_manifest_and_ds_view_contracts(self) -> None:
        logs_fn = (REPO_ROOT / "web-portal" / "functions" / "api" / "logs" / "[[path]].ts").read_text(encoding="utf-8")
        media_fn = (REPO_ROOT / "web-portal" / "functions" / "api" / "media" / "[[path]].ts").read_text(encoding="utf-8")
        auth_fn = (REPO_ROOT / "web-portal" / "functions" / "api" / "auth.ts").read_text(encoding="utf-8")
        build_ascope = (REPO_ROOT / "web-portal" / "scripts" / "build-ascope-lite.mjs").read_text(encoding="utf-8")
        portal_app = (REPO_ROOT / "web-portal" / "src" / "App.tsx").read_text(encoding="utf-8")
        ds_view = (REPO_ROOT / "cart-hub" / "frontend" / "src" / "components" / "DriverStationView.tsx").read_text(encoding="utf-8")

        assert "onRequestHead" in logs_fn
        assert "onRequestHead" in media_fn
        assert "onRequestDelete" in auth_fn
        assert "portal-manifest.json" in build_ascope
        assert "portal-manifest.json" in portal_app
        assert "AbortController" in portal_app
        assert "postMessage" in portal_app
        assert "h-dvh" in portal_app
        assert "backdrop-blur" not in portal_app
        assert "will-change" not in portal_app
        assert "h-screen" in ds_view and "select-text" in ds_view
        assert "/api/status" in ds_view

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
        assert cleaned["default_event_code"] == "Manor"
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
        launcher_src = (REPO_ROOT / "pit-agent" / "pit_agent" / "launcher.py").read_text(encoding="utf-8")
        assert "WinDLL(" in launcher_src
        assert "use_last_error=True" in launcher_src
        assert "get_last_error" in launcher_src
        assert "GetUserProfileDirectoryW" in launcher_src
        assert "WTSGetActiveConsoleSessionId" in launcher_src
        assert "wintypes.DWORD" in launcher_src
        assert "CREATE_NEW_CONSOLE" not in launcher_src

    @pytest.mark.asyncio
    async def test_item13_localsystem_rclone_config_and_utf8_sig_shuttle(
        self, tmp_path: Path
    ) -> None:
        winsw_xml = (REPO_ROOT / "deploy" / "winsw" / "Team118-PitAgent.xml").read_text(encoding="utf-8")
        assert "RCLONE_CONFIG" in winsw_xml
        assert r"C:\ProgramData\Team118\rclone.conf" in winsw_xml

        rclone_doc = (REPO_ROOT / "pit-agent" / "windows" / "rclone-shared-drive-setup.md").read_text(encoding="utf-8")
        assert "pit-config.yaml" in rclone_doc

        assert "rclone_config_file" in PitConfig.model_fields, "PitConfig must expose rclone_config_file (Item 13)"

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

        dst_dir, dst_m = store.move_file(
            src_m.bundle_id,
            "limelight/ll-front/clip_01.mp4",
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=22,
            target_display_name="Q22",
        )
        dst_rels = {f.relative_path for f in dst_m.files}
        assert "limelight/ll-front/clip_01.mp4" in dst_rels
        assert "limelight/ll-front/clip_01.avi" in dst_rels
        assert (dst_dir / "limelight" / "ll-front" / "clip_01.avi").is_file()

        # 3. Moving the last file out of _STAGING/INBOX preserves _STAGING/INBOX directory.
        s_dir, s_m, s_entry = _seed_bundle_with_wpilog(
            store,
            event_code="_STAGING",
            match_type=None,
            match_number=None,
            display_name="STAGING",
            event_dir="_STAGING",
            match_dir="INBOX",
            bundle_id=STAGING_BUNDLE_ID,
            bundle_kind="staged",
            filename="staged_last.wpilog",
        )
        store.move_file(
            s_m.bundle_id,
            s_entry.relative_path,
            target_event_code="Manor",
            target_season_year=2026,
            target_match_type="Q",
            target_match_number=23,
            target_display_name="Q23",
        )
        assert s_dir.is_dir(), "_STAGING/INBOX directory must remain persistent when emptied"

    def test_item15_theme_parity_web_portal_spring_and_pit_status_fields(
        self, tmp_path: Path
    ) -> None:
        # Shared theme byte-identity
        for fname in ("index.css", "sky.ts"):
            cart_bytes = (REPO_ROOT / "cart-hub" / "frontend" / "src" / fname).read_bytes()
            pit_bytes = (REPO_ROOT / "pit-agent" / "dashboard" / "src" / fname).read_bytes()
            assert cart_bytes == pit_bytes, f"{fname} must remain byte-identical across Cart and Pit"

        # Web Portal spring 4 ms sub-stepping + dynamic relative clamping
        wp_spring = (REPO_ROOT / "web-portal" / "src" / "motion" / "spring.tsx").read_text(encoding="utf-8")
        assert "0.004" in wp_spring or "4" in wp_spring
        assert "Math.max(" in wp_spring

        # Pit /api/status and /ws/status expose consistent fields including rclone_enabled & rclone_path
        pit_cfg = _offline_pit_config(tmp_path)
        pit_app = create_pit_app(pit_cfg, start_workers=False)
        with TestClient(pit_app, client=LOOPBACK_CLIENT) as client:
            http_status = client.get("/api/status").json()
            assert "rclone_enabled" in http_status
            assert "rclone_path" in http_status
            with client.websocket_connect("/ws/status") as ws:
                ws_status = ws.receive_json()
                assert ws_status["rclone_enabled"] == http_status["rclone_enabled"]
                assert "rclone_path" in ws_status

    def test_item16_ci_release_workflows_and_e2e_harness_contracts(self) -> None:
        ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        rel_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        build_rel = (REPO_ROOT / "deploy" / "build-release.ps1").read_text(encoding="utf-8")
        servers_ts = (REPO_ROOT / "e2e" / "helpers" / "servers.ts").read_text(encoding="utf-8")

        assert "test-lan-policy.ps1" in ci_yml
        assert "playwright" in ci_yml.lower()
        assert "ubuntu-latest" in ci_yml
        assert "bash -n" in ci_yml
        assert "test:api" in ci_yml

        assert "actions/setup-python@v5" in rel_yml
        assert ".build-cache\\python\\python.exe" not in rel_yml
        assert "web-portal" in rel_yml

        for required_asset in (
            "cart-config-migrations.json",
            "wheelhouse",
            "python.exe",
            "index.html",
        ):
            assert required_asset in build_rel

        assert "lryam" not in servers_ts.lower()
        assert "E2E_READY:" in servers_ts

    def test_item17_web_portal_csp_headers_and_strict_patch_script(self) -> None:
        headers = (REPO_ROOT / "web-portal" / "public" / "_headers").read_text(encoding="utf-8")
        for directive in ("default-src", "script-src", "style-src", "img-src", "media-src", "connect-src"):
            assert directive in headers, f"CSP _headers missing {directive}"
        assert "/ascope/*" in headers

        patch_script = (REPO_ROOT / "web-portal" / "scripts" / "patch-ascope-lite.mjs").read_text(encoding="utf-8")
        assert "throw new Error" in patch_script

        if shutil.which("node"):
            # Verify patchLiteMainTs throws on drifted source (uses zero node_modules).
            script_uri = (REPO_ROOT / "web-portal" / "scripts" / "patch-ascope-lite.mjs").as_uri()
            proc = subprocess.run(
                [
                    "node",
                    "--input-type=module",
                    "-e",
                    (
                        f"import {{ patchLiteMainTs }} from '{script_uri}';"
                        "let threw = false;"
                        "try { patchLiteMainTs('// drifted upstream file'); } catch { threw = true; }"
                        "if (!threw) process.exit(1);"
                    ),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert proc.returncode == 0, f"patchLiteMainTs must throw on drifted source: {proc.stderr}"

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
                r2 = await api.post(
                    "/api/ds/upload",
                    files={"file": ("2026_04_01_14_00_00.dslog", payload, "application/octet-stream")},
                )
                assert r2.status_code == 200
                # Deduplicated upload must not increment ds_logs_ingested twice or duplicate manifest files.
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
                if not path.is_file() or "node_modules" in path.parts:
                    continue
                if path.suffix.lower() not in {".py", ".ts", ".ps1", ".md", ".json", ".yaml", ".yml"}:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                assert "lryam" not in text.lower(), f"Hardcoded personal path found in {path}"

        mock_sftp = (REPO_ROOT / "tools" / "mock_roborio_sftp.py").read_text(encoding="utf-8")
        assert "ctre-logs" in mock_sftp

        sandbox_ctl = (REPO_ROOT / "tools" / "sandbox_ctl.py").read_text(encoding="utf-8")
        assert "tba_enabled=False" in sandbox_ctl
        assert "build_synthetic_wpilog" in sandbox_ctl

        for doc_name in ("README.md", "FLIGHT-CREW-DRILL-RUNBOOK.md"):
            doc_text = (REPO_ROOT / "mock-test" / doc_name).read_text(encoding="utf-8")
            assert "/upload" not in doc_text, f"Stale /upload reference remains in mock-test/{doc_name}"

    def test_item20_defaults_platform_scripts_docs_and_no_unapproved_license(self) -> None:
        assert Team118Defaults().cart_robot_ip == "10.1.18.250"
        assert PitConfig().ffmpeg_enabled is False
        assert not (REPO_ROOT / "LICENSE").exists(), "Do not add LICENSE without explicit user sign-off"

        env_yml = (REPO_ROOT / "environment.yml").read_text(encoding="utf-8")
        assert "cryptography" in env_yml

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

            # 2. Pre-upload re-checks skip deleted files AND local_only Test Run bundles.
            attempts_called.clear()
            worker2 = CloudUploadWorker(cfg, store, ledger, PitLiveStatus(), upload_executor=_always_fail)
            del_dir, del_m, del_e = _seed_bundle_with_wpilog(store, match_number=2, display_name="Q2")
            await worker2.enqueue_bundle(del_dir, del_m)
            (del_dir / del_e.relative_path).unlink()  # Delete file after enqueueing.

            test_dir, test_m, test_e = _seed_bundle_with_wpilog(
                store,
                match_type=None,
                match_number=None,
                display_name="Test 04-01 14:30",
                event_dir="2026_Manor",
                match_dir="Test_20260401_143000",
                bundle_kind="test",
                drive_approval="local_only",
                filename="test_run.wpilog",
            )
            await worker2._queue.put(
                _QueuedUpload(
                    priority=10,
                    seq=next(worker2._seq),
                    bundle_id=test_m.bundle_id,
                    event_dir=test_m.event_dir,
                    match_dir=test_m.match_dir,
                    local_path=test_dir / test_e.relative_path,
                    relative_path=test_e.relative_path,
                    sha256=test_e.sha256,
                )
            )
            await worker2.drain_queue()
            assert del_e.original_filename not in attempts_called, "Deleted file must be skipped before upload"
            assert test_e.original_filename not in attempts_called, "local_only bundle must be skipped before upload"
        finally:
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

            # UnsafePathError MUST map to HTTP 400 on Pit (never unhandled 500).
            bad_ev = client.post("/api/event", json={"event_code": "../escape"})
            assert bad_ev.status_code in (400, 422)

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
        ps_files = sorted(REPO_ROOT.rglob("*.ps1"))
        assert ps_files, "Expected PowerShell scripts in repo"
        for ps_path in ps_files:
            if "node_modules" in ps_path.parts:
                continue
            raw = ps_path.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {ps_path}"
            text = raw.decode("utf-8")
            assert "\u2014" not in text, f"Non-ASCII em-dash found in {ps_path}"

        bom_write_re = re.compile(r"(?:Set-Content|Out-File)[^\r\n]*-Encoding\s+['\"]?utf8['\"]?", re.IGNORECASE)
        for rel in (
            "mock-test/init-shuttle-drive.ps1",
            "deploy/collect-diag.ps1",
            "mock-test/export-logs.ps1",
            "shared/frc_match_core/updater.py",
        ):
            content = (REPO_ROOT / rel).read_text(encoding="utf-8")
            assert not bom_write_re.search(content), f"PS 5.1 UTF-8 BOM write found in {rel}"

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
        gdrive_ts = (REPO_ROOT / "web-portal" / "functions" / "api" / "_lib" / "gdrive.ts").read_text(encoding="utf-8")
        # Must reject _-prefixed (_UNSORTED), .-prefixed, and manifest.json segments.
        assert "manifest.json" in gdrive_ts
        assert 'startsWith("_")' in gdrive_ts or "startsWith('_')" in gdrive_ts or "^[_.]" in gdrive_ts
        assert "driverstation/" in gdrive_ts
        # Must batch manifest queries / cache to avoid >23 match Cloudflare subrequest outage.
        assert "in parents" in gdrive_ts
        assert "Cache-Control" in gdrive_ts or "private" in gdrive_ts

        # Run zero-dep web-portal/scripts/test-patch.mjs if node is installed.
        if shutil.which("node"):
            proc = subprocess.run(
                ["node", str(REPO_ROOT / "web-portal" / "scripts" / "test-patch.mjs")],
                cwd=str(REPO_ROOT / "web-portal"),
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert proc.returncode == 0, f"test-patch.mjs failed: {proc.stdout}\n{proc.stderr}"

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

        # Linux eject_volume on a plain non-mount directory must fail cleanly.
        if platform.system() == "Linux":
            plain_dir = tmp_path / "not_a_mount"
            plain_dir.mkdir()
            ok, msg = eject_volume(plain_dir)
            assert ok is False
            assert msg

    def test_item12_session0_0xffffffff_dword_and_no_startfile_in_session0(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        import pit_agent.launcher as launcher_mod

        class _FakeFunc:
            def __init__(self, impl: Any) -> None:
                self._impl = impl
                self.argtypes: Any = None
                self.restype: Any = None

            def __call__(self, *args: Any) -> Any:
                return self._impl(*args)

        class _FakeKernel32:
            def __init__(self) -> None:
                self.WTSGetActiveConsoleSessionId = _FakeFunc(lambda: 0xFFFFFFFF)
                self.GetCurrentProcessId = _FakeFunc(lambda: 1234)
                self.ProcessIdToSessionId = _FakeFunc(self._pid_to_sid)

            @staticmethod
            def _pid_to_sid(_pid: int, sid_ptr: Any) -> int:
                # Session 0 (LocalSystem service)
                sid_ptr._obj.value = 0
                return 1

        class _FakeWtsapi32:
            def __init__(self) -> None:
                self.WTSEnumerateSessionsW = _FakeFunc(lambda *_a: 0)
                self.WTSFreeMemory = _FakeFunc(lambda *_a: None)

        fake_kernel32 = _FakeKernel32()
        fake_wtsapi32 = _FakeWtsapi32()

        def _fake_windll(name: str, use_last_error: bool = False) -> Any:
            assert use_last_error is True, "launcher.py must instantiate WinDLL with use_last_error=True"
            if name.lower().startswith("kernel32"):
                return fake_kernel32
            if name.lower().startswith("wtsapi32"):
                return fake_wtsapi32
            raise AssertionError(f"Unexpected WinDLL lookup: {name}")

        monkeypatch.setattr(launcher_mod.platform, "system", lambda: "Windows")
        monkeypatch.setattr(ctypes, "WinDLL", _fake_windll, raising=False)
        startfile_called: list[str] = []
        monkeypatch.setattr(os, "startfile", lambda p: startfile_called.append(str(p)), raising=False)

        assert launcher_mod._active_interactive_session_id() is None
        assert fake_kernel32.WTSGetActiveConsoleSessionId.restype is wintypes.DWORD

        fake_exe = tmp_path / "AdvantageScope.exe"
        fake_exe.write_bytes(b"MZ")
        fake_log = tmp_path / "match.wpilog"
        fake_log.write_bytes(b"WPILOG")
        launched = launcher_mod.open_wpilog_in_advantagescope(fake_log, configured_exe=str(fake_exe))
        assert launched is False
        assert startfile_called == [], "Must NEVER fall back to os.startfile in Session 0"

    def test_item17_wcag_aa_contrast_zero_low_contrast_red_badges(self) -> None:
        frontend_roots = (
            REPO_ROOT / "cart-hub" / "frontend" / "src",
            REPO_ROOT / "pit-agent" / "dashboard" / "src",
            REPO_ROOT / "web-portal" / "src",
        )
        for root in frontend_roots:
            for src_file in sorted(root.rglob("*.tsx")):
                text = src_file.read_text(encoding="utf-8")
                assert "backdrop-blur" not in text, f"backdrop-blur found in {src_file}"
                for lineno, line in enumerate(text.splitlines(), start=1):
                    assert not ("bg-hig-alert" in line and "text-hig-ink-inverse" in line), (
                        f"Low-contrast bg-hig-alert + text-hig-ink-inverse at {src_file}:{lineno}"
                    )
                    assert not ("bg-hig-err" in line and "text-hig-ink-primary" in line), (
                        f"Low-contrast bg-hig-err + text-hig-ink-primary at {src_file}:{lineno}"
                    )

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

            remote_transport = httpx.ASGITransport(app=cart_app, client=REMOTE_CLIENT)
            async with httpx.AsyncClient(transport=remote_transport, base_url="http://cart-hub") as remote:
                assert (await remote.get("/api/config", params={"role": "pit"})).status_code == 403
                assert (await remote.get("/api/edits", params={"role": "pit"})).status_code == 403
                assert (await remote.get("/api/bundles", params={"include_unsorted": "true"})).status_code == 403
                assert (await remote.get(f"/api/bundles/{uns_m.bundle_id}")).status_code == 403
                assert (
                    await remote.get(f"/api/bundles/{uns_m.bundle_id}/files/{uns_e.relative_path}")
                ).status_code == 403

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
                assert resp.status_code in (400, 422), f"Expected rejection for {bad_cfg}, got {resp.status_code}"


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

            cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
            seen_raw_token_headers: list[str] = []
            seen_paths: list[str] = []

            async def _audit_request(request: httpx.Request) -> None:
                seen_paths.append(request.url.path)
                if "x-team118-pair-token" in {k.lower() for k in request.headers}:
                    seen_raw_token_headers.append(f"{request.method} {request.url.path}")

            transport = httpx.ASGITransport(app=cart_app, client=REMOTE_CLIENT)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://cart-hub",
                event_hooks={"request": [_audit_request]},
            ) as cart_api:
                pulled = await pit_ctrl.sync_engine.sync_from_cart_http(
                    "http://cart-hub", http_client=cart_api
                )
                assert pulled == 1
                assert seen_raw_token_headers == [], (
                    f"Raw X-Team118-Pair-Token must NEVER be transmitted: {seen_raw_token_headers}"
                )
                assert "/api/pairing/nonce" in seen_paths
                assert pit_ctrl.store.get_bundle(q1_m.bundle_id) is not None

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
        cart_cfg = _offline_cart_config(tmp_path)
        cart_ctrl = CartHubController(cart_cfg)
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

                # Simulate transcode in progress (header reports Q50 pending, no .mp4 yet): .avi MUST stay locally!
                cart_ctrl.transcode_worker._queued_keys.add(("2026_Manor_Q50", avi_rel))
                await debrief.sync_once(http_client=api)
                assert local_avi.is_file(), "Debrief client must retain local .avi until converted .mp4 lands"
                cart_ctrl.transcode_worker._queued_keys.clear()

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
        # 1. Pit Shuttle BOM marker + unchanged .frc-event.json skip + try/finally reset on per-file error.
        shuttle_dir = tmp_path / "shuttle_bom"
        _init_shuttle_dir(shuttle_dir, with_bom=True)
        shuttle_store = BundleStore(shuttle_dir)
        _, good_m, good_e = _seed_bundle_with_wpilog(shuttle_store, match_number=40, display_name="Q40")

        pit_cfg = _offline_pit_config(tmp_path)
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()
        try:
            pulled1 = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
            assert pulled1 == 1
            ev_file = shuttle_dir / ".frc-event.json"
            assert ev_file.is_file()
            mtime_before = ev_file.stat().st_mtime_ns
            # Sleep briefly so any unnecessary rewrite would bump mtime_ns.
            time.sleep(0.02)

            pulled2 = await pit_ctrl.sync_engine.sync_from_shuttle_dir(shuttle_dir)
            assert pulled2 == 0
            assert ev_file.stat().st_mtime_ns == mtime_before, (
                "sync_from_shuttle_dir must skip rewriting unchanged .frc-event.json"
            )

            # Inject a broken bundle (corrupted sha256 mismatch) alongside a healthy bundle Q41.
            bad_dir, bad_m, bad_e = _seed_bundle_with_wpilog(
                shuttle_store, match_number=41, display_name="Q41", filename="corrupt.wpilog"
            )
            # Tamper with file bytes on shuttle so StreamingAtomicWriter SHA check raises!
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

                # 2. Pit POST /api/updates/apply-all while Cart hasn't confirmed -> awaiting_cart_confirmation.
                apply_all_res = await pit_api.post("/api/updates/apply-all")
                assert apply_all_res.status_code == 202, apply_all_res.text
                apply_all_body = apply_all_res.json()
                assert apply_all_body.get("cart", {}).get("status") == "awaiting_cart_confirmation"

                # 3. Operator confirms on Cart -> Pit pushes verified package + overrides -> overrides cleared.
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
        # Cross-cutting coherence across Items 3, 8, 13, 16, 17, 19, 20 (zero node_modules dependency).
        install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
        cut_release_ps1 = (REPO_ROOT / "tools" / "cut-release.ps1").read_text(encoding="utf-8")
        pit_win_ps1 = (REPO_ROOT / "pit-agent" / "windows" / "install-pit-agent.ps1").read_text(encoding="utf-8")
        config_example = (REPO_ROOT / "cart-hub" / "backend" / "config.example.yaml").read_text(encoding="utf-8")
        arch_doc = (REPO_ROOT / "docs" / "02-architecture-and-networking.md").read_text(encoding="utf-8")
        stack_doc = (REPO_ROOT / "docs" / "03-tech-stack.md").read_text(encoding="utf-8")
        deploy_doc = (REPO_ROOT / "docs" / "06-testing-and-deployment.md").read_text(encoding="utf-8")
        quick_doc = (REPO_ROOT / "docs" / "08-operator-quick-reference.md").read_text(encoding="utf-8")

        # Fail-closed .sha256 / .sig handling in install.ps1 (Item 16)
        assert ".sha256" in install_ps1 and ".sig" in install_ps1
        # cut-release.ps1 verifies frontend/web-portal builds (Item 19)
        assert "web-portal" in cut_release_ps1
        # Pit Windows installer drops --no-deps and uses .Trim() (Item 20)
        assert "--no-deps" not in pit_win_ps1
        assert ".Trim()" in pit_win_ps1

        # Ubuntu kiosk systemd/script uses dynamic user lookup (%U or SUDO_USER) (Item 20)
        kiosk_files = list((REPO_ROOT / "cart-hub" / "system").rglob("*"))
        kiosk_joined = "\n".join(
            p.read_text(encoding="utf-8", errors="replace") for p in kiosk_files if p.is_file()
        )
        assert "%U" in kiosk_joined or "SUDO_USER" in kiosk_joined

        # Docs & config.example.yaml v1.2+ alignment (Item 20)
        assert "auto_pull_non_fms_logs: true" in config_example
        assert "ctre-logs" in config_example
        assert "cart_state.db" in arch_doc and "pit_state.db" in arch_doc
        assert "ctre-logs" in stack_doc
        assert "/upload" not in stack_doc
        assert "release.yml" in deploy_doc
        assert "AdvantageScope" in quick_doc and ".hoot" in quick_doc
