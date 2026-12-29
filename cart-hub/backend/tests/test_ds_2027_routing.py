"""Tests for PR 2A: DS heartbeat, 2027 DS-anchored routing, snapshot replacement, media guard, and TBD rescue."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from cart_hub.state import STAGING_BUNDLE_ID
from cart_hub.workers.robot_worker import RemoteLogFile, RobotLogAdapter, RobotLogWorker
from frc_match_core import (
    BundleFileEntry,
    build_synthetic_wpilog,
    compute_file_sha256,
)
from frc_match_core.http_security import (
    PAIRING_NONCE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    compute_pit_request_signature,
)
from frc_match_core.models import utc_now
from frc_match_core.storage import DiskSpaceError

LOOPBACK_CLIENT = ("127.0.0.1", 50000)


def _offline_cfg(tmp_path: Path, **overrides: object) -> CartConfig:
    defaults: dict[str, object] = {
        "data_dir": str(tmp_path / "cart_data"),
        "default_event_code": "TXHOU",
        "limelights": [],
        "shuttle_mount_paths": [],
        "scan_system_drives": False,
        "enable_mdns": False,
        "enable_adb_adapter": False,
        "enable_ifuse_adapter": False,
        "enable_mass_storage_adapter": False,
        "ffmpeg_enabled": False,
        "min_log_size_bytes": 0,
    }
    defaults.update(overrides)
    return CartConfig(**defaults)  # type: ignore[arg-type]


def _ds_stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _wpilog_bytes(
    tmp_path: Path,
    name: str,
    *,
    enabled_segments: list[tuple[float, float, bool]] | None = None,
    total_duration_s: float = 150.0,
    fms_attached: bool = True,
    compress_xz: bool = False,
) -> bytes:
    path = build_synthetic_wpilog(
        tmp_path / f"_src_{name}",
        enabled_segments=enabled_segments,
        total_duration_s=total_duration_s,
        fms_attached=fms_attached,
        compress_xz=compress_xz,
    )
    return path.read_bytes()


def _seed_staged_file(
    ctrl: CartHubController,
    *,
    rel_path: str,
    category: str,
    original_filename: str,
    captured_at: datetime | None,
    ingested_at: datetime | None = None,
    sort_reason: str = "No Active Match set",
    fms_match_label: str | None = None,
    content: bytes = b"staged-bytes",
) -> BundleFileEntry:
    sdir, _ = ctrl.state.ensure_staging_bundle()
    dest = sdir / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    entry = BundleFileEntry(
        relative_path=rel_path,
        category=category,  # type: ignore[arg-type]
        source_device="test",
        original_filename=original_filename,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        captured_at=captured_at,
        ingested_at=ingested_at or utc_now(),
        sort_confidence="needs_review",
        sort_reason=sort_reason,
        fms_match_label=fms_match_label,
    )
    ctrl.store.record_file(sdir, entry)
    return entry


@pytest.mark.asyncio
async def test_ds_heartbeat_auth_ttl_expiry_and_robot_power_off_decoupled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_now = [1_000.0]
    monkeypatch.setattr("cart_hub.state.time.monotonic", lambda: fake_now[0])

    token = "ds-secret-118"
    cfg = _offline_cfg(tmp_path, pairing_token=token)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=("10.1.18.5", 51000))
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            # 1) Unsigned heartbeat rejected when pairing_token is configured
            payload = {
                "status": "syncing",
                "pending_files": 3,
                "latest_fms_match": "q42",
                "batch_in_progress": True,
            }
            unauth = await api.post("/api/ds/heartbeat", json=payload)
            assert unauth.status_code == 403

            # 2) Signed heartbeat succeeds; battery % is absent from schema & live status
            import json

            raw_body = json.dumps(payload).encode("utf-8")
            body_sha = hashlib.sha256(raw_body).hexdigest()
            nonce = (await api.get("/api/pairing/nonce")).json()["nonce"]
            sig = compute_pit_request_signature(
                token, nonce, "POST", "/api/ds/heartbeat", "", body_sha, ""
            )
            ok = await api.post(
                "/api/ds/heartbeat",
                content=raw_body,
                headers={
                    "Content-Type": "application/json",
                    PAIRING_NONCE_HEADER: nonce,
                    PAIRING_SIGNATURE_HEADER: sig,
                },
            )
            assert ok.status_code == 200
            body = ok.json()
            assert body["ok"] is True
            assert body["ds_status"] == "syncing"
            assert body["ds_pending_files"] == 3
            assert body["ds_latest_fms_match"] == "Q42"
            assert body["ds_batch_in_progress"] is True
            assert "battery" not in str(body).lower()

            # robot_safe_to_power_off remains 100% decoupled from DS sync status!
            ctrl.state.roborio_state.status = "complete"
            live_online = await ctrl.state.build_live_status()
            assert live_online.ds_connected is True
            assert live_online.ds_status == "syncing"
            assert live_online.ds_pending_files == 3
            assert live_online.ds_batch_in_progress is True
            assert live_online.robot_safe_to_power_off is True

            # 3) Advance past 20s TTL -> heartbeat resets cleanly & _status_expiry_loop helper fires
            fake_now[0] += 25.0
            live_expired = await ctrl.state.build_live_status()
            assert live_expired.ds_connected is False
            assert live_expired.ds_ip is None
            assert live_expired.ds_status == "disconnected"
            assert live_expired.ds_pending_files == 0
            assert live_expired.ds_batch_in_progress is False
            assert live_expired.robot_safe_to_power_off is True

            assert ctrl.state.expire_ds_heartbeat() is True
            assert ctrl.state.ds_status == "disconnected"
            assert ctrl.state.ds_pending_files == 0
            assert ctrl.state.ds_batch_in_progress is False
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_ds_upload_rejects_bad_ext_and_tracks_batch_remaining_header(tmp_path: Path) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            bad = await api.post(
                "/api/ds/upload",
                files={"file": ("notes.txt", b"nope", "application/octet-stream")},
            )
            assert bad.status_code == 400
            for ext in (".wpilog", ".wpilogxz", ".dslog", ".dsevents"):
                assert ext in bad.json()["detail"]

            now = utc_now()
            f1 = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).wpilog"
            raw1 = _wpilog_bytes(tmp_path, f1, enabled_segments=[(1.0, 100.0, False)])
            r1 = await api.post(
                "/api/ds/upload",
                files={"file": (f1, raw1, "application/octet-stream")},
                headers={"X-Team118-Batch-Remaining": "2"},
            )
            assert r1.status_code == 200
            assert ctrl.state.ds_batch_in_progress is True
            assert ctrl.state.ds_pending_files == 2

            # Malformed header is ignored gracefully
            f2 = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).2.wpilog"
            raw2 = _wpilog_bytes(tmp_path, f2, enabled_segments=[(1.0, 20.0, False)])
            r2 = await api.post(
                "/api/ds/upload",
                files={"file": (f2, raw2, "application/octet-stream")},
                headers={"X-Team118-Batch-Remaining": "not-an-int"},
            )
            assert r2.status_code == 200
            assert ctrl.state.ds_batch_in_progress is True
            assert ctrl.state.ds_pending_files == 2

            # Final batch header clears batch_in_progress
            f3 = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).3.wpilogxz"
            raw3 = _wpilog_bytes(
                tmp_path, f3, enabled_segments=[(1.0, 5.0, False)], compress_xz=True
            )
            r3 = await api.post(
                "/api/ds/upload",
                files={"file": (f3, raw3, "application/octet-stream")},
                headers={"X-Team118-Batch-Remaining": "0"},
            )
            assert r3.status_code == 200
            assert ctrl.state.ds_batch_in_progress is False
            assert ctrl.state.ds_pending_files == 0

            health = (await api.get("/api/health")).json()
            assert health["active_match_source"] == "ds_fms"
            assert health["active_match_replay"] == 1
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_case_a_auto_sets_active_match_preserves_pit_event_and_sweeps_only_valid_staged(
    tmp_path: Path,
) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        now = utc_now()
        # Recent plausible staged video waiting for Active Match -> MUST be swept into Q42
        _seed_staged_file(
            ctrl,
            rel_path="video/VID_early.mp4",
            category="field_video",
            original_filename="VID_early.mp4",
            captured_at=now - timedelta(seconds=20),
            ingested_at=now - timedelta(seconds=30),
            sort_reason="No Active Match set",
        )

        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            fname = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).wpilog"
            raw = _wpilog_bytes(tmp_path, fname, enabled_segments=[(1.0, 140.0, False)])
            res = await api.post(
                "/api/ds/upload",
                files={"file": (fname, raw, "application/octet-stream")},
            )
            assert res.status_code == 200
            data = res.json()
            # Pit active_event "Manor" (2026) preserved, NOT overwritten with TXMAN!
            assert data["bundle_id"] == "2026_Manor_Q42"
            assert ctrl.state.active_event.event_code == "Manor"
            assert ctrl.state.active_event.source == "pit"
            assert ctrl.state.session.source == "ds_fms"
            assert ctrl.state.session.replay_number == 1
            assert ctrl.state.session.manual_override is False
            assert ctrl.state.active_match_label == "Q42"
            assert data["file"]["fms_event_code"] == "TXMAN"
            assert data["file"]["fms_match_label"] == "Q42"
            assert data["file"]["fms_replay_number"] == 1
            assert data["file"]["wpilog_was_enabled"] is True

            q42 = ctrl.store.get_bundle("2026_Manor_Q42")
            assert q42 is not None
            assert {f.original_filename for f in q42[1].files} == {fname, "VID_early.mp4"}
            assert ctrl.state.has_unresolved_staged_files() is False
            assert any(
                "Active match set to Q42 from DS FMS" in (a.sort_reason or "")
                for a in ctrl.state.recent_arrivals
            )
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_case_a_safety_gates_refuse_implausible_limelight_stale_and_conflicting_fms(
    tmp_path: Path,
) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            now = utc_now()

            # Gate 1: stale >30m FMS log does NOT auto-set Active Match
            stale_ts = now - timedelta(minutes=45)
            stale_name = f"FIRST_DS_{_ds_stamp(stale_ts)}_FMS_TXMAN_Q_10.wpilog"
            stale_raw = _wpilog_bytes(tmp_path, stale_name, enabled_segments=[(1.0, 90.0, False)])
            r_stale = await api.post(
                "/api/ds/upload",
                files={"file": (stale_name, stale_raw, "application/octet-stream")},
            )
            assert r_stale.status_code == 200
            assert r_stale.json()["bundle_id"] == STAGING_BUNDLE_ID
            assert ctrl.state.active_match_label is None

            # Clear staging; test Gate 2: conflicting FMS Q10 already in staging refuses Q42 auto-set
            # (already Q10 is in staging right now!)
            q42_name = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42.wpilog"
            q42_raw = _wpilog_bytes(tmp_path, q42_name, enabled_segments=[(1.0, 90.0, False)])
            r_conf = await api.post(
                "/api/ds/upload",
                files={"file": (q42_name, q42_raw, "application/octet-stream")},
            )
            assert r_conf.status_code == 200
            assert r_conf.json()["bundle_id"] == STAGING_BUNDLE_ID
            assert ctrl.state.active_match_label is None

            # Clear staging; test Gate 3: implausible <2020 Limelight stays staged, DS does NOT sweep it
            ctrl.store.delete_bundle(STAGING_BUNDLE_ID)
            _seed_staged_file(
                ctrl,
                rel_path="limelight/ll-front/rewind_19700101_000010.avi",
                category="limelight_video",
                original_filename="rewind_19700101_000010.avi",
                captured_at=datetime(1970, 1, 1, 0, 0, 10, tzinfo=timezone.utc),
                ingested_at=now - timedelta(seconds=10),
                sort_reason="No Active Match set",
            )
            q43_name = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_43.wpilog"
            q43_raw = _wpilog_bytes(tmp_path, q43_name, enabled_segments=[(1.0, 90.0, False)])
            r_ll = await api.post(
                "/api/ds/upload",
                files={"file": (q43_name, q43_raw, "application/octet-stream")},
            )
            assert r_ll.status_code == 200
            assert r_ll.json()["bundle_id"] == STAGING_BUNDLE_ID
            assert ctrl.state.active_match_label is None
            staged = ctrl.store.get_bundle(STAGING_BUNDLE_ID)
            assert staged is not None
            assert {f.original_filename for f in staged[1].files} == {
                "rewind_19700101_000010.avi",
                q43_name,
            }
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_case_b_mismatch_stages_and_never_overwrites_active_match(tmp_path: Path) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=41)
        assert ctrl.state.session.source == "manual"

        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            health_before = (await api.get("/api/health")).json()
            assert health_before["active_match_source"] == "manual"
            assert health_before["active_match_replay"] is None

            now = utc_now()
            fname = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).wpilog"
            raw = _wpilog_bytes(tmp_path, fname, enabled_segments=[(1.0, 120.0, False)])
            res = await api.post(
                "/api/ds/upload",
                files={"file": (fname, raw, "application/octet-stream")},
            )
            assert res.status_code == 200
            assert res.json()["bundle_id"] == STAGING_BUNDLE_ID
            assert ctrl.state.active_match_label == "Q41"
            assert ctrl.state.session.source == "manual"
            staged_runs = ctrl.state.list_staged_runs()
            assert len(staged_runs) == 1
            assert staged_runs[0].suggested_match_label == "Q42"
            assert staged_runs[0].replay_number == 1
            assert staged_runs[0].is_mismatch is True
            assert "DS FMS log says Q42, Active Match is Q41" in staged_runs[0].reason
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_matching_replay_rotated_segments_and_snapshot_replacement_bypass_old_ds_guard(
    tmp_path: Path,
) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)
        bdir, _ = ctrl.state.ensure_active_match_bundle()

        # Seed an old (>10m ago) DS log inside Q42
        now = utc_now()
        snap_name = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).wpilog"
        snap_raw = _wpilog_bytes(tmp_path, snap_name, enabled_segments=[(1.0, 10.0, False)])
        snap_dest = bdir / "driverstation" / snap_name
        snap_dest.parent.mkdir(parents=True, exist_ok=True)
        snap_dest.write_bytes(snap_raw)
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=f"driverstation/{snap_name}",
                category="ds_log",
                source_device="ds-127.0.0.1",
                original_filename=snap_name,
                size_bytes=len(snap_raw),
                sha256=hashlib.sha256(snap_raw).hexdigest(),
                ingested_at=now - timedelta(minutes=10),
                fms_match_label="Q42",
                fms_replay_number=1,
            ),
        )

        # Also seed an old (>10m ago) legacy .dslog
        leg_name = "2026_03_29 14_30_00.dslog"
        leg_raw = b"SMALL-DSLOG"
        leg_dest = bdir / "driverstation" / leg_name
        leg_dest.write_bytes(leg_raw)
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=f"driverstation/{leg_name}",
                category="ds_log",
                source_device="ds-127.0.0.1",
                original_filename=leg_name,
                size_bytes=len(leg_raw),
                sha256=hashlib.sha256(leg_raw).hexdigest(),
                ingested_at=now - timedelta(minutes=10),
            ),
        )

        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            # 1) Larger final snapshot replaces .wpilog in-place (bypassing old_ds > 5m)
            final_raw = snap_raw + b"\x00" * 512
            r_snap = await api.post(
                "/api/ds/upload",
                files={"file": (snap_name, final_raw, "application/octet-stream")},
            )
            assert r_snap.status_code == 200
            assert r_snap.json()["bundle_id"] == "2026_Manor_Q42"
            assert snap_dest.read_bytes() == final_raw
            assert r_snap.json()["file"]["size_bytes"] == len(final_raw)

            # 2) Rotated segment .2.wpilog also routes directly to Q42
            seg2_name = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).2.wpilog"
            seg2_raw = _wpilog_bytes(tmp_path, seg2_name, enabled_segments=[(1.0, 20.0, False)])
            r_seg = await api.post(
                "/api/ds/upload",
                files={"file": (seg2_name, seg2_raw, "application/octet-stream")},
            )
            assert r_seg.status_code == 200
            assert r_seg.json()["bundle_id"] == "2026_Manor_Q42"
            assert r_seg.json()["file"]["wpilog_segment"] == 2

            # 3) Legacy .dslog larger final upload replaces in-place (bypassing old_ds > 5m)
            leg_final = b"LARGER-FINAL-DSLOG" * 16
            r_leg = await api.post(
                "/api/ds/upload",
                files={"file": (leg_name, leg_final, "application/octet-stream")},
            )
            assert r_leg.status_code == 200
            assert r_leg.json()["bundle_id"] == "2026_Manor_Q42"
            assert leg_dest.read_bytes() == leg_final

            # 4) Once existing DS logs are >5m old again, a different legacy .dslog is still blocked
            q42_found = ctrl.store.get_bundle("2026_Manor_Q42")
            assert q42_found is not None
            q42_dir, q42_manifest = q42_found
            old_ts = now - timedelta(minutes=10)
            q42_manifest.files = [
                f.model_copy(update={"ingested_at": old_ts}) if f.category == "ds_log" else f
                for f in q42_manifest.files
            ]
            ctrl.store.save_manifest(q42_dir, q42_manifest)
            leg_other = "2026_03_29 14_55_00.dslog"
            r_other = await api.post(
                "/api/ds/upload",
                files={"file": (leg_other, b"OTHER-MATCH", "application/octet-stream")},
            )
            assert r_other.status_code == 200
            assert r_other.json()["bundle_id"] == STAGING_BUNDLE_ID
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_non_fms_zero_disabled_fms_zero_timed_merge_and_corroboration_downgrade(
    tmp_path: Path,
) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            now = utc_now()

            # 1) Non-FMS 0s -> _UNSORTED (no triage modal!)
            idle_name = f"FIRST_DS_{_ds_stamp(now - timedelta(minutes=10))}.wpilog"
            idle_raw = _wpilog_bytes(
                tmp_path, idle_name, enabled_segments=[], total_duration_s=20.0, fms_attached=False
            )
            r_idle = await api.post(
                "/api/ds/upload",
                files={"file": (idle_name, idle_raw, "application/octet-stream")},
            )
            assert r_idle.status_code == 200
            assert r_idle.json()["bundle_id"].startswith("_UNSORTED_")
            assert ctrl.state.has_unresolved_staged_files() is False

            # 2) Corroboration downgrade: _FMS_ filename says Q42, in-log fms_attached=False, 0s -> _UNSORTED!
            fake_fms_name = f"FIRST_DS_{_ds_stamp(now - timedelta(minutes=8))}_FMS_TXMAN_Q_42.wpilog"
            fake_fms_raw = _wpilog_bytes(
                tmp_path,
                fake_fms_name,
                enabled_segments=[],
                total_duration_s=15.0,
                fms_attached=False,
            )
            r_down = await api.post(
                "/api/ds/upload",
                files={"file": (fake_fms_name, fake_fms_raw, "application/octet-stream")},
            )
            assert r_down.status_code == 200
            assert r_down.json()["bundle_id"].startswith("_UNSORTED_")
            assert r_down.json()["file"]["fms_match_label"] is None
            assert r_down.json()["file"]["has_disabled_fms"] is False
            assert ctrl.state.active_match_label is None

            # 3) Enabled TIMED practice run -> creates Test_* (local_only), never changes Active Match
            t_run = now - timedelta(minutes=5)
            timed1 = f"FIRST_DS_{_ds_stamp(t_run)}_TIMED_TXMAN_T_1.wpilog"
            timed1_raw = _wpilog_bytes(
                tmp_path, timed1, enabled_segments=[(1.0, 60.0, False)], fms_attached=False
            )
            r_t1 = await api.post(
                "/api/ds/upload",
                files={"file": (timed1, timed1_raw, "application/octet-stream")},
            )
            assert r_t1.status_code == 200
            test_bid = r_t1.json()["bundle_id"]
            assert "_Test_" in test_bid
            assert "Timed practice run" in r_t1.json()["file"]["sort_reason"]
            assert ctrl.state.active_match_label is None

            # Second enabled non-FMS run within window merges into the same Test_* bundle
            timed2 = f"FIRST_DS_{_ds_stamp(t_run + timedelta(seconds=90))}.wpilog"
            timed2_raw = _wpilog_bytes(
                tmp_path, timed2, enabled_segments=[(1.0, 40.0, True)], fms_attached=False
            )
            r_t2 = await api.post(
                "/api/ds/upload",
                files={"file": (timed2, timed2_raw, "application/octet-stream")},
            )
            assert r_t2.status_code == 200
            assert r_t2.json()["bundle_id"] == test_bid

            # 4) Genuine FMS 0s bypassed (has_disabled_fms=True) -> preserved in Q42, NOT _UNSORTED!
            await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)
            bypass_name = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42.wpilog"
            bypass_raw = _wpilog_bytes(
                tmp_path, bypass_name, enabled_segments=[], total_duration_s=30.0, fms_attached=True
            )
            r_byp = await api.post(
                "/api/ds/upload",
                files={"file": (bypass_name, bypass_raw, "application/octet-stream")},
            )
            assert r_byp.status_code == 200
            assert r_byp.json()["bundle_id"] == "2026_Manor_Q42"
            assert r_byp.json()["file"]["has_disabled_fms"] is True
            assert "0s enabled" in r_byp.json()["file"]["sort_reason"]
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_media_worker_staging_guard_and_tagged_bypass(tmp_path: Path) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)
        _seed_staged_file(
            ctrl,
            rel_path="robot/unresolved.wpilog",
            category="robot_log",
            original_filename="unresolved.wpilog",
            captured_at=utc_now(),
            sort_reason="DS FMS log says Q43, Active Match is Q42",
        )

        # Unlabeled clip MUST stage when unresolved staged files exist
        _, m_unlabeled, d_unlabeled, _ = await ctrl.media_worker._resolve_bundle_for_video(
            "VID_20261229_230000.mp4"
        )
        assert m_unlabeled.bundle_id == STAGING_BUNDLE_ID
        assert d_unlabeled.target_kind == "staged"
        assert d_unlabeled.reason == "Pending match triage"

        # Explicitly tagged clip MUST bypass staging guard and route to its match
        _, m_tagged, d_tagged, _ = await ctrl.media_worker._resolve_bundle_for_video(
            "2026_Manor_Q42_field-side.mp4"
        )
        assert m_tagged.bundle_id == "2026_Manor_Q42"
        assert d_tagged.target_kind == "match"
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_robot_worker_rescues_non_fms_log_overlapping_ds_fms_window(tmp_path: Path) -> None:
    now = utc_now().replace(microsecond=0)
    non_fms_name = f"FRC_{_ds_stamp(now + timedelta(seconds=30))}.wpilog"
    far_name = f"FRC_{_ds_stamp(now + timedelta(minutes=20))}.wpilog"

    src_dir = tmp_path / "rio_src"
    build_synthetic_wpilog(
        src_dir / non_fms_name, enabled_segments=[(1.0, 130.0, True)], fms_attached=False
    )
    build_synthetic_wpilog(
        src_dir / far_name, enabled_segments=[(1.0, 45.0, False)], fms_attached=False
    )

    class _FakeRobotAdapter(RobotLogAdapter):
        def __init__(self, files: list[Path]) -> None:
            self._files = files

        async def is_reachable(self, config: CartConfig) -> bool:
            return True

        async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
            return [
                RemoteLogFile(
                    filename=p.name,
                    remote_path=f"/U/logs/{p.name}",
                    size_bytes=p.stat().st_size,
                    mtime_epoch=now.timestamp(),
                    is_fms=False,
                    is_stub=False,
                )
                for p in self._files
            ]

        async def download_log(
            self,
            config: CartConfig,
            remote_file: RemoteLogFile,
            dest: Path,
            progress_cb=None,
        ) -> tuple[int, str]:
            raw = (src_dir / remote_file.filename).read_bytes()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            return len(raw), compute_file_sha256(dest)

    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg, robot_adapter=_FakeRobotAdapter([src_dir / non_fms_name, src_dir / far_name]))
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        ctrl.state.record_ds_fms_window("Q42", now, replay_number=None)

        worker = RobotLogWorker(ctrl.state, adapter=ctrl.robot_worker.adapter)
        assert await worker.sync_once() == 2

        # Overlapping non-FMS log MUST be rescued into _STAGING_INBOX with suggested_match_label="Q42"
        staged = ctrl.store.get_bundle(STAGING_BUNDLE_ID)
        assert staged is not None
        rescued = next((f for f in staged[1].files if f.original_filename == non_fms_name), None)
        assert rescued is not None
        assert rescued.suggested_match_label == "Q42"
        assert rescued.sort_reason == "Robot log missing FMS stamp — matched DS Q42 window"

        # list_staged_runs() must surface the rescued label & reason for StagedTriageModal
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=41)
        staged_runs = ctrl.state.list_staged_runs()
        assert len(staged_runs) == 1
        assert staged_runs[0].suggested_match_label == "Q42"
        assert staged_runs[0].title == "Q42 (matched DS)"
        assert staged_runs[0].is_mismatch is True
        assert staged_runs[0].matches_active is False
        assert staged_runs[0].reason == "Robot log missing FMS stamp — matched DS Q42 window"

        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)
        staged_runs_match = ctrl.state.list_staged_runs()
        assert staged_runs_match[0].suggested_match_label == "Q42"
        assert staged_runs_match[0].matches_active is True
        assert staged_runs_match[0].is_mismatch is False

        # Non-overlapping non-FMS log still auto-saves to Test_* (local only)
        tests = [b for b in ctrl.store.list_bundles() if b.bundle_kind == "test"]
        assert len(tests) == 1
        assert any(f.original_filename == far_name for f in tests[0].files)
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_case_a_sweep_enqueues_limelight_avi_transcode_and_startup_cleans_ds_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _offline_cfg(tmp_path)
    orphan_tmp = cfg.archive_dir / ".ds_tmp" / "crash_leftover.wpilog"
    orphan_tmp.parent.mkdir(parents=True, exist_ok=True)
    orphan_tmp.write_bytes(b"partial")

    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    assert not (cfg.archive_dir / ".ds_tmp").exists()

    enqueued: list[tuple[str, str]] = []

    async def _fake_enqueue(bundle_id: str, entry: BundleFileEntry) -> bool:
        enqueued.append((bundle_id, entry.original_filename))
        return True

    monkeypatch.setattr(ctrl.transcode_worker, "enqueue_bundle_entry", _fake_enqueue)
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        now = utc_now()
        _seed_staged_file(
            ctrl,
            rel_path="limelight/ll-front/rewind_clip.avi",
            category="limelight_video",
            original_filename="rewind_clip.avi",
            captured_at=now - timedelta(seconds=15),
            ingested_at=now - timedelta(seconds=20),
            sort_reason="No Active Match set",
        )
        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            fname = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42.wpilog"
            raw = _wpilog_bytes(tmp_path, fname, enabled_segments=[(1.0, 120.0, False)])
            res = await api.post(
                "/api/ds/upload",
                files={"file": (fname, raw, "application/octet-stream")},
            )
            assert res.status_code == 200
            assert res.json()["bundle_id"] == "2026_Manor_Q42"
            assert enqueued == [("2026_Manor_Q42", "rewind_clip.avi")]
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_enospc_on_record_file_preserves_existing_snapshot_and_does_not_commit_case_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        now = utc_now()
        fname = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42.wpilog"
        raw = _wpilog_bytes(tmp_path, fname, enabled_segments=[(1.0, 90.0, False)])

        orig_record_file = ctrl.store.record_file

        def _fail_disk_space(*_args, **_kwargs):
            raise DiskSpaceError("simulated full disk", path=tmp_path)

        monkeypatch.setattr(ctrl.store, "record_file", _fail_disk_space)

        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            # 1) Case A failure must NOT switch Active Match onto an empty bundle
            r_fail_a = await api.post(
                "/api/ds/upload",
                files={"file": (fname, raw, "application/octet-stream")},
                headers={"X-Team118-Batch-Remaining": "5"},
            )
            assert r_fail_a.status_code == 507
            assert ctrl.state.session.mode == "idle"
            assert ctrl.state.active_match_label is None
            assert ctrl.state.ds_batch_in_progress is False
            assert ctrl.store.get_bundle("2026_Manor_Q42") is None

            # 2) Existing valid snapshot must NOT be unlinked when overwrite record_file fails
            monkeypatch.setattr(ctrl.store, "record_file", orig_record_file)
            await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)
            r_ok = await api.post(
                "/api/ds/upload",
                files={"file": (fname, raw, "application/octet-stream")},
            )
            assert r_ok.status_code == 200
            bdir, _ = ctrl.state.ensure_active_match_bundle()
            dest = bdir / "driverstation" / fname
            assert dest.is_file()

            monkeypatch.setattr(ctrl.store, "record_file", _fail_disk_space)
            larger_raw = raw + b"\x00" * 256
            r_fail_ow = await api.post(
                "/api/ds/upload",
                files={"file": (fname, larger_raw, "application/octet-stream")},
            )
            assert r_fail_ow.status_code == 507
            assert dest.is_file()
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_case_a2_replay_bump_assign_staged_replay_stale_guard_and_bounds(
    tmp_path: Path,
) -> None:
    cfg = _offline_cfg(tmp_path)
    ctrl = CartHubController(cfg)
    await ctrl.initialize()
    try:
        await ctrl.state.set_active_event("Manor", season_year=2026, source="pit")
        await ctrl.state.set_manual_match(event_code=None, match_type="Q", match_number=42)
        assert ctrl.state.session.replay_number is None

        app = create_app(cfg, start_workers=False, controller=ctrl)
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            now = utc_now()
            # Case A2 replay 1 updates session.replay_number to 1
            r1_name = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_42(1).wpilog"
            r1_raw = _wpilog_bytes(tmp_path, r1_name, enabled_segments=[(1.0, 90.0, False)])
            res1 = await api.post(
                "/api/ds/upload",
                files={"file": (r1_name, r1_raw, "application/octet-stream")},
                headers={"X-Team118-Batch-Remaining": "99999"},
            )
            assert res1.status_code == 200
            assert ctrl.state.session.replay_number == 1
            assert ctrl.state.ds_latest_fms_match == "Q42"
            # Out-of-bounds X-Team118-Batch-Remaining (>10_000) is ignored
            assert ctrl.state.ds_pending_files == 0
            assert ctrl.state.ds_batch_in_progress is False

            # Stale Q10 upload (45m old) does NOT regress ds_latest_fms_match from Q42
            stale_name = f"FIRST_DS_{_ds_stamp(now - timedelta(minutes=45))}_FMS_TXMAN_Q_10.wpilog"
            stale_raw = _wpilog_bytes(tmp_path, stale_name, enabled_segments=[(1.0, 60.0, False)])
            res_stale = await api.post(
                "/api/ds/upload",
                files={"file": (stale_name, stale_raw, "application/octet-stream")},
            )
            assert res_stale.status_code == 200
            assert res_stale.json()["bundle_id"] == STAGING_BUNDLE_ID
            assert ctrl.state.ds_latest_fms_match == "Q42"

            # Bounded DsHeartbeatRequest rejects pending_files > 10_000 and latest_fms_match > 64 chars
            bad_pending = await api.post("/api/ds/heartbeat", json={"pending_files": 10_001})
            assert bad_pending.status_code == 422
            bad_match = await api.post("/api/ds/heartbeat", json={"latest_fms_match": "Q" * 65})
            assert bad_match.status_code == 422

            # assign_staged_files(switch_active_match=True) preserves unique fms_replay_number
            q45_name = f"FIRST_DS_{_ds_stamp(now)}_FMS_TXMAN_Q_45(2).wpilog"
            q45_raw = _wpilog_bytes(tmp_path, q45_name, enabled_segments=[(1.0, 60.0, False)])
            res_q45 = await api.post(
                "/api/ds/upload",
                files={"file": (q45_name, q45_raw, "application/octet-stream")},
            )
            assert res_q45.status_code == 200
            assert res_q45.json()["bundle_id"] == STAGING_BUNDLE_ID
            await ctrl.state.assign_staged_files(
                [f"driverstation/{q45_name}"],
                target_mode="match",
                match_label="Q45",
                switch_active_match=True,
            )
            assert ctrl.state.session.source == "manual"
            assert ctrl.state.session.replay_number == 2
    finally:
        await ctrl.ledger.close()
