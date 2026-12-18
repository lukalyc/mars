"""Local sandbox controller for zero-hardware full-stack verification on a dev laptop."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from frc_match_core import (
    ActiveEventState,
    BundleFileEntry,
    BundleStore,
    EventScheduleSnapshot,
    MatchManifest,
    SyncState,
    TbaEventSummary,
    TbaScheduledMatch,
    TransferLedger,
    atomic_write_json,
    build_synthetic_wpilog,
    load_yaml_dict,
    parse_manual_match_label,
    parse_wpilog_filename,
    save_yaml_dict,
    tba_event_to_summary,
    tba_match_to_scheduled,
)
from frc_match_core.storage import safe_join
from frc_match_core.wpilog_inspector import _pack_start_record, _pack_wpilog_record

from tools.mock_limelight_http import seed_sample_recordings
from tools.mock_media_drop import create_mock_video, init_mock_shuttle
from tools.mock_roborio_sftp import seed_sample_logs

DEFAULT_SANDBOX_DIR = Path("./data/sandbox")
_MP4_HEADER = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom\x00\x00\x00\x08free"
_HOOT_HEADER = b"HOOT\x00\x01\x00\x00"
_DSLOG_HEADER = b"\x00\x00\x00\x04DSLG"
_DSEVENTS_HEADER = b"\x00\x00\x00\x04DSEV"
_DEFAULT_ROBORIO_LOG_PATHS = [
    "/U/logs",
    "/media/sda1/logs",
    "/home/lvuser/logs",
    "/U/ctre-logs",
    "/media/sda1/ctre-logs",
    "/home/lvuser/ctre-logs",
]


def _load_existing_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return load_yaml_dict(path)
    except Exception:
        return {}


def init_sandbox(
    sandbox_dir: Path,
    *,
    real_logs_dir: Path | None = None,
    copy_real_count: int = 2,
) -> dict[str, Path]:
    """Initialize sandbox directories, mock Shuttle marker, sample data, and YAML configs."""
    sandbox_dir = sandbox_dir.resolve()
    rio_dir = sandbox_dir / "rio_logs"
    ll_dir = sandbox_dir / "ll_front"
    media_dir = sandbox_dir / "media_in"
    shuttle_dir = sandbox_dir / "shuttle"
    cart_data = sandbox_dir / "cart_data"
    pit_archive = sandbox_dir / "pit_archive"
    pit_data = sandbox_dir / "pit_data"
    logs_dir = sandbox_dir / "logs"

    for d in (rio_dir, ll_dir, media_dir, shuttle_dir, cart_data, pit_archive, pit_data, logs_dir):
        d.mkdir(parents=True, exist_ok=True)

    cart_cfg_path = sandbox_dir / "sandbox-cart.yaml"
    pit_cfg_path = sandbox_dir / "sandbox-pit.yaml"
    existing_cart = _load_existing_yaml(cart_cfg_path)
    existing_pit = _load_existing_yaml(pit_cfg_path)

    seeded_from_tba = (sandbox_dir / "tba_seed.json").is_file()

    init_mock_shuttle(shuttle_dir, team_number=118)
    if not seeded_from_tba:
        seed_sample_recordings(ll_dir, clip_name="recording_0042")

        copied_real = 0
        if real_logs_dir is not None and real_logs_dir.is_dir() and copy_real_count > 0:
            candidates = sorted(real_logs_dir.glob("*.wpilog"))
            fms_candidates = [
                p for p in candidates if (parsed := parse_wpilog_filename(p.name)) and parsed.is_fms
            ]
            for src in (fms_candidates or candidates)[:copy_real_count]:
                dest = rio_dir / src.name
                if not dest.exists():
                    shutil.copy2(src, dest)
                # Touch mtime so sandbox auto-pull does not skip older real competition logs
                now = time.time()
                os.utime(dest, (now, now))
                copied_real += 1

        if copied_real == 0:
            seed_sample_logs(rio_dir)
            now = time.time()
            for p in rio_dir.glob("*.wpilog"):
                os.utime(p, (now, now))

    preserved_tba_key = str(
        existing_pit.get("tba_api_key") or os.environ.get("MARS_TBA_API_KEY") or ""
    ).strip()
    preserved_event_code = existing_pit.get("active_event_code")
    preserved_event_year = existing_pit.get("active_event_year")
    preserved_tba_enabled = existing_pit.get("tba_enabled", False)
    cart_event_code = str(
        existing_cart.get("default_event_code") or preserved_event_code or "TXHOU"
    ).upper()

    save_yaml_dict(
        cart_cfg_path,
        {
            "team_number": 118,
            "default_event_code": cart_event_code,
            "cart_robot_ip": "127.0.0.1",
            "http_host": "127.0.0.1",
            "http_port": 8080,
            "roborio_host": "127.0.0.1",
            "roborio_port": 2222,
            "roborio_username": "lvuser",
            "roborio_password": "",
            "roborio_log_paths": list(_DEFAULT_ROBORIO_LOG_PATHS),
            "limelights": [
                {"name": "limelight-front", "host": "127.0.0.1", "port": 5801},
            ],
            "limelight_flush_poll_interval": 1.0,
            "limelight_flush_max_wait": 15.0,
            "probe_interval_seconds": 1.5,
            "fms_log_max_age_days": 3,
            "scan_system_drives": False,
            "media_watch_dirs": [str(media_dir)],
            "shuttle_mount_paths": [str(shuttle_dir)],
            "enable_mdns": False,
            "enable_adb_adapter": False,
            "enable_ifuse_adapter": False,
            "enable_mass_storage_adapter": True,
            "data_dir": str(cart_data),
            "log_dir": str(logs_dir),
        },
    )

    pit_payload: dict[str, Any] = {
        "team_number": 118,
        "archive_root": str(pit_archive),
        "data_dir": str(pit_data),
        "dashboard_host": "127.0.0.1",
        "dashboard_port": 8090,
        "cart_hub_url": "http://127.0.0.1:8080",
        "enable_mdns": False,
        "poll_interval_seconds": 2.0,
        "rclone_enabled": False,
        "ffmpeg_enabled": False,
        "scan_system_drives": False,
        "extra_shuttle_watch_dirs": [str(shuttle_dir)],
        "log_dir": str(logs_dir),
        "tba_enabled": bool(preserved_tba_enabled),
    }
    if preserved_tba_key:
        pit_payload["tba_api_key"] = preserved_tba_key
    if preserved_event_code:
        pit_payload["active_event_code"] = str(preserved_event_code).upper()
    if preserved_event_year is not None:
        pit_payload["active_event_year"] = int(preserved_event_year)

    save_yaml_dict(pit_cfg_path, pit_payload)

    if not seeded_from_tba:
        ev_year = (
            int(preserved_event_year)
            if preserved_event_year is not None
            else datetime.now(timezone.utc).year
        )
        default_ev_payload = ActiveEventState(
            event_code=cart_event_code,
            season_year=ev_year,
            updated_at=datetime.now(timezone.utc),
            source="pit",
        ).model_dump(mode="json")
        for ev_path in (
            pit_data / "active_event.json",
            cart_data / "active_event.json",
            shuttle_dir / ".frc-event.json",
        ):
            if not ev_path.is_file():
                atomic_write_json(ev_path, default_ev_payload)

    return {
        "sandbox_dir": sandbox_dir,
        "rio_dir": rio_dir,
        "ll_dir": ll_dir,
        "media_dir": media_dir,
        "shuttle_dir": shuttle_dir,
        "cart_config": cart_cfg_path,
        "pit_config": pit_cfg_path,
        "pit_archive": pit_archive,
    }


def _deterministic_payload(*, header: bytes, size_bytes: int, seed_key: str) -> bytes:
    if size_bytes <= len(header):
        return header[:size_bytes]
    block = b"".join(
        hashlib.sha256(f"{seed_key}:{i}".encode("utf-8")).digest() for i in range(128)
    )
    remaining = size_bytes - len(header)
    repeats = (remaining // len(block)) + 1
    return header + (block * repeats)[:remaining]


def _build_synthetic_wpilog_bytes(
    *,
    enabled_segments: list[tuple[float, float, bool]] | None,
    total_duration_s: float,
    fms_attached: bool,
    size_bytes: int,
    seed_key: str,
) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td) / "synthetic.wpilog"
        build_synthetic_wpilog(
            tmp_path,
            enabled_segments=enabled_segments,
            total_duration_s=total_duration_s,
            fms_attached=fms_attached,
        )
        base = tmp_path.read_bytes()
    if len(base) < size_bytes:
        start4 = _pack_start_record(4, "SimPayload", "raw")
        pad_len = max(0, size_bytes - len(base) - len(start4) - 17)
        pad_payload = _deterministic_payload(header=b"", size_bytes=pad_len, seed_key=seed_key)
        end_us = max(0, int(total_duration_s * 1_000_000))
        base = base + start4 + _pack_wpilog_record(4, end_us, pad_payload)
    return base


def _write_seeded_file(
    bundle_dirs: list[Path],
    rel_path: str,
    payload: bytes,
) -> tuple[int, str]:
    sha = hashlib.sha256(payload).hexdigest()
    for bdir in bundle_dirs:
        dest = safe_join(bdir, rel_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
    return len(payload), sha


def _save_seeded_manifest(bundle_dirs: list[Path], manifest: MatchManifest) -> None:
    payload = manifest.model_dump(mode="json")
    for bdir in bundle_dirs:
        atomic_write_json(bdir / "manifest.json", payload)


async def _populate_seeded_ledgers(
    cart_db: Path,
    pit_db: Path,
    cart_manifests: list[MatchManifest],
    pit_manifests: list[MatchManifest],
) -> None:
    cart_ledger = TransferLedger(cart_db)
    await cart_ledger.init()
    try:
        for manifest in cart_manifests:
            if manifest.bundle_kind == "staged":
                continue
            for entry in manifest.files:
                await cart_ledger.mark_sync_status(
                    bundle_id=manifest.bundle_id,
                    relative_path=entry.relative_path,
                    target="shuttle_ssd",
                    sha256=entry.sha256,
                    status="complete",
                )
    finally:
        await cart_ledger.close()

    pit_ledger = TransferLedger(pit_db)
    await pit_ledger.init()
    try:
        for manifest in pit_manifests:
            for entry in manifest.files:
                await pit_ledger.mark_sync_status(
                    bundle_id=manifest.bundle_id,
                    relative_path=entry.relative_path,
                    target="pit_local",
                    sha256=entry.sha256,
                    status="complete",
                )
    finally:
        await pit_ledger.close()


def _pick_default_active_event(
    events_with_matches: list[tuple[TbaEventSummary, list[TbaScheduledMatch]]],
) -> TbaEventSummary:
    full_playoff = [
        (ev, ms)
        for ev, ms in events_with_matches
        if len(ms) >= 14 and any(m.match_type == "E" for m in ms)
    ]
    if full_playoff:
        return full_playoff[-1][0]
    rich = [(ev, ms) for ev, ms in events_with_matches if len(ms) >= 10]
    if rich:
        return rich[-1][0]
    return max(events_with_matches, key=lambda pair: (len(pair[1]), pair[0].start_date))[0]


def seed_sandbox_from_tba(
    sandbox_dir: Path,
    *,
    tba_api_key: str,
    team_number: int = 118,
    year: int = 2026,
    event_key_or_code: str | None = None,
    all_events: bool = True,
    cart_all_events: bool = False,
    include_edge_cases: bool = True,
    tba_base_url: str = "https://www.thebluealliance.com/api/v3",
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Populate the local sandbox from real The Blue Alliance v3 match history."""
    api_key = tba_api_key.strip()
    if not api_key:
        raise ValueError("TBA API key is required (pass --tba-key or set MARS_TBA_API_KEY).")

    sandbox_dir = sandbox_dir.resolve()
    base_url = tba_base_url.rstrip("/")
    headers = {"X-TBA-Auth-Key": api_key}
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)

    try:
        ev_resp = client.get(f"{base_url}/team/frc{team_number}/events/{year}/simple", headers=headers)
        ev_resp.raise_for_status()
        raw_events = ev_resp.json()
        events = [e for item in raw_events if (e := tba_event_to_summary(item)) is not None]
        events.sort(key=lambda e: e.start_date)
        if not events:
            raise ValueError(f"No TBA events found for frc{team_number} in {year}.")

        order = {"P": 0, "Q": 1, "E": 2}
        if event_key_or_code:
            needle = event_key_or_code.strip().lower()
            target_events = [
                e for e in events if e.event_key.lower() == needle or e.event_code.lower() == needle
            ]
            if not target_events:
                avail = ", ".join(f"{e.event_key} ({e.event_code})" for e in events)
                raise ValueError(
                    f"Event {event_key_or_code!r} not found for frc{team_number} in {year}. Available: {avail}"
                )
            fetch_candidates = target_events
        else:
            fetch_candidates = events

        events_with_played: list[tuple[TbaEventSummary, list[TbaScheduledMatch]]] = []
        all_event_schedules: dict[str, list[TbaScheduledMatch]] = {}

        for ev in fetch_candidates:
            m_resp = client.get(
                f"{base_url}/team/frc{team_number}/event/{ev.event_key}/matches/simple",
                headers=headers,
            )
            m_resp.raise_for_status()
            parsed = [
                m
                for item in m_resp.json()
                if (m := tba_match_to_scheduled(item, team_number)) is not None
            ]
            parsed.sort(
                key=lambda m: (
                    (m.actual_time or m.predicted_time or m.scheduled_time or datetime.min.replace(tzinfo=timezone.utc)),
                    order[m.match_type],
                    m.match_number,
                )
            )
            all_event_schedules[ev.event_key] = parsed
            played = [m for m in parsed if m.played or m.actual_time is not None]
            if played:
                events_with_played.append((ev, played))
    finally:
        if own_client:
            client.close()

    if not events_with_played:
        raise ValueError(f"No played TBA matches found for frc{team_number} in {year}.")

    if event_key_or_code:
        active_event = events_with_played[0][0]
        selected_pairs = events_with_played
    elif all_events:
        active_event = _pick_default_active_event(events_with_played)
        selected_pairs = events_with_played
    else:
        active_event = _pick_default_active_event(events_with_played)
        selected_pairs = [(ev, ms) for ev, ms in events_with_played if ev.event_key == active_event.event_key]

    # Clean runtime subdirs while preserving logs/
    logs_dir = sandbox_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    for sub_name in ("cart_data", "pit_archive", "pit_data", "shuttle", "rio_logs", "ll_front", "media_in"):
        target = sandbox_dir / sub_name
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)

    media_dir = sandbox_dir / "media_in"
    shuttle_dir = sandbox_dir / "shuttle"
    cart_data = sandbox_dir / "cart_data"
    pit_archive = sandbox_dir / "pit_archive"
    pit_data = sandbox_dir / "pit_data"

    init_mock_shuttle(shuttle_dir, team_number=team_number)

    cart_store = BundleStore(cart_data / "archive")
    pit_store = BundleStore(pit_archive)
    shuttle_store = BundleStore(shuttle_dir)

    flat_matches: list[tuple[TbaEventSummary, TbaScheduledMatch]] = [
        (ev, m) for ev, ms in selected_pairs for m in ms
    ]
    total_matches = len(flat_matches)
    active_match_keys = [
        m.match_key for ev, m in flat_matches if ev.event_key == active_event.event_key
    ]
    active_tail_pending_drive = set(active_match_keys[-2:])
    active_last_debrief = active_match_keys[-1] if active_match_keys else None

    cart_manifests: list[MatchManifest] = []
    pit_manifests: list[MatchManifest] = []
    last_active_match: TbaScheduledMatch | None = None
    last_active_time: datetime | None = None

    for idx, (ev, match) in enumerate(flat_matches):
        event_code = ev.event_code.upper()
        match_start = (
            match.actual_time
            or match.predicted_time
            or match.scheduled_time
            or datetime(ev.start_date.year, ev.start_date.month, ev.start_date.day, 10, 0, tzinfo=timezone.utc)
            + timedelta(minutes=idx * 12)
        )
        if match_start.tzinfo is None:
            match_start = match_start.replace(tzinfo=timezone.utc)
        match_end = match_start + timedelta(seconds=150)
        bundle_updated = match_end + timedelta(seconds=90)

        in_active_event = ev.event_key == active_event.event_key
        if in_active_event:
            last_active_match = match
            last_active_time = match_start

        stamp = match_start.strftime("%Y%m%d_%H%M%S")
        hoot_stamp = match_start.strftime("%Y-%m-%d_%H-%M-%S")
        ds_stamp = match_start.strftime("%Y_%m_%d %H_%M_%S")
        event_dir = f"{ev.year}_{event_code}"
        match_dir = match.match_label
        bundle_id = f"{event_dir}_{match_dir}"

        include_on_cart = cart_all_events or in_active_event
        bdirs = [pit_store.bundle_path(event_dir, match_dir)]
        if include_on_cart:
            bdirs.append(cart_store.bundle_path(event_dir, match_dir))
            bdirs.append(shuttle_store.bundle_path(event_dir, match_dir))
        for bdir in bdirs:
            bdir.mkdir(parents=True, exist_ok=True)

        entries: list[BundleFileEntry] = []

        # 1. WPILib .wpilog
        wpilog_rel = f"robot/FRC_{stamp}_{event_code}_{match.match_label}.wpilog"
        wpilog_bytes = _build_synthetic_wpilog_bytes(
            enabled_segments=[(1.0, 15.0, True), (18.0, 145.0, False)],
            total_duration_s=155.0,
            fms_attached=True,
            size_bytes=180 * 1024 + (idx % 5) * 8192,
            seed_key=f"{bundle_id}:wpilog",
        )
        sz, sha = _write_seeded_file(bdirs, wpilog_rel, wpilog_bytes)
        entries.append(
            BundleFileEntry(
                relative_path=wpilog_rel,
                category="robot_log",
                source_device="roborio:10.1.18.2",
                original_filename=Path(wpilog_rel).name,
                size_bytes=sz,
                sha256=sha,
                ingested_at=bundle_updated,
                captured_at=match_start,
                sort_confidence="verified",
                sort_reason="FMS match filename",
                fms_match_label=match.match_label,
                fms_event_code=event_code,
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=141.0,
                wpilog_had_auto=True,
                wpilog_had_teleop=True,
            )
        )

        # 2. CTRE .hoot (~90% of matches)
        if idx % 10 != 8:
            hoot_rel = f"robot/rio_{hoot_stamp}.hoot"
            hoot_bytes = _deterministic_payload(
                header=_HOOT_HEADER,
                size_bytes=120 * 1024 + (idx % 4) * 4096,
                seed_key=f"{bundle_id}:hoot",
            )
            sz, sha = _write_seeded_file(bdirs, hoot_rel, hoot_bytes)
            entries.append(
                BundleFileEntry(
                    relative_path=hoot_rel,
                    category="hoot_log",
                    source_device="roborio:10.1.18.2",
                    original_filename=Path(hoot_rel).name,
                    size_bytes=sz,
                    sha256=sha,
                    ingested_at=bundle_updated,
                    captured_at=match_start,
                    sort_confidence="verified",
                    sort_reason=f"Captured during {match.match_label} FMS window",
                )
            )

        # 3. Driver Station .dslog + .dsevents
        if idx % 7 != 6:
            ds_rel = f"driverstation/{ds_stamp} {match.match_label}.dslog"
            ds_bytes = _deterministic_payload(
                header=_DSLOG_HEADER,
                size_bytes=24 * 1024,
                seed_key=f"{bundle_id}:dslog",
            )
            sz, sha = _write_seeded_file(bdirs, ds_rel, ds_bytes)
            entries.append(
                BundleFileEntry(
                    relative_path=ds_rel,
                    category="ds_log",
                    source_device="driver-station",
                    original_filename=Path(ds_rel).name,
                    size_bytes=sz,
                    sha256=sha,
                    ingested_at=bundle_updated,
                    captured_at=match_start,
                    sort_confidence="verified",
                    sort_reason="Driver Station match log",
                )
            )
            dsev_rel = f"driverstation/{ds_stamp} {match.match_label}.dsevents"
            dsev_bytes = _deterministic_payload(
                header=_DSEVENTS_HEADER,
                size_bytes=8 * 1024,
                seed_key=f"{bundle_id}:dsevents",
            )
            sz, sha = _write_seeded_file(bdirs, dsev_rel, dsev_bytes)
            entries.append(
                BundleFileEntry(
                    relative_path=dsev_rel,
                    category="ds_log",
                    source_device="driver-station",
                    original_filename=Path(dsev_rel).name,
                    size_bytes=sz,
                    sha256=sha,
                    ingested_at=bundle_updated,
                    captured_at=match_start,
                    sort_confidence="verified",
                    sort_reason="Driver Station match events",
                )
            )

        # 4. Limelight Front (.mp4 + _manifest.jsonl)
        llf_rel = f"limelight/limelight-front/rewind_{stamp}.mp4"
        llf_bytes = _deterministic_payload(
            header=_MP4_HEADER,
            size_bytes=140 * 1024 + (idx % 3) * 4096,
            seed_key=f"{bundle_id}:llf",
        )
        sz, sha = _write_seeded_file(bdirs, llf_rel, llf_bytes)
        entries.append(
            BundleFileEntry(
                relative_path=llf_rel,
                category="limelight_video",
                source_device="limelight:limelight-front",
                original_filename=Path(llf_rel).name,
                size_bytes=sz,
                sha256=sha,
                ingested_at=bundle_updated,
                captured_at=match_start,
                sort_confidence="auto",
                sort_reason=f"Captured during {match.match_label} FMS window",
            )
        )
        llm_rel = f"limelight/limelight-front/rewind_{stamp}_manifest.jsonl"
        llm_bytes = (
            json.dumps(
                {
                    "match": match.match_label,
                    "event": event_code,
                    "alliance": match.alliance,
                    "ts_ms": 0,
                    "tv": 1,
                }
            )
            + "\n"
        ).encode("utf-8")
        sz, sha = _write_seeded_file(bdirs, llm_rel, llm_bytes)
        entries.append(
            BundleFileEntry(
                relative_path=llm_rel,
                category="limelight_manifest",
                source_device="limelight:limelight-front",
                original_filename=Path(llm_rel).name,
                size_bytes=sz,
                sha256=sha,
                ingested_at=bundle_updated,
                captured_at=match_start,
                sort_confidence="auto",
                sort_reason=f"Captured during {match.match_label} FMS window",
            )
        )

        # 5. Limelight Back (.mp4)
        llb_rel = f"limelight/limelight-back/rewind_{stamp}.mp4"
        llb_bytes = _deterministic_payload(
            header=_MP4_HEADER,
            size_bytes=135 * 1024 + (idx % 3) * 4096,
            seed_key=f"{bundle_id}:llb",
        )
        sz, sha = _write_seeded_file(bdirs, llb_rel, llb_bytes)
        entries.append(
            BundleFileEntry(
                relative_path=llb_rel,
                category="limelight_video",
                source_device="limelight:limelight-back",
                original_filename=Path(llb_rel).name,
                size_bytes=sz,
                sha256=sha,
                ingested_at=bundle_updated,
                captured_at=match_start,
                sort_confidence="auto",
                sort_reason=f"Captured during {match.match_label} FMS window",
            )
        )

        # 6. Field Video (.mp4)
        fv_rel = f"video/field_{event_code}_{match.match_label}_{stamp}.mp4"
        fv_bytes = _deterministic_payload(
            header=_MP4_HEADER,
            size_bytes=220 * 1024 + (idx % 4) * 8192,
            seed_key=f"{bundle_id}:fv",
        )
        sz, sha = _write_seeded_file(bdirs, fv_rel, fv_bytes)
        entries.append(
            BundleFileEntry(
                relative_path=fv_rel,
                category="field_video",
                source_device="mass_storage:Media-SD",
                original_filename=Path(fv_rel).name,
                size_bytes=sz,
                sha256=sha,
                ingested_at=bundle_updated,
                captured_at=match_start,
                sort_confidence="auto",
                sort_reason=f"Captured during {match.match_label} FMS window",
            )
        )

        sync_state = SyncState(
            cart_nvme="complete",
            debrief_devices="pending" if match.match_key == active_last_debrief else "complete",
            shuttle_ssd="complete",
            pit_pc="complete",
            google_drive="pending" if match.match_key in active_tail_pending_drive else "complete",
        )
        manifest = MatchManifest(
            bundle_id=bundle_id,
            event_code=event_code,
            season_year=ev.year,
            match_type=match.match_type,
            match_number=match.match_number,
            display_name=match.match_label,
            event_dir=event_dir,
            match_dir=match_dir,
            created_at=match_start,
            updated_at=bundle_updated,
            files=entries,
            sync_state=sync_state,
            bundle_kind="match",
            drive_approval="auto",
            match_started_at=match_start,
            match_ended_at=match_end,
        )
        _save_seeded_manifest(bdirs, manifest)
        pit_manifests.append(manifest)
        if include_on_cart:
            cart_manifests.append(manifest)

    edge_case_count = 0
    if include_edge_cases:
        anchor = last_active_time or datetime.now(timezone.utc)
        active_ev_code = active_event.event_code.upper()
        active_ev_dir = f"{active_event.year}_{active_ev_code}"

        # Edge case 1: Enabled Non-FMS Test Run under <year>_<ActiveEvent>/Test_<stamp>
        test_dt = anchor + timedelta(minutes=12)
        test_stamp = test_dt.strftime("%Y%m%d_%H%M%S")
        test_hoot_stamp = test_dt.strftime("%Y-%m-%d_%H-%M-%S")
        test_match_dir = f"Test_{test_stamp}"
        test_bundle_id = f"{active_ev_dir}_{test_match_dir}"
        test_dirs = [
            cart_store.bundle_path(active_ev_dir, test_match_dir),
            pit_store.bundle_path(active_ev_dir, test_match_dir),
            shuttle_store.bundle_path(active_ev_dir, test_match_dir),
        ]
        for bdir in test_dirs:
            bdir.mkdir(parents=True, exist_ok=True)
        test_entries: list[BundleFileEntry] = []

        test_wpilog_rel = f"robot/FRC_{test_stamp}.wpilog"
        test_wpilog_bytes = _build_synthetic_wpilog_bytes(
            enabled_segments=[(1.0, 20.0, True)],
            total_duration_s=25.0,
            fms_attached=False,
            size_bytes=110 * 1024,
            seed_key=f"{test_bundle_id}:{test_wpilog_rel}",
        )
        sz, sha = _write_seeded_file(test_dirs, test_wpilog_rel, test_wpilog_bytes)
        test_entries.append(
            BundleFileEntry(
                relative_path=test_wpilog_rel,
                category="robot_log",
                source_device="roborio:10.1.18.2",
                original_filename=Path(test_wpilog_rel).name,
                size_bytes=sz,
                sha256=sha,
                ingested_at=test_dt + timedelta(seconds=60),
                captured_at=test_dt,
                sort_confidence="verified",
                sort_reason="Non-FMS enabled test log",
                wpilog_was_enabled=True,
                wpilog_enabled_seconds=19.0,
                wpilog_had_auto=True,
                wpilog_had_teleop=False,
            )
        )
        for rel, cat, src, hdr, sz_kb, reason in (
            (f"robot/rio_{test_hoot_stamp}.hoot", "hoot_log", "roborio:10.1.18.2", _HOOT_HEADER, 72, "Non-FMS CANivore log"),
            (f"limelight/limelight-front/rewind_{test_stamp}.mp4", "limelight_video", "limelight:limelight-front", _MP4_HEADER, 96, "Captured during Pit test run"),
        ):
            payload = _deterministic_payload(header=hdr, size_bytes=sz_kb * 1024, seed_key=f"{test_bundle_id}:{rel}")
            sz, sha = _write_seeded_file(test_dirs, rel, payload)
            test_entries.append(
                BundleFileEntry(
                    relative_path=rel,
                    category=cat,  # type: ignore[arg-type]
                    source_device=src,
                    original_filename=Path(rel).name,
                    size_bytes=sz,
                    sha256=sha,
                    ingested_at=test_dt + timedelta(seconds=60),
                    captured_at=test_dt,
                    sort_confidence="verified",
                    sort_reason=reason,
                )
            )
        test_manifest = MatchManifest(
            bundle_id=test_bundle_id,
            event_code=active_ev_code,
            season_year=active_event.year,
            match_type=None,
            match_number=None,
            display_name=f"Test {test_dt.strftime('%m-%d %H:%M')}",
            event_dir=active_ev_dir,
            match_dir=test_match_dir,
            created_at=test_dt,
            updated_at=test_dt + timedelta(seconds=60),
            files=test_entries,
            sync_state=SyncState(cart_nvme="complete", shuttle_ssd="complete", pit_pc="complete", google_drive="pending"),
            bundle_kind="test",
            drive_approval="local_only",
            match_started_at=test_dt,
            match_ended_at=test_dt + timedelta(seconds=90),
            custom_label="Pit Intake Calibration",
        )
        _save_seeded_manifest(test_dirs, test_manifest)
        cart_manifests.append(test_manifest)
        pit_manifests.append(test_manifest)
        edge_case_count += 1

        # Edge case 2: Unsorted Vault (_UNSORTED/Run_<stamp>) from disabled 0s-enabled bench boot
        unsorted_dt = anchor + timedelta(minutes=25)
        unsorted_stamp = unsorted_dt.strftime("%Y%m%d_%H%M%S")
        unsorted_match_dir = f"Run_{unsorted_stamp}"
        unsorted_bundle_id = f"_UNSORTED_{unsorted_match_dir}"
        unsorted_dirs = [
            cart_store.bundle_path("_UNSORTED", unsorted_match_dir),
            pit_store.bundle_path("_UNSORTED", unsorted_match_dir),
            shuttle_store.bundle_path("_UNSORTED", unsorted_match_dir),
        ]
        for bdir in unsorted_dirs:
            bdir.mkdir(parents=True, exist_ok=True)
        unsorted_rel = f"robot/FRC_{unsorted_stamp}.wpilog"
        unsorted_payload = _build_synthetic_wpilog_bytes(
            enabled_segments=[],
            total_duration_s=15.0,
            fms_attached=False,
            size_bytes=96 * 1024,
            seed_key=f"{unsorted_bundle_id}:wpilog",
        )
        sz, sha = _write_seeded_file(unsorted_dirs, unsorted_rel, unsorted_payload)
        unsorted_manifest = MatchManifest(
            bundle_id=unsorted_bundle_id,
            event_code="_UNSORTED",
            season_year=active_event.year,
            match_type=None,
            match_number=None,
            display_name=f"Unsorted {unsorted_dt.strftime('%m-%d %H:%M')}",
            event_dir="_UNSORTED",
            match_dir=unsorted_match_dir,
            created_at=unsorted_dt,
            updated_at=unsorted_dt + timedelta(seconds=30),
            files=[
                BundleFileEntry(
                    relative_path=unsorted_rel,
                    category="robot_log",
                    source_device="roborio:10.1.18.2",
                    original_filename=f"FRC_{unsorted_stamp}.wpilog",
                    size_bytes=sz,
                    sha256=sha,
                    ingested_at=unsorted_dt + timedelta(seconds=30),
                    captured_at=unsorted_dt,
                    sort_confidence="auto",
                    sort_reason="Disabled only (0s enabled) - parked in Unsorted",
                    wpilog_was_enabled=False,
                    wpilog_enabled_seconds=0.0,
                    wpilog_had_auto=False,
                    wpilog_had_teleop=False,
                )
            ],
            sync_state=SyncState(cart_nvme="complete", shuttle_ssd="complete", pit_pc="complete", google_drive="pending"),
            bundle_kind="unsorted",
            drive_approval="local_only",
        )
        _save_seeded_manifest(unsorted_dirs, unsorted_manifest)
        cart_manifests.append(unsorted_manifest)
        pit_manifests.append(unsorted_manifest)
        edge_case_count += 1

        # Edge case 3: Cart-local Staged Inbox (_STAGING/INBOX) awaiting Staged Triage assignment
        stg_dt = anchor + timedelta(minutes=30)
        stg_stamp = stg_dt.strftime("%Y%m%d_%H%M%S")
        active_matches = all_event_schedules.get(active_event.event_key, [])
        last_qual = next((m for m in reversed(active_matches) if m.match_type == "Q" and m.played), None)
        suggested_label = (last_qual or last_active_match).match_label if (last_qual or last_active_match) else "Q1"
        stg_dirs = [cart_store.bundle_path("_STAGING", "INBOX")]
        for bdir in stg_dirs:
            bdir.mkdir(parents=True, exist_ok=True)
        stg_rel = f"video/field__STAGING_STAGING_{stg_stamp}.mp4"
        stg_payload = _deterministic_payload(
            header=_MP4_HEADER,
            size_bytes=160 * 1024,
            seed_key=f"_STAGING_INBOX:{stg_stamp}:fv",
        )
        sz, sha = _write_seeded_file(stg_dirs, stg_rel, stg_payload)
        stg_manifest = MatchManifest(
            bundle_id="_STAGING_INBOX",
            event_code="_STAGING",
            season_year=active_event.year,
            match_type=None,
            match_number=None,
            display_name="STAGING",
            event_dir="_STAGING",
            match_dir="INBOX",
            created_at=stg_dt,
            updated_at=stg_dt + timedelta(seconds=45),
            files=[
                BundleFileEntry(
                    relative_path=stg_rel,
                    category="field_video",
                    source_device="mass_storage:Media-SD",
                    original_filename=f"VID_{stg_stamp}.mp4",
                    size_bytes=sz,
                    sha256=sha,
                    ingested_at=stg_dt + timedelta(seconds=45),
                    captured_at=stg_dt,
                    sort_confidence="needs_review",
                    sort_reason="No Active Match set",
                    suggested_match_label=suggested_label,
                    suggested_event_code=active_ev_code,
                )
            ],
            sync_state=SyncState(cart_nvme="complete", shuttle_ssd="pending", pit_pc="pending", google_drive="pending"),
            bundle_kind="staged",
            drive_approval="pending_review",
        )
        _save_seeded_manifest(stg_dirs, stg_manifest)
        edge_case_count += 1

    asyncio.run(
        _populate_seeded_ledgers(
            cart_data / "cart_state.db",
            pit_data / "pit_state.db",
            cart_manifests,
            pit_manifests,
        )
    )

    now_utc = datetime.now(timezone.utc)
    active_ev_state = ActiveEventState(
        event_code=active_event.event_code.upper(),
        season_year=year,
        updated_at=now_utc,
        source="pit",
    )
    ev_payload = active_ev_state.model_dump(mode="json")
    atomic_write_json(pit_data / "active_event.json", ev_payload)
    atomic_write_json(cart_data / "active_event.json", ev_payload)
    atomic_write_json(shuttle_dir / ".frc-event.json", ev_payload)

    active_sched_matches = all_event_schedules.get(active_event.event_key, [])
    snapshot = EventScheduleSnapshot(
        team_number=team_number,
        season_year=year,
        active_event_code=active_event.event_code.upper(),
        active_event_key=active_event.event_key,
        active_event_name=active_event.name,
        active_event_source="manual",
        events=events,
        matches=active_sched_matches,
        fetched_at=now_utc,
        pushed_to_cart_at=now_utc,
        tba_configured=True,
        last_error=None,
    )
    snap_payload = snapshot.model_dump(mode="json")
    atomic_write_json(pit_data / "tba_schedule.json", snap_payload)
    atomic_write_json(cart_data / "tba_schedule.json", snap_payload)
    atomic_write_json(shuttle_dir / ".frc-schedule.json", snap_payload)

    save_yaml_dict(
        sandbox_dir / "sandbox-cart.yaml",
        {
            "team_number": team_number,
            "default_event_code": active_event.event_code.upper(),
            "cart_robot_ip": "127.0.0.1",
            "http_host": "127.0.0.1",
            "http_port": 8080,
            "roborio_host": "127.0.0.1",
            "roborio_port": 2222,
            "roborio_username": "lvuser",
            "roborio_password": "",
            "roborio_log_paths": list(_DEFAULT_ROBORIO_LOG_PATHS),
            "limelights": [
                {"name": "limelight-front", "host": "127.0.0.1", "port": 5801},
            ],
            "limelight_flush_poll_interval": 1.0,
            "limelight_flush_max_wait": 15.0,
            "probe_interval_seconds": 1.5,
            "fms_log_max_age_days": 3,
            "scan_system_drives": False,
            "media_watch_dirs": [str(media_dir)],
            "shuttle_mount_paths": [str(shuttle_dir)],
            "enable_mdns": False,
            "enable_adb_adapter": False,
            "enable_ifuse_adapter": False,
            "enable_mass_storage_adapter": True,
            "data_dir": str(cart_data),
            "log_dir": str(logs_dir),
        },
    )
    save_yaml_dict(
        sandbox_dir / "sandbox-pit.yaml",
        {
            "team_number": team_number,
            "archive_root": str(pit_archive),
            "data_dir": str(pit_data),
            "dashboard_host": "127.0.0.1",
            "dashboard_port": 8090,
            "cart_hub_url": "http://127.0.0.1:8080",
            "enable_mdns": False,
            "poll_interval_seconds": 2.0,
            "rclone_enabled": False,
            "ffmpeg_enabled": False,
            "scan_system_drives": False,
            "extra_shuttle_watch_dirs": [str(shuttle_dir)],
            "log_dir": str(logs_dir),
            "tba_api_key": api_key,
            "tba_enabled": False,
            "active_event_code": active_event.event_code.upper(),
            "active_event_year": year,
        },
    )

    seed_meta = {
        "team_number": team_number,
        "year": year,
        "active_event_key": active_event.event_key,
        "active_event_code": active_event.event_code.upper(),
        "active_event_name": active_event.name,
        "seeded_events": [ev.event_key for ev, _ in selected_pairs],
        "matches_seeded": total_matches,
        "edge_cases_seeded": edge_case_count,
        "seeded_at": now_utc.isoformat(),
    }
    atomic_write_json(sandbox_dir / "tba_seed.json", seed_meta)
    return seed_meta


def drop_match(
    sandbox_dir: Path,
    match_label: str,
    *,
    event_code: str = "TXMAN",
    size_mb: float = 2.0,
    with_video: bool = False,
    with_limelight: bool = False,
) -> dict[str, Path]:
    """Simulate a newly finished match landing on the mock roboRIO, Limelight, and Media tablet."""
    parsed = parse_manual_match_label(match_label)
    if parsed is None:
        raise ValueError(f"Invalid match label '{match_label}' (expected e.g. Q42, P6, E11)")
    mtype, mnum = parsed
    canonical = f"{mtype}{mnum}"
    now_utc = datetime.now(timezone.utc)
    stamp = now_utc.strftime("%Y%m%d_%H%M%S")

    rio_dir = sandbox_dir / "rio_logs"
    rio_dir.mkdir(parents=True, exist_ok=True)
    wpilog_name = f"FRC_{stamp}_{event_code.upper()}_{canonical}.wpilog"
    wpilog_path = rio_dir / wpilog_name
    size_bytes = max(64_000, int(size_mb * 1024 * 1024))
    wpilog_bytes = _build_synthetic_wpilog_bytes(
        enabled_segments=[(1.0, 15.0, True), (18.0, 145.0, False)],
        total_duration_s=155.0,
        fms_attached=True,
        size_bytes=size_bytes,
        seed_key=f"drop:{canonical}:{stamp}",
    )
    wpilog_path.write_bytes(wpilog_bytes)
    created: dict[str, Path] = {"wpilog": wpilog_path}

    if with_limelight:
        ll_dir = sandbox_dir / "ll_front"
        ll_dir.mkdir(parents=True, exist_ok=True)
        clip_stem = f"recording_{canonical}_{stamp}"
        avi_path = ll_dir / f"{clip_stem}.avi"
        avi_path.write_bytes(b"RIFF\x24\x00\x00\x00AVI " + os.urandom(256_000))
        manifest_path = ll_dir / f"{clip_stem}_manifest.jsonl"
        manifest_path.write_text(
            json.dumps({"match": canonical, "ts_ms": 0, "tv": 1}) + "\n",
            encoding="utf-8",
        )
        created["limelight_avi"] = avi_path

    if with_video:
        media_dir = sandbox_dir / "media_in"
        vid_path = create_mock_video(
            media_dir,
            filename=f"VID_{stamp}_{canonical}.mp4",
            size_bytes=max(128_000, int(size_mb * 512 * 1024)),
        )
        created["field_video"] = vid_path

    return created


def main() -> None:
    parser = argparse.ArgumentParser(description="Team 118 Local Sandbox Helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    init_p = sub.add_parser("init", help="Initialize sandbox directories and YAML configs")
    init_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)
    init_p.add_argument("--real-logs", type=Path, default=Path("../match-logs"))
    init_p.add_argument("--copy-real-count", type=int, default=2)

    drop_p = sub.add_parser("drop-match", help="Drop a simulated match onto mock hardware")
    drop_p.add_argument("match_label", help="e.g. Q42, P6, E11")
    drop_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)
    drop_p.add_argument("--event", default="TXMAN")
    drop_p.add_argument("--size-mb", type=float, default=2.0)
    drop_p.add_argument("--with-video", action="store_true")
    drop_p.add_argument("--with-limelight", action="store_true")

    vid_p = sub.add_parser("drop-video", help="Drop a simulated field video into media_in")
    vid_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)
    vid_p.add_argument("--name", default=None)
    vid_p.add_argument("--size-mb", type=float, default=1.0)

    rst_p = sub.add_parser("reset", help="Delete sandbox directory")
    rst_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)

    tba_p = sub.add_parser("seed-tba", help="Seed sandbox bundles from real TBA competition data")
    tba_p.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR)
    tba_p.add_argument("--tba-key", default=None)
    tba_p.add_argument("--team", type=int, default=118)
    tba_p.add_argument("--year", type=int, default=2026)
    tba_p.add_argument("--event", default=None)
    tba_p.add_argument("--all-events", action="store_true", help="Seed all played season events into Pit (default)")
    tba_p.add_argument("--single-event", action="store_true", help="Seed only the active event into Pit")
    tba_p.add_argument("--cart-all-events", action="store_true", help="Also seed all events into Cart Hub")
    tba_p.add_argument("--no-edge-cases", action="store_true")

    args = parser.parse_args()
    if args.cmd == "init":
        paths = init_sandbox(
            args.sandbox_dir,
            real_logs_dir=args.real_logs,
            copy_real_count=args.copy_real_count,
        )
        print(f"Sandbox initialized at {paths['sandbox_dir']}")
        print(f"  Cart config: {paths['cart_config']}")
        print(f"  Pit config:  {paths['pit_config']}")
    elif args.cmd == "drop-match":
        created = drop_match(
            args.sandbox_dir.resolve(),
            args.match_label,
            event_code=args.event,
            size_mb=args.size_mb,
            with_video=args.with_video,
            with_limelight=args.with_limelight,
        )
        for kind, path in created.items():
            print(f"Dropped {kind}: {path}")
    elif args.cmd == "drop-video":
        media_dir = args.sandbox_dir.resolve() / "media_in"
        vid = create_mock_video(
            media_dir,
            filename=args.name,
            size_bytes=max(64_000, int(args.size_mb * 1024 * 1024)),
        )
        print(f"Dropped field video: {vid}")
    elif args.cmd == "reset":
        target = args.sandbox_dir.resolve()
        if target.exists():
            shutil.rmtree(target)
            print(f"Removed sandbox: {target}")
        else:
            print(f"Sandbox not found: {target}")
    elif args.cmd == "seed-tba":
        resolved_dir = args.sandbox_dir.resolve()
        pit_existing = _load_existing_yaml(resolved_dir / "sandbox-pit.yaml")
        tba_key = (
            args.tba_key
            or os.environ.get("MARS_TBA_API_KEY")
            or pit_existing.get("tba_api_key")
            or ""
        )
        summary = seed_sandbox_from_tba(
            resolved_dir,
            tba_api_key=str(tba_key),
            team_number=args.team,
            year=args.year,
            event_key_or_code=args.event,
            all_events=not args.single_event,
            cart_all_events=args.cart_all_events,
            include_edge_cases=not args.no_edge_cases,
        )
        print(
            f"Seeded {summary['matches_seeded']} matches + {summary['edge_cases_seeded']} edge-case bundles "
            f"for {summary['active_event_key']} ({summary['active_event_name']})"
        )


if __name__ == "__main__":
    main()
