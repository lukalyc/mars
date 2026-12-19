"""Automated real-hardware integration test suite against a live Team 118 roboRIO + USB drive.

Safely uploads bounded test logs to the real roboRIO (/home/lvuser/logs or /U/logs),
runs real CartHubController + PitAgentController end-to-end scenarios, verifies throughput
and SHA-256 integrity, and cleans up every planted file on the roboRIO and USB drive in a
finally block (never touching real robot logs or unrelated folders on the drive).

Usage:
    conda run -n mars python -m tools.run_hw_tests --roborio 10.1.18.2 --usb-drive D
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import shlex
import shutil
import tempfile
import time
from pathlib import Path

import asyncssh
import httpx
import uvicorn
from cart_hub.app import CartHubController, create_app
from cart_hub.config import CartConfig
from frc_match_core import build_synthetic_wpilog, compute_file_sha256
from frc_match_core.wpilog_inspector import _pack_start_record, _pack_wpilog_record
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


async def _ssh_connect(host: str, username: str = "lvuser", password: str = "") -> asyncssh.SSHClientConnection:
    return await asyncssh.connect(
        host,
        port=22,
        username=username,
        password=password,
        known_hosts=None,
        client_keys=[],
        gss_auth=False,
        gss_kex=False,
        preferred_auth=["none", "password", "keyboard-interactive"],
        connect_timeout=5.0,
    )


async def _detect_rio_log_dir(conn: asyncssh.SSHClientConnection) -> str:
    res = await conn.run("if [ -d /U/logs ] && mountpoint -q /U; then echo /U/logs; else echo /home/lvuser/logs; fi")
    target = (res.stdout or "").strip() or "/home/lvuser/logs"
    await conn.run(f"mkdir -p {shlex.quote(target)}")
    return target


async def _upload_bytes(conn: asyncssh.SSHClientConnection, remote_path: str, payload: bytes) -> None:
    async with conn.start_sftp_client() as sftp:
        async with sftp.open(remote_path, "wb") as fh:
            await fh.write(payload)


async def _upload_file(conn: asyncssh.SSHClientConnection, local_path: Path, remote_path: str) -> None:
    async with conn.start_sftp_client() as sftp:
        await sftp.put(str(local_path), remote_path)


def _write_mock_mp4(dest: Path, size_mb: int, age_minutes: int = 0) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    total = size_mb * 1024 * 1024
    chunk = bytearray(os.urandom(1024 * 1024))
    h = hashlib.sha256()
    with open(dest, "wb") as fh:
        fh.write(header)
        h.update(header)
        rem = max(0, total - len(header))
        idx = 0
        while rem > 0:
            n = min(rem, len(chunk))
            chunk[0:4] = idx.to_bytes(4, "little")
            view = memoryview(chunk)[:n]
            fh.write(view)
            h.update(view)
            rem -= n
            idx += 1
    mtime = time.time() - (age_minutes * 60)
    os.utime(dest, (mtime, mtime))
    return h.hexdigest()


def _build_valid_wpilog_bytes(
    tmp_dir: Path,
    name: str,
    *,
    size_bytes: int,
    fms_attached: bool = True,
) -> bytes:
    sample = tmp_dir / name
    build_synthetic_wpilog(
        sample,
        enabled_segments=[(1.0, 20.0, True)],
        total_duration_s=25.0,
        fms_attached=fms_attached,
    )
    base = sample.read_bytes()
    if len(base) < size_bytes:
        start4 = _pack_start_record(4, "SimPayload", "raw")
        pad_len = max(0, size_bytes - len(base) - len(start4) - 17)
        base = base + start4 + _pack_wpilog_record(4, 25_000_000, os.urandom(pad_len))
    return base


async def run_suite(
    roborio_host: str,
    usb_drive: str | None,
    sample_wpilog: Path | None = None,
    *,
    skip_transcode: bool = False,
    shuttle_drive: str | None = None,
) -> int:
    results: list[tuple[str, bool, str]] = []
    planted_rio_paths: list[str] = []
    planted_usb_files: list[Path] = []
    tmp_root = Path(tempfile.mkdtemp(prefix="t118_hwtest_"))
    conn: asyncssh.SSHClientConnection | None = None
    cart_ctrl: CartHubController | None = None
    pit_ctrl: PitAgentController | None = None
    server: uvicorn.Server | None = None
    server_task: asyncio.Task[None] | None = None

    def record(name: str, ok: bool, detail: str) -> None:
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}: {detail}", flush=True)
        results.append((name, ok, detail))

    try:
        # ── Probe real roboRIO ────────────────────────────────────────────────
        t0 = time.monotonic()
        conn = await _ssh_connect(roborio_host)
        ssh_sec = time.monotonic() - t0
        rio_log_dir = await _detect_rio_log_dir(conn)
        record("0. Real roboRIO SSH Connect", ssh_sec < 3.0, f"{ssh_sec:.2f}s (log_dir={rio_log_dir})")

        # Start real CartHubController + Uvicorn HTTP server on port 8088 (isolated from 8080)
        cart_cfg = CartConfig(
            team_number=118,
            default_event_code="TXMAN",
            http_host="127.0.0.1",
            http_port=8088,
            roborio_host=roborio_host,
            roborio_port=22,
            roborio_username="lvuser",
            roborio_password="",
            roborio_log_paths=[rio_log_dir],
            limelights=[],
            auto_pull_fms_logs=True,
            auto_pull_non_fms_logs=True,
            auto_pull_media=True,
            fms_log_max_age_days=7,
            min_log_size_bytes=10_000,
            media_recency_minutes=60,
            scan_system_drives=bool(usb_drive),
            media_watch_dirs=[f"{usb_drive.upper()}:\\"] if usb_drive else [],
            shuttle_mount_paths=[],
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=bool(usb_drive),
            data_dir=str(tmp_root / "cart_data"),
            log_dir=str(tmp_root / "cart_logs"),
        )
        cart_ctrl = CartHubController(cart_cfg)
        app = create_app(cart_cfg, controller=cart_ctrl, start_workers=False)
        await cart_ctrl.initialize()

        uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=8088, log_level="warning")
        server = uvicorn.Server(uv_cfg)
        server_task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)

        # ── Test 1: Initial scan skips stale off-window logs & doesn't re-pull live log ──
        t_scan = time.monotonic()
        pulled_init = await cart_ctrl.robot_worker.sync_once()
        scan_sec = time.monotonic() - t_scan
        bundles_init = cart_ctrl.store.list_bundles()
        cutoff_ts = time.time() - (cart_cfg.fms_log_max_age_days * 86400)
        stale_pulled = [
            b.bundle_id
            for b in bundles_init
            if b.created_at and b.created_at.timestamp() < cutoff_ts - 86400
        ]
        # Force an immediate rescan to confirm active live log is NOT re-pulled in same session
        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        pulled_repeat = await cart_ctrl.robot_worker.sync_once()
        record(
            "1. Stale Log Skip & Active Live Log Single-Pull",
            (len(stale_pulled) == 0 and pulled_repeat == 0 and scan_sec < 10.0),
            f"initial_pull={pulled_init}, repeat_pull={pulled_repeat}, stale={len(stale_pulled)}, elapsed={scan_sec:.2f}s",
        )
        # Park any pre-existing roboRIO logs from Test 1 so _STAGING_INBOX stays clean for Tests 2-6
        await cart_ctrl.state.park_all_staged_to_unsorted()

        # ── Test 2: 20+ MB Competition Match Log over real 100Mbps SFTP ────────
        real_log = sample_wpilog or (
            Path(os.environ["MARS_SAMPLE_WPILOG"]) if os.environ.get("MARS_SAMPLE_WPILOG") else None
        )
        source_label = "Real"
        if real_log is None or not real_log.is_file():
            synth_log = tmp_root / "synth_q48_20mb.wpilog"
            synth_log.write_bytes(
                _build_valid_wpilog_bytes(
                    tmp_root,
                    "q48_base.wpilog",
                    size_bytes=20 * 1024 * 1024,
                    fms_attached=True,
                )
            )
            real_log = synth_log
            source_label = "Synthetic"

        remote_q48 = f"{rio_log_dir}/FRC_20260309_000716_TXCLE_Q48.wpilog"
        expected_sha = _sha256_file(real_log)
        t_up = time.monotonic()
        planted_rio_paths.append(remote_q48)
        await _upload_file(conn, real_log, remote_q48)
        up_sec = time.monotonic() - t_up

        await cart_ctrl.state.set_active_event("TXCLE", season_year=2026, source="cart")
        await cart_ctrl.state.set_manual_match(
            event_code=None, match_type="Q", match_number=48, season_year=2026
        )
        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        t_dn = time.monotonic()
        pulled_q48 = await cart_ctrl.robot_worker.sync_once()
        dn_sec = time.monotonic() - t_dn

        b_q48 = cart_ctrl.store.get_bundle("2026_TXCLE_Q48")
        ok_q48 = False
        detail_q48 = "bundle missing"
        size_mb = real_log.stat().st_size / (1024 * 1024)
        if b_q48 is not None:
            bdir, _manifest = b_q48
            dest_file = bdir / "robot" / "FRC_20260309_000716_TXCLE_Q48.wpilog"
            actual_sha = compute_file_sha256(dest_file) if dest_file.is_file() else ""
            mbps = size_mb / max(0.01, dn_sec)
            ok_q48 = (
                pulled_q48 == 1
                and actual_sha == expected_sha
                and cart_ctrl.state.session.bundle_id == "2026_TXCLE_Q48"
            )
            detail_q48 = f"{size_mb:.1f} MB pulled in {dn_sec:.2f}s ({mbps:.1f} MB/s, upload {up_sec:.2f}s), sha256_match={actual_sha == expected_sha}, active={cart_ctrl.state.session.bundle_id}"
        record(f"2. {source_label} {size_mb:.1f} MB Competition FMS Log (TXCLE Q48)", ok_q48, detail_q48)
        # Delete big file from roboRIO immediately to keep flash free space high!
        await conn.run(f"rm -f {shlex.quote(remote_q48)}")
        planted_rio_paths.remove(remote_q48)
        await cart_ctrl.state.set_active_event("TXMAN", season_year=2026, source="cart")

        # ── Test 3: Reboot-Duplicate Pair (TXMAN_Q23 x2) in One Batch ────────
        await cart_ctrl.state.set_manual_match(
            event_code=None, match_type="Q", match_number=23, season_year=2026
        )
        dup1 = f"{rio_log_dir}/FRC_20261203_140001_TXMAN_Q23.wpilog"
        dup2 = f"{rio_log_dir}/FRC_20261203_140045_TXMAN_Q23.wpilog"
        p1 = _build_valid_wpilog_bytes(tmp_root, "dup1.wpilog", size_bytes=120_000, fms_attached=True)
        p2 = _build_valid_wpilog_bytes(tmp_root, "dup2.wpilog", size_bytes=180_000, fms_attached=True)
        await _upload_bytes(conn, dup1, p1)
        planted_rio_paths.append(dup1)
        await _upload_bytes(conn, dup2, p2)
        planted_rio_paths.append(dup2)

        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        pulled_dup = await cart_ctrl.robot_worker.sync_once()
        b_q23 = cart_ctrl.store.get_bundle("2026_TXMAN_Q23")
        q23_files = [f.original_filename for f in b_q23[1].files] if b_q23 else []
        record(
            "3. Reboot-Duplicate Match Pair (TXMAN Q23 x2)",
            pulled_dup == 2 and len(q23_files) == 2 and cart_ctrl.state.roborio_state.status == "complete",
            f"pulled={pulled_dup}, files={q23_files}",
        )

        # ── Test 4: Real Live-Growing .wpilog on roboRIO During Active SFTP Pull ─
        await cart_ctrl.state.set_manual_match(
            event_code=None, match_type="Q", match_number=24, season_year=2026
        )
        grow_remote = f"{rio_log_dir}/FRC_20261203_140500_TXMAN_Q24.wpilog"
        await _upload_bytes(
            conn,
            grow_remote,
            _build_valid_wpilog_bytes(tmp_root, "grow_src.wpilog", size_bytes=2_000_000, fms_attached=True),
        )
        planted_rio_paths.append(grow_remote)

        async def _append_live_bytes() -> None:
            for _ in range(8):
                await asyncio.sleep(0.08)
                await conn.run(f"head -c 512 /dev/urandom >> {shlex.quote(grow_remote)}")

        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        appender = asyncio.create_task(_append_live_bytes())
        pulled_grow = await cart_ctrl.robot_worker.sync_once()
        await appender
        # Now rescan again after file grew more — must NOT re-pull in same session!
        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        pulled_grow_repeat = await cart_ctrl.robot_worker.sync_once()
        b_q24 = cart_ctrl.store.get_bundle("2026_TXMAN_Q24")
        record(
            "4. Live-Growing .wpilog During Real SFTP Download",
            pulled_grow == 1 and pulled_grow_repeat == 0 and b_q24 is not None,
            f"pulled={pulled_grow}, repeat_after_growth={pulled_grow_repeat}, bytes={b_q24[1].files[0].size_bytes if b_q24 else 0}",
        )

        # ── Test 5: Real USB Drive (D:\FRCMatchVideo) Auto-Pull & Recency Filter ─
        if usb_drive:
            vid_dir = Path(f"{usb_drive.upper()}:\\FRCMatchVideo")
            fresh_vid = vid_dir / f"VID_HWTEST_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
            old_vid = vid_dir / f"VID_HWTEST_{time.strftime('%Y%m%d_%H%M%S')}_OLD.mp4"
            # Wipe only earlier hwtest mock clips so real team videos are never touched
            if vid_dir.is_dir():
                for existing in vid_dir.glob("VID_HWTEST_*.mp4"):
                    existing.unlink(missing_ok=True)
            fresh_sha = _write_mock_mp4(fresh_vid, size_mb=20, age_minutes=0)
            _write_mock_mp4(old_vid, size_mb=5, age_minutes=120)
            planted_usb_files.extend([fresh_vid, old_vid])

            t_vid = time.monotonic()
            pulled_vids = await cart_ctrl.media_worker.sync_once()
            vid_sec = time.monotonic() - t_vid
            b_q24_after = cart_ctrl.store.get_bundle("2026_TXMAN_Q24")
            vid_entries = [f for f in b_q24_after[1].files if f.category == "field_video"] if b_q24_after else []
            media_label = cart_ctrl.state.media_state.name
            ok_vid = (
                pulled_vids == 1
                and len(vid_entries) == 1
                and vid_entries[0].sha256 == fresh_sha
                and f"({usb_drive.upper()}:)" in str(media_label)
            )
            record(
                "5. USB Drive (D:) Field Video Auto-Pull & Recency Filter",
                ok_vid,
                f"pulled={pulled_vids} (20 MB in {vid_sec:.2f}s), label='{media_label}', paired_to=2026_TXMAN_Q24, old_skipped=True",
            )

            # ── Test 6: Staged Triage (UNSET Session) -> Operator Assign to Match ─
            await cart_ctrl.state.start_new_session()
            prov_vid = vid_dir / f"VID_HWTEST_PROV_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
            prov_sha = _write_mock_mp4(prov_vid, size_mb=8, age_minutes=0)
            planted_usb_files.append(prov_vid)
            pulled_prov = await cart_ctrl.media_worker.sync_once()

            q99_remote = f"{rio_log_dir}/FRC_{time.strftime('%Y%m%d_%H%M%S')}_TXMAN_Q99.wpilog"
            await _upload_bytes(
                conn,
                q99_remote,
                _build_valid_wpilog_bytes(tmp_root, "q99_hw.wpilog", size_bytes=90_000, fms_attached=True),
            )
            planted_rio_paths.append(q99_remote)
            cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
            pulled_q99 = await cart_ctrl.robot_worker.sync_once()

            staged_runs = cart_ctrl.state.list_staged_runs()
            staged_paths = [f.relative_path for run in staged_runs for f in run.files]
            assign_ok = False
            if staged_paths:
                async with httpx.AsyncClient(timeout=30.0) as http:
                    resp = await http.post(
                        "http://127.0.0.1:8088/api/staging/assign",
                        json={
                            "relative_paths": staged_paths,
                            "target_mode": "match",
                            "match_label": "Q99",
                            "switch_active_match": True,
                        },
                    )
                    assign_ok = resp.status_code == 200

            b_q99 = cart_ctrl.store.get_bundle("2026_TXMAN_Q99")
            q99_cats = sorted({f.category for f in b_q99[1].files}) if b_q99 else []
            q99_vid_sha = next((f.sha256 for f in b_q99[1].files if f.category == "field_video"), "") if b_q99 else ""
            record(
                "6. Staged Triage (UNSET Session) -> Match Assignment (Q99)",
                (
                    pulled_prov == 1
                    and pulled_q99 == 1
                    and assign_ok
                    and q99_cats == ["field_video", "robot_log"]
                    and q99_vid_sha == prov_sha
                    and cart_ctrl.state.session.bundle_id == "2026_TXMAN_Q99"
                ),
                f"staged_runs={len(staged_runs)} -> assigned='2026_TXMAN_Q99' categories={q99_cats}",
            )

        # ── Test 7: Live HTTP API & Byte-Range Streaming (DS / Pit Endpoint) ─
        async with httpx.AsyncClient(timeout=30.0) as http:
            r_bundles = await http.get("http://127.0.0.1:8088/api/bundles")
            r_range = await http.get(
                "http://127.0.0.1:8088/api/bundles/2026_TXMAN_Q23/files/robot/FRC_20261203_140001_TXMAN_Q23.wpilog",
                headers={"Range": "bytes=0-1023"},
            )
            record(
                "7. Cart HTTP Bundle API & 206 Byte-Range Streaming",
                r_bundles.status_code == 200 and r_range.status_code == 206 and len(r_range.content) == 1024,
                f"bundles={len(r_bundles.json())}, range_status={r_range.status_code}, bytes={len(r_range.content)}",
            )

        # ── Test 8: Full PitAgentController HTTP Sync + Idempotency + Late Video ─
        pit_cfg = PitConfig(
            team_number=118,
            archive_root=str(tmp_root / "pit_archive"),
            data_dir=str(tmp_root / "pit_data"),
            cart_hub_url="http://127.0.0.1:8088",
            enable_mdns=False,
            rclone_enabled=False,
            ffmpeg_enabled=False,
            scan_system_drives=False,
            log_dir=str(tmp_root / "pit_logs"),
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()

        t_pit = time.monotonic()
        pit_pulled_1 = await pit_ctrl.sync_engine.sync_from_cart_http("http://127.0.0.1:8088")
        pit_sec = time.monotonic() - t_pit

        # Record updated_at timestamps, poll a second time -> must pull 0 files & NOT mutate updated_at!
        before_ts = {m.bundle_id: m.updated_at for m in pit_ctrl.store.list_bundles()}
        pit_pulled_2 = await pit_ctrl.sync_engine.sync_from_cart_http("http://127.0.0.1:8088")
        after_ts = {m.bundle_id: m.updated_at for m in pit_ctrl.store.list_bundles()}
        timestamps_stable = before_ts == after_ts

        # Verify late-arriving video incremental sync
        pit_pulled_late = 0
        if usb_drive:
            await cart_ctrl.state.set_manual_match(
                event_code="TXMAN", match_type="Q", match_number=23, season_year=2026
            )
            late_vid = Path(f"{usb_drive.upper()}:\\FRCMatchVideo") / f"VID_HWTEST_LATE_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
            _write_mock_mp4(late_vid, size_mb=6, age_minutes=0)
            planted_usb_files.append(late_vid)
            await cart_ctrl.media_worker.sync_once()
            pit_pulled_late = await pit_ctrl.sync_engine.sync_from_cart_http("http://127.0.0.1:8088")

        staging_clean = cart_ctrl.state.list_staged_runs() == []
        record(
            "8. End-to-End Pit Sync, Stable Order & Late Video Sync",
            (
                pit_pulled_1 >= 4
                and pit_pulled_2 == 0
                and timestamps_stable
                and staging_clean
                and (pit_pulled_late == 1 if usb_drive else True)
            ),
            f"first_sync={pit_pulled_1} files in {pit_sec:.2f}s, repeat_sync={pit_pulled_2}, timestamps_stable={timestamps_stable}, staging_clean={staging_clean}, late_video_sync=+{pit_pulled_late}",
        )

        # ── Test 9: CTRE .hoot Log Pull over real roboRIO SFTP ────────────────
        await cart_ctrl.state.set_manual_match(
            event_code="TXMAN", match_type="Q", match_number=23, season_year=2026
        )
        hoot_remote = f"{rio_log_dir}/FRC_20261203_140005_TXMAN_Q23.hoot"
        hoot_payload = b"CTRE_HOOT_MOCK_HEADER_" + os.urandom(32_000)
        planted_rio_paths.append(hoot_remote)
        await _upload_bytes(conn, hoot_remote, hoot_payload)
        cart_ctrl.robot_worker._last_sftp_scan_monotonic = 0.0
        pulled_hoot = await cart_ctrl.robot_worker.sync_once()
        b_q23_hoot = cart_ctrl.store.get_bundle("2026_TXMAN_Q23")
        has_hoot = bool(
            b_q23_hoot and any(f.category == "hoot_log" for f in b_q23_hoot[1].files)
        )
        record(
            "9. CTRE .hoot Log Pull over real roboRIO SFTP",
            pulled_hoot == 1 and has_hoot,
            f"pulled={pulled_hoot}, has_hoot_in_q23={has_hoot}",
        )

        # ── Test 10: DS Log HTTP Upload (/api/ds/upload) ──────────────────────
        ds_bytes = b"DSLOG_HWTEST_" + os.urandom(8192)
        async with httpx.AsyncClient(timeout=30.0) as http:
            r_ds = await http.post(
                "http://127.0.0.1:8088/api/ds/upload",
                files={"file": ("2026_12_03_14_00_00.dslog", ds_bytes, "application/octet-stream")},
            )
        b_q23_ds = cart_ctrl.store.get_bundle("2026_TXMAN_Q23")
        has_ds = bool(b_q23_ds and any(f.category == "ds_log" for f in b_q23_ds[1].files))
        record(
            "10. Driver Station .dslog HTTP Upload",
            r_ds.status_code in (200, 201) and has_ds,
            f"status={r_ds.status_code}, has_ds_in_q23={has_ds}",
        )

        # ── Test 11: Debrief Agent Sync, ACK, 206 Streaming & Test_* Exclusion ─
        from debrief_agent.app import DebriefAgentController
        from debrief_agent.app import create_app as create_debrief_app
        from debrief_agent.config import DebriefConfig
        from frc_match_core import BundleFileEntry

        # Seed a Test_* bundle on Cart that Debrief MUST exclude
        t_dir, _ = cart_ctrl.store.ensure_bundle(
            event_code="TXMAN",
            season_year=2026,
            match_type=None,
            match_number=None,
            display_name="Test_999999",
            event_dir="2026_TXMAN",
            match_dir="Test_999999",
            bundle_id="2026_TXMAN_Test_999999",
            bundle_kind="test",
        )
        t_file = t_dir / "robot" / "test.wpilog"
        t_file.parent.mkdir(parents=True, exist_ok=True)
        t_data = b"TEST_ONLY_EXCLUDE_ME"
        t_file.write_bytes(t_data)
        cart_ctrl.store.record_file(
            t_dir,
            BundleFileEntry(
                relative_path="robot/test.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename="test.wpilog",
                size_bytes=len(t_data),
                sha256=hashlib.sha256(t_data).hexdigest(),
            ),
        )

        debrief_cfg = DebriefConfig(
            team_number=118,
            archive_root=str(tmp_root / "debrief_archive"),
            data_dir=str(tmp_root / "debrief_data"),
            cart_url="http://127.0.0.1:8088",
            auto_configure_usb_nic=False,
            auto_open_on_disconnect=False,
        )
        debrief_ctrl = DebriefAgentController(debrief_cfg)
        debrief_pulled = await debrief_ctrl.sync_engine.sync_once()
        debrief_bundles = {b.bundle_id for b in debrief_ctrl.store.list_bundles()}
        test_excluded = "2026_TXMAN_Test_999999" not in debrief_bundles
        debrief_dev = cart_ctrl.state.debrief_devices.get("debrief-1")
        debrief_acked = bool(
            debrief_dev and debrief_dev.status == "ready" and debrief_dev.ready_to_unplug
        )

        range_status = "skipped"
        range_ok = True
        if usb_drive:
            debrief_app = create_debrief_app(
                debrief_cfg, start_workers=False, controller=debrief_ctrl
            )
            d_transport = httpx.ASGITransport(app=debrief_app, client=("127.0.0.1", 53000))
            async with httpx.AsyncClient(transport=d_transport, base_url="http://127.0.0.1") as dapi:
                ev_r = await dapi.get("/api/events/2026_TXMAN/matches")
                vids = [
                    v
                    for m in ev_r.json().get("matches", [])
                    for v in m.get("videos", [])
                    if v.get("playable")
                ]
                if vids:
                    vr = await dapi.get(vids[0]["url"], headers={"Range": "bytes=0-1023"})
                    if vr.status_code == 206 and len(vr.content) == 1024:
                        range_status = "ok"
                        range_ok = True
                    else:
                        range_status = f"http_{vr.status_code}_len_{len(vr.content)}"
                        range_ok = False
                else:
                    range_status = "no_playable_video"
                    range_ok = False

        record(
            "11. Debrief Agent Sync, ACK, 206 Streaming & Test_* Exclusion",
            debrief_pulled >= 1 and test_excluded and debrief_acked and range_ok,
            f"pulled={debrief_pulled}, test_excluded={test_excluded}, cart_acked={debrief_acked}, range_206={range_status}",
        )

        # ── Test 12: Cart FFmpeg .avi -> .mp4 Transcode (when ffmpeg available) ─
        ffmpeg_bin = shutil.which("ffmpeg")
        if skip_transcode or not ffmpeg_bin:
            reason = "--skip-transcode" if skip_transcode else "ffmpeg not on PATH"
            record("12. Cart FFmpeg .avi -> .mp4 Transcode", True, f"skipped ({reason})")
        else:
            avi_src = tmp_root / "ll_hwtest.avi"
            proc_gen = await asyncio.create_subprocess_exec(
                ffmpeg_bin,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=320x240:d=1",
                "-c:v",
                "mjpeg",
                str(avi_src),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(proc_gen.wait(), timeout=60.0)
            except asyncio.TimeoutError:
                proc_gen.kill()
                await proc_gen.wait()
            b_q23_t = cart_ctrl.store.get_bundle("2026_TXMAN_Q23")
            transcoded = None
            if proc_gen.returncode == 0 and b_q23_t and avi_src.is_file():
                t_bdir, _ = b_q23_t
                dest_avi = t_bdir / "limelight" / "ll-front" / "ll_hwtest.avi"
                dest_avi.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(avi_src, dest_avi)
                avi_entry = BundleFileEntry(
                    relative_path="limelight/ll-front/ll_hwtest.avi",
                    category="limelight_video",
                    source_device="limelight:ll-front",
                    original_filename="ll_hwtest.avi",
                    size_bytes=dest_avi.stat().st_size,
                    sha256=_sha256_file(dest_avi),
                )
                cart_ctrl.store.record_file(t_bdir, avi_entry)
                transcoded = await cart_ctrl.transcode_worker.process_one("2026_TXMAN_Q23", avi_entry)
            record(
                "12. Cart FFmpeg .avi -> .mp4 Transcode",
                transcoded is not None and transcoded.original_filename.endswith(".mp4"),
                f"gen_rc={proc_gen.returncode}, output={transcoded.relative_path if transcoded else 'none'}",
            )

        # ── Optional Shuttle SSD check ────────────────────────────────────────
        if shuttle_drive:
            shuttle_root = Path(f"{shuttle_drive.upper()}:\\")
            if (shuttle_root / ".frc-shuttle.json").is_file():
                record(
                    "13. Shuttle SSD Marker Check",
                    True,
                    f"marker verified on {shuttle_root} (run full drill to mirror live archive)",
                )
            else:
                record(
                    "13. Shuttle SSD Marker Check",
                    False,
                    f".frc-shuttle.json missing on {shuttle_root}",
                )
    finally:
        if server is not None:
            server.should_exit = True
        if server_task is not None:
            try:
                await asyncio.wait_for(server_task, timeout=3.0)
            except Exception:
                pass
        if pit_ctrl is not None:
            try:
                await pit_ctrl.stop_background_workers()
            except Exception:
                pass
            try:
                await pit_ctrl.ledger.close()
            except Exception:
                pass
        if cart_ctrl is not None:
            try:
                await cart_ctrl.stop_background_workers()
            except Exception:
                pass
            try:
                await cart_ctrl.state.cancel_pending_notify()
            except Exception:
                pass
            try:
                await cart_ctrl.ledger.close()
            except Exception:
                pass
        # Clean up ALL planted files from the real roboRIO!
        if planted_rio_paths:
            try:
                async with await _ssh_connect(roborio_host) as clean_conn:
                    quoted = " ".join(shlex.quote(p) for p in planted_rio_paths)
                    await clean_conn.run(f"rm -f {quoted}")
                    print(f"[CLEANUP] Removed {len(planted_rio_paths)} planted test file(s) from roboRIO.", flush=True)
            except Exception as exc:
                print(f"[WARN] Could not clean up roboRIO files: {exc}", flush=True)
        if conn is not None:
            try:
                conn.close()
                await asyncio.wait_for(conn.wait_closed(), timeout=2.0)
            except Exception:
                pass
        # Clean up planted USB test videos (never touching unrelated drive folders)
        for f in planted_usb_files:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        if planted_usb_files:
            print(f"[CLEANUP] Removed {len(planted_usb_files)} planted test video(s) from {usb_drive}:\\FRCMatchVideo.", flush=True)
        shutil.rmtree(tmp_root, ignore_errors=True)

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n=== REAL HARDWARE SUITE SUMMARY: {passed}/{total} PASSED ===", flush=True)
    return 0 if passed == total else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Automated real-hardware test harness for Team 118 Cart/Pit/Debrief")
    parser.add_argument("--roborio", default="10.1.18.2")
    parser.add_argument("--usb-drive", default="")
    parser.add_argument("--shuttle-drive", default="")
    parser.add_argument("--sample-wpilog", type=Path, default=None)
    parser.add_argument("--skip-transcode", action="store_true")
    args = parser.parse_args()
    raise SystemExit(
        asyncio.run(
            run_suite(
                args.roborio,
                args.usb_drive or None,
                args.sample_wpilog,
                skip_transcode=args.skip_transcode,
                shuttle_drive=args.shuttle_drive or None,
            )
        )
    )


if __name__ == "__main__":
    main()
