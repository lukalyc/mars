"""Competition-in-a-Box Simulator & Director Console for Team 118 MARS lab drills.

Runs on a 3rd laptop (or alongside Cart/Pit) and simulates:
  - The Blue Alliance v3 API (events, qual schedule, playoff updates, schedule drift, offline 503s)
  - roboRIO SFTP server (serving re-stamped real `.wpilog` files or synthetic logs + `.hoot`)
  - 2x Limelight Rewind HTTP servers (`:5801`, `:5802` with flush delay + `.avi` clips)
  - Field Video generator (playable FFmpeg `.mp4` or fast synthetic clips to USB `DCIM/` or staging)
  - Optional Virtual Debrief Tablet (`DebriefSyncClient`)
  - 8 one-click scripted flight-crew & pit-crew drills + live Cart/Pit/Drive verification probe

Usage:
    python -m tools.competition_sim --cart-url http://10.1.18.250:8080 --pit-url http://10.1.18.240:8090
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import shutil
import subprocess
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from frc_match_core import (
    build_synthetic_wpilog,
    list_candidate_volume_roots,
    parse_manual_match_label,
    parse_wpilog_filename,
)
from frc_match_core.wpilog_inspector import _pack_start_record, _pack_wpilog_record
from pydantic import BaseModel

from tools.debrief_sync_client import DebriefSyncClient
from tools.mock_limelight_http import MockLimelightServer
from tools.mock_media_drop import create_mock_video
from tools.mock_roborio_sftp import MockRoboRioServer

logger = logging.getLogger(__name__)

DEFAULT_REAL_LOGS_DIR = (
    Path(os.environ["MARS_REAL_LOGS_DIR"])
    if os.environ.get("MARS_REAL_LOGS_DIR")
    else Path("../match-logs")
)
DEFAULT_WORK_DIR = Path("./data/comp_sim")

QUAL_NUMBERS = [1, 4, 9, 14, 19, 25, 31, 38, 42, 49]

DRILL_CATALOG: list[dict[str, str]] = [
    {
        "id": "clean_match",
        "title": "1. Clean Match (Q1)",
        "summary": "FMS .wpilog + .hoot + 2 Limelights + Q1 field video at current time.",
        "crew_steps": "Set Active Match Q1 (or assign in Staged Triage) -> plug robot into Cart -> wait for Safe to power off -> plug camera USB -> roll to Pit -> verify Drive upload & AdvantageScope.",
    },
    {
        "id": "late_video",
        "title": "2. Late Field Video (20 min late)",
        "summary": "Drops Q1 (20m ago), Q4 (10m ago), Q9 (now) logs + a late video filmed during Q1 while Q9 is active.",
        "crew_steps": "Verify Cart stages the late video in Staged Triage (_STAGING_INBOX) instead of guessing Q9 -> 1-tap assign it to Q1.",
    },
    {
        "id": "video_before_robot",
        "title": "3a. Video Before Robot (Q14)",
        "summary": "Drops Q14 field video BEFORE the robot log arrives while Active Match is UNSET.",
        "crew_steps": "Plug camera USB -> verify video lands in Staged Triage (_STAGING_INBOX, held off Drive) -> then run 3b to land robot log.",
    },
    {
        "id": "video_before_robot_land_rio",
        "title": "3b. Land Robot Log (Q14)",
        "summary": "Drops Q14 FMS .wpilog + .hoot matching 3a's capture time.",
        "crew_steps": "Verify Q14 robot log clusters with the staged Q14 video in Staged Triage -> 1-tap Assign to Q14 and release to Drive.",
    },
    {
        "id": "bogus_clock",
        "title": "4. Broken Camera Clock",
        "summary": "Drops field video stamped year 2020 onto camera USB.",
        "crew_steps": "Verify Cart stages the 2020 clip in Staged Triage (or Park Remaining -> _UNSORTED) without guessing -> practice 1-tap Move on Cart or Pit.",
    },
    {
        "id": "match_replay",
        "title": "5. Match Replay (Q19)",
        "summary": "Ensures original Q19 (15m ago) exists and drops a Q19 replay run now.",
        "crew_steps": "Keep Active Match on Q19 (or assign the staged replay card to Q19 in Staged Triage) -> pull replay data -> verify both runs stay in Q19.",
    },
    {
        "id": "dead_robot_tba",
        "title": "6. Dead Robot (No FMS Log, Q25)",
        "summary": "Drops ONLY Q25 field video (no robot log) so crews practice offline operator assignment without TBA.",
        "crew_steps": "Set Active Match to Q25 or assign the staged clip to Q25 in Staged Triage (or Park Remaining to _UNSORTED) with TBA disabled.",
    },
    {
        "id": "non_fms_test_run",
        "title": "7. Pit Test Run (Non-FMS)",
        "summary": "Drops enabled non-FMS .wpilog + .hoot + Limelight clip at same time.",
        "crew_steps": "Verify Test Run auto-saves to <year>_<Event>/Test_<stamp> (Local only) -> opens in AdvantageScope on Pit -> stays OFF Google Drive & Debrief laptops.",
    },
    {
        "id": "back_to_back",
        "title": "8. Back-to-Back (Q31 + Q38)",
        "summary": "Drops Q31 (12m ago) and Q38 (now) FMS logs, .hoots, and videos together.",
        "crew_steps": "Verify Staged Triage separates Q31 and Q38 into two distinct Run Cards -> 1-tap Assign each to its match.",
    },
    {
        "id": "disabled_boot_unsorted",
        "title": "9. Disabled Bench Boot (_UNSORTED)",
        "summary": "Drops a 0s-enabled non-FMS .wpilog simulating a bench power-on without enabling the robot.",
        "crew_steps": "Verify Cart auto-parks the 0s-enabled log in _UNSORTED Vault (kept off Drive & Debrief) -> inspect or delete via Unsorted Vault.",
    },
    {
        "id": "pit_event_push",
        "title": "10. Pit Active Event Push",
        "summary": "Pushes the drill event code from Pit Agent (POST /api/event) and verifies Cart Active Event propagation.",
        "crew_steps": "Verify Pit sets active event (UNSET guard cleared) -> dock Cart -> confirm Cart top bar matches the Pit event code.",
    },
    {
        "id": "field_recorder_lan_push",
        "title": "11. Field Recorder Dual-Angle LAN Push (Q42)",
        "summary": "Pushes titled Field-side and Full field MP4 clips with .match.json metadata via POST /api/media/push and verifies SHA-256 ACK.",
        "crew_steps": "Confirm both angles land in Q42 (or Staged Triage if mismatch/UNSET) and sync cleanly to Debrief laptops.",
    },
    {
        "id": "mismatch_rescue",
        "title": "12. Active-Match Mismatch Rescue (Q10 vs Q11)",
        "summary": "Drops a Q11 FMS .wpilog and out-of-window clip while Active Match is Q10 to exercise 5-min mismatch rescue into Staged Triage.",
        "crew_steps": "Verify Q11 does NOT corrupt Q10 -> open Staged Triage -> assign Q11 cleanly (or park extra clips in _UNSORTED).",
    },
]


def _safe_rm_contents(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for item in directory.iterdir():
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)


def list_removable_usb_targets() -> list[dict[str, str]]:
    """Return mounted non-shuttle volumes suitable for acting as a Field Camera SD card."""
    targets: list[dict[str, str]] = []
    for root in list_candidate_volume_roots(scan_system_drives=True):
        if (root / ".frc-shuttle.json").is_file():
            continue
        if os.name == "nt" and str(root).upper().startswith("C:"):
            continue
        targets.append({"id": f"usb:{root}", "label": f"USB Drive ({root})"})
    return targets


class DrillRequest(BaseModel):
    camera_target: str = "staging"


class ToggleRequest(BaseModel):
    enabled: bool


class DelayRequest(BaseModel):
    minutes: int


class CompetitionSimulator:
    """Orchestrates mock roboRIO, Limelights, Fake TBA v3, media drops, and drills."""

    def __init__(
        self,
        *,
        work_dir: Path = DEFAULT_WORK_DIR,
        real_logs_dir: Path | None = DEFAULT_REAL_LOGS_DIR,
        team_number: int = 118,
        event_code: str = "TXSIM",
        rio_host: str = "0.0.0.0",
        rio_port: int = 2222,
        ll_front_port: int = 5801,
        ll_back_port: int = 5802,
        cart_url: str | None = None,
        pit_url: str | None = None,
        debrief_url: str | None = None,
        mock_drive_dir: Path | None = None,
    ) -> None:
        self.work_dir = work_dir.resolve()
        self.rio_dir = self.work_dir / "rio_logs"
        self.ll_front_dir = self.work_dir / "ll_front"
        self.ll_back_dir = self.work_dir / "ll_back"
        self.media_staging_dir = self.work_dir / "media_staging"
        self.debrief_dir = self.work_dir / "debrief_tablet"
        for d in (
            self.rio_dir,
            self.ll_front_dir,
            self.ll_back_dir,
            self.media_staging_dir,
            self.debrief_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        self.real_logs_dir = real_logs_dir if (real_logs_dir and real_logs_dir.is_dir()) else None
        self.team_number = team_number
        self.event_code = event_code.upper()
        self.rio_host = rio_host
        self.rio_port = rio_port
        self.ll_front_port = ll_front_port
        self.ll_back_port = ll_back_port
        self.cart_url = cart_url.rstrip("/") if cart_url else None
        self.pit_url = pit_url.rstrip("/") if pit_url else None
        self.debrief_url = debrief_url.rstrip("/") if debrief_url else None
        self.mock_drive_dir = mock_drive_dir

        self.use_real_logs: bool = self.real_logs_dir is not None
        self.tba_online: bool = True
        self.schedule_delay_minutes: int = 0
        self.playoffs_published: bool = False
        self.robot_connected: bool = False
        self.debrief_connected: bool = False
        self.last_drill: str | None = None
        self.last_drill_note: str = "Ready for drill"
        self._schedule_anchor_utc = datetime.now(timezone.utc)

        self._rio_server: MockRoboRioServer | None = None
        self._ll_front_server: MockLimelightServer | None = None
        self._ll_back_server: MockLimelightServer | None = None
        self._debrief_client: DebriefSyncClient | None = None
        self._debrief_task: asyncio.Task[None] | None = None

    def _pick_real_wpilog(self, *, prefer_fms: bool = True) -> Path | None:
        if not self.use_real_logs or self.real_logs_dir is None:
            return None
        files = [
            p
            for p in sorted(self.real_logs_dir.glob("*.wpilog"), key=lambda x: x.stat().st_size)
            if p.stat().st_size >= 100_000
        ]
        if not files:
            return None
        if prefer_fms:
            fms = [p for p in files if (parsed := parse_wpilog_filename(p.name)) and parsed.is_fms]
            if fms:
                return fms[0]
        else:
            non_fms = [
                p for p in files if (parsed := parse_wpilog_filename(p.name)) and not parsed.is_fms
            ]
            if non_fms:
                return non_fms[0]
        return files[0]

    def has_ffmpeg(self) -> bool:
        return shutil.which("ffmpeg") is not None

    async def set_robot_connected(self, connected: bool) -> bool:
        if connected == self.robot_connected:
            return self.robot_connected
        if connected:
            self._rio_server = MockRoboRioServer(
                self.rio_dir, host=self.rio_host, port=self.rio_port
            )
            await self._rio_server.start()
            self._ll_front_server = MockLimelightServer(
                self.ll_front_dir,
                host=self.rio_host,
                port=self.ll_front_port,
                simulate_flush_seconds=2.5,
            )
            await self._ll_front_server.start()
            self._ll_back_server = MockLimelightServer(
                self.ll_back_dir,
                host=self.rio_host,
                port=self.ll_back_port,
                simulate_flush_seconds=2.5,
            )
            await self._ll_back_server.start()
            self.robot_connected = True
        else:
            for srv in (self._rio_server, self._ll_front_server, self._ll_back_server):
                if srv is not None:
                    try:
                        await srv.stop()
                    except Exception:
                        pass
            self._rio_server = None
            self._ll_front_server = None
            self._ll_back_server = None
            self.robot_connected = False
        return self.robot_connected

    async def set_debrief_connected(self, connected: bool) -> bool:
        if connected == self.debrief_connected:
            return self.debrief_connected
        if connected and self.cart_url:
            self._debrief_client = DebriefSyncClient(
                device_id="sim-debrief-1",
                label="Sim Debrief 1",
                cart_url=self.cart_url,
                archive_root=self.debrief_dir,
                poll_interval=2.0,
            )
            self._debrief_task = asyncio.create_task(self._debrief_client.run())
            self.debrief_connected = True
        else:
            if self._debrief_client is not None:
                self._debrief_client.stop()
            if self._debrief_task is not None:
                self._debrief_task.cancel()
                await asyncio.gather(self._debrief_task, return_exceptions=True)
            self._debrief_client = None
            self._debrief_task = None
            self.debrief_connected = False
        return self.debrief_connected

    def build_tba_events(self, year: int) -> list[dict[str, Any]]:
        today = datetime.now().date()
        return [
            {
                "key": f"{year}txcle",
                "event_code": "txcle",
                "name": "FIRST In Texas Clear Creek District",
                "short_name": "Clear Creek",
                "year": year,
                "start_date": (today - timedelta(days=14)).isoformat(),
                "end_date": (today - timedelta(days=12)).isoformat(),
            },
            {
                "key": f"{year}{self.event_code.lower()}",
                "event_code": self.event_code.lower(),
                "name": "Team 118 Lab Dress Rehearsal",
                "short_name": "Lab Drill",
                "year": year,
                "start_date": (today - timedelta(days=1)).isoformat(),
                "end_date": (today + timedelta(days=1)).isoformat(),
            },
            {
                "key": f"{year}txhou",
                "event_code": "txhou",
                "name": "FIRST In Texas Houston Championship",
                "short_name": "Houston",
                "year": year,
                "start_date": (today + timedelta(days=14)).isoformat(),
                "end_date": (today + timedelta(days=16)).isoformat(),
            },
        ]

    def build_tba_matches(self, event_key: str) -> list[dict[str, Any]]:
        base = self._schedule_anchor_utc - timedelta(minutes=25)
        delay = timedelta(minutes=self.schedule_delay_minutes)
        team_key = f"frc{self.team_number}"
        matches: list[dict[str, Any]] = []
        for idx, qnum in enumerate(QUAL_NUMBERS):
            sched = base + timedelta(minutes=idx * 6)
            pred = sched + delay
            matches.append(
                {
                    "key": f"{event_key}_qm{qnum}",
                    "comp_level": "qm",
                    "match_number": qnum,
                    "set_number": 1,
                    "time": int(sched.timestamp()),
                    "predicted_time": int(pred.timestamp()),
                    "actual_time": int(pred.timestamp()) if idx < 3 else None,
                    "alliances": {
                        "red": {"team_keys": [team_key, "frc148", "frc2468"]},
                        "blue": {"team_keys": ["frc254", "frc1678", "frc1114"]},
                    },
                }
            )
        if self.playoffs_published:
            sf_t = base + timedelta(minutes=len(QUAL_NUMBERS) * 6) + delay
            matches.append(
                {
                    "key": f"{event_key}_sf1m1",
                    "comp_level": "sf",
                    "match_number": 1,
                    "set_number": 1,
                    "time": int(sf_t.timestamp()),
                    "predicted_time": int(sf_t.timestamp()),
                    "alliances": {
                        "red": {"team_keys": [team_key, "frc148", "frc2468"]},
                        "blue": {"team_keys": ["frc254", "frc1678", "frc1114"]},
                    },
                }
            )
            matches.append(
                {
                    "key": f"{event_key}_f1m1",
                    "comp_level": "f",
                    "match_number": 1,
                    "set_number": 1,
                    "time": int((sf_t + timedelta(minutes=15)).timestamp()),
                    "predicted_time": int((sf_t + timedelta(minutes=15)).timestamp()),
                    "alliances": {
                        "red": {"team_keys": [team_key, "frc148", "frc2468"]},
                        "blue": {"team_keys": ["frc254", "frc1678", "frc1114"]},
                    },
                }
            )
        return matches

    def generate_wpilog(
        self,
        match_label: str | None,
        captured_at: datetime,
        *,
        enabled: bool = True,
    ) -> Path:
        utc_dt = captured_at.astimezone(timezone.utc)
        stamp = utc_dt.strftime("%Y%m%d_%H%M%S")
        if match_label:
            parsed = parse_manual_match_label(match_label)
            if parsed is None:
                raise ValueError(f"Invalid match label: {match_label}")
            canonical = f"{parsed[0]}{parsed[1]}"
            filename = f"FRC_{stamp}_{self.event_code}_{canonical}.wpilog"
        else:
            filename = f"FRC_{stamp}.wpilog"

        dest = self.rio_dir / filename
        real_src = self._pick_real_wpilog(prefer_fms=bool(match_label)) if enabled else None
        if real_src is not None:
            shutil.copy2(real_src, dest)
        else:
            if not enabled:
                segments: list[tuple[float, float, bool]] = []
                total_dur = 15.0
                fms_attached = bool(match_label)
            elif match_label:
                segments = [(1.0, 15.0, True), (18.0, 145.0, False)]
                total_dur = 155.0
                fms_attached = True
            else:
                segments = [(1.0, 20.0, True)]
                total_dur = 25.0
                fms_attached = False
            build_synthetic_wpilog(
                dest,
                enabled_segments=segments,
                total_duration_s=total_dur,
                fms_attached=fms_attached,
            )
            base = dest.read_bytes()
            target_size = 96_000
            if len(base) < target_size:
                start4 = _pack_start_record(4, "SimPayload", "raw")
                pad_len = max(0, target_size - len(base) - len(start4) - 17)
                end_us = int(total_dur * 1_000_000)
                dest.write_bytes(base + start4 + _pack_wpilog_record(4, end_us, os.urandom(pad_len)))
        epoch = utc_dt.timestamp()
        os.utime(dest, (epoch, epoch))
        return dest

    def generate_hoot(self, captured_at: datetime, *, prefix: str = "rio") -> Path:
        utc_dt = captured_at.astimezone(timezone.utc)
        filename = f"{prefix}_{utc_dt.strftime('%Y-%m-%d_%H-%M-%S')}.hoot"
        dest = self.rio_dir / filename
        dest.write_bytes(b"HOOTSIM\x00" + os.urandom(64_000))
        epoch = utc_dt.timestamp()
        os.utime(dest, (epoch, epoch))
        return dest

    def generate_limelight_clip(
        self,
        ll_dir: Path,
        camera_label: str,
        overlay_label: str,
        captured_at: datetime,
    ) -> Path:
        utc_dt = captured_at.astimezone(timezone.utc)
        stem = f"rewind_{utc_dt.strftime('%Y%m%d_%H%M%S')}"
        avi_path = ll_dir / f"{stem}.avi"
        manifest_path = ll_dir / f"{stem}_manifest.jsonl"

        ffmpeg_bin = shutil.which("ffmpeg")
        created_via_ffmpeg = False
        if ffmpeg_bin:
            text = f"{overlay_label} {camera_label}".replace(":", "\\:")
            cmd = [
                ffmpeg_bin,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=#111111:s=640x360:d=2",
                "-vf",
                f"drawtext=text='{text}':fontcolor=white:fontsize=28:x=(w-text_w)/2:y=(h-text_h)/2",
                "-c:v",
                "mjpeg",
                "-q:v",
                "5",
                str(avi_path),
            ]
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=15)
                created_via_ffmpeg = res.returncode == 0 and avi_path.is_file()
            except (OSError, subprocess.SubprocessError):
                created_via_ffmpeg = False

        if not created_via_ffmpeg:
            avi_path.write_bytes(b"RIFF\x24\x00\x00\x00AVI " + os.urandom(120_000))

        manifest_path.write_text(
            json.dumps({"camera": camera_label, "label": overlay_label, "ts": utc_dt.isoformat()}) + "\n",
            encoding="utf-8",
        )
        return avi_path

    def generate_field_video(
        self,
        dest_dir: Path,
        overlay_label: str,
        captured_at: datetime,
        *,
        filename: str | None = None,
    ) -> Path:
        utc_dt = captured_at.astimezone(timezone.utc)
        dcim = dest_dir / "DCIM"
        dcim.mkdir(parents=True, exist_ok=True)
        fname = filename or f"VID_{utc_dt.strftime('%Y%m%d_%H%M%S')}.mp4"
        out_path = dcim / fname

        ffmpeg_bin = shutil.which("ffmpeg")
        created_via_ffmpeg = False
        if ffmpeg_bin:
            text = f"FIELD {overlay_label}".replace(":", "\\:")
            cmd = [
                ffmpeg_bin,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=#0a0a0a:s=640x360:d=2",
                "-vf",
                f"drawtext=text='{text}':fontcolor=#d4a017:fontsize=30:x=(w-text_w)/2:y=(h-text_h)/2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(out_path),
            ]
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=15)
                created_via_ffmpeg = res.returncode == 0 and out_path.is_file()
            except (OSError, subprocess.SubprocessError):
                created_via_ffmpeg = False

        if not created_via_ffmpeg:
            create_mock_video(dcim, filename=fname, size_bytes=96_000)

        epoch = utc_dt.timestamp()
        os.utime(out_path, (epoch, epoch))
        return out_path

    def _resolve_camera_dir(self, camera_target: str) -> tuple[Path, bool]:
        """Return (target_dir, push_to_cart_http)."""
        if camera_target == "cart_http":
            return self.media_staging_dir, True
        if camera_target.startswith("usb:"):
            vol = Path(camera_target[len("usb:") :])
            if vol.exists():
                return vol, False
        return self.media_staging_dir, False

    async def push_media_clip_to_cart(
        self,
        vid_path: Path,
        *,
        match_label: str | None = None,
        camera_view: str = "Field-side",
        title_card_seconds: float = 1.0,
        captured_at: datetime | None = None,
        device_id: str = "comp-sim-field-recorder",
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Push a field video clip to Cart Hub via LAN POST /api/media/push and verify SHA-256 ACK."""
        if not self.cart_url:
            raise ValueError("cart_url is not configured")
        data = vid_path.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        ts_utc = (captured_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        meta: dict[str, Any] = {
            "schema_version": 1,
            "event_code": self.event_code,
            "season_year": ts_utc.year,
            "camera_view": camera_view,
            "title_card_seconds": title_card_seconds,
            "recorded_at_utc": ts_utc.isoformat(),
            "sha256": sha256,
            "size_bytes": len(data),
            "device_id": device_id,
            "source_app": "mars-competition-sim",
        }
        if match_label:
            meta["match_label"] = match_label
            parsed = parse_manual_match_label(match_label)
            if parsed is not None:
                meta["match_type"], meta["match_number"] = parsed

        async def _send(client: httpx.AsyncClient) -> dict[str, Any]:
            resp = await client.post(
                f"{self.cart_url}/api/media/push",
                data={
                    "device_id": device_id,
                    "expected_sha256": sha256,
                    "metadata": json.dumps(meta),
                },
                files={"file": (vid_path.name, data, "video/mp4")},
            )
            resp.raise_for_status()
            ack = resp.json()
            ack_sha = str(ack.get("sha256") or "").strip().lower()
            if ack_sha != sha256:
                raise RuntimeError(
                    f"Cart Hub SHA-256 ACK mismatch for {vid_path.name}: expected {sha256}, got {ack_sha}"
                )
            return ack

        if http_client is not None:
            return await _send(http_client)
        async with httpx.AsyncClient(timeout=30.0) as client:
            return await _send(client)

    async def push_active_event_from_pit(
        self,
        event_code: str | None = None,
        *,
        season_year: int | None = None,
        pit_client: httpx.AsyncClient | None = None,
        cart_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Set active event on Pit Agent (POST /api/event) and verify Cart propagation when reachable."""
        ev = (event_code or self.event_code).upper()
        yr = season_year or datetime.now(timezone.utc).year
        out: dict[str, Any] = {"event_code": ev, "season_year": yr, "pit_response": None, "cart_event": None}
        if self.pit_url:
            async def _post_pit(client: httpx.AsyncClient) -> dict[str, Any]:
                resp = await client.post(
                    f"{self.pit_url}/api/event",
                    json={"event_code": ev, "season_year": yr},
                )
                resp.raise_for_status()
                return resp.json()

            if pit_client is not None:
                out["pit_response"] = await _post_pit(pit_client)
            else:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    out["pit_response"] = await _post_pit(client)

        if self.cart_url:
            async def _get_cart(client: httpx.AsyncClient) -> dict[str, Any]:
                resp = await client.get(f"{self.cart_url}/api/event")
                resp.raise_for_status()
                return resp.json()

            try:
                if cart_client is not None:
                    out["cart_event"] = await _get_cart(cart_client)
                else:
                    async with httpx.AsyncClient(timeout=5.0) as client:
                        out["cart_event"] = await _get_cart(client)
            except Exception as exc:
                out["cart_error"] = str(exc)
        return out

    async def _deliver_field_video(
        self,
        camera_target: str,
        overlay_label: str,
        captured_at: datetime,
        *,
        filename: str | None = None,
        match_label: str | None = None,
        camera_view: str = "Field-side",
        title_card_seconds: float = 1.0,
        cart_client: httpx.AsyncClient | None = None,
    ) -> Path:
        target_dir, push_http = self._resolve_camera_dir(camera_target)
        vid_path = await asyncio.to_thread(
            self.generate_field_video,
            target_dir,
            overlay_label,
            captured_at,
            filename=filename,
        )
        if push_http and self.cart_url:
            await self.push_media_clip_to_cart(
                vid_path,
                match_label=match_label,
                camera_view=camera_view,
                title_card_seconds=title_card_seconds,
                captured_at=captured_at,
                http_client=cart_client,
            )
        return vid_path

    async def run_drill(
        self,
        drill_id: str,
        *,
        camera_target: str = "staging",
        cart_client: httpx.AsyncClient | None = None,
        pit_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        created: list[str] = []

        if drill_id == "clean_match":
            self.generate_wpilog("Q1", now)
            self.generate_hoot(now)
            await asyncio.to_thread(
                self.generate_limelight_clip, self.ll_front_dir, "FRONT", "Q1", now + timedelta(seconds=15)
            )
            await asyncio.to_thread(
                self.generate_limelight_clip, self.ll_back_dir, "BACK", "Q1", now + timedelta(seconds=15)
            )
            vid = await self._deliver_field_video(
                camera_target, "Q1", now + timedelta(seconds=30), match_label="Q1", cart_client=cart_client
            )
            created = ["Q1 wpilog", "Q1 hoot", "Q1 LL front+back", f"Q1 video ({vid})"]
            note = "Q1 generated. Set Active Match Q1 (or assign in Staged Triage) -> plug camera USB -> sync to Pit."

        elif drill_id == "late_video":
            t_q1 = now - timedelta(minutes=20)
            t_q4 = now - timedelta(minutes=10)
            self.generate_wpilog("Q1", t_q1)
            self.generate_wpilog("Q4", t_q4)
            self.generate_wpilog("Q9", now)
            vid = await self._deliver_field_video(
                camera_target, "Q1 LATE", t_q1 + timedelta(seconds=45), match_label="Q1", cart_client=cart_client
            )
            created = ["Q1/Q4/Q9 wpilogs", f"Late Q1 video ({vid})"]
            note = "Late Q1 video dropped while Q9 is active. Verify it stages in Staged Triage (_STAGING_INBOX) for 1-tap assign to Q1."

        elif drill_id == "video_before_robot":
            vid = await self._deliver_field_video(
                camera_target, "Q14", now, match_label="Q14", cart_client=cart_client
            )
            created = [f"Q14 video ({vid})"]
            note = "Q14 video arrived with Active Match UNSET -> lands in Staged Triage (_STAGING_INBOX). Run 3b next!"

        elif drill_id == "video_before_robot_land_rio":
            self.generate_wpilog("Q14", now - timedelta(seconds=20))
            self.generate_hoot(now)
            created = ["Q14 wpilog", "Q14 hoot"]
            note = "Q14 robot log landed -> clusters with staged Q14 video in Staged Triage for 1-tap Assign to Q14!"

        elif drill_id == "bogus_clock":
            bogus = datetime(2020, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
            vid = await self._deliver_field_video(
                camera_target,
                "BOGUS 2020",
                bogus,
                filename="VID_20200101_120000.mp4",
                cart_client=cart_client,
            )
            created = [f"Bogus clock video ({vid})"]
            note = "Video with 2020 clock dropped -> lands in Staged Triage (or Park Remaining to _UNSORTED); recover via Cart or Pit."

        elif drill_id == "match_replay":
            t_orig = now - timedelta(minutes=15)
            self.generate_wpilog("Q19", t_orig)
            self.generate_wpilog("Q19", now)
            self.generate_hoot(now)
            await asyncio.to_thread(
                self.generate_limelight_clip, self.ll_front_dir, "FRONT", "Q19 REPLAY", now + timedelta(seconds=10)
            )
            vid = await self._deliver_field_video(
                camera_target, "Q19 REPLAY", now + timedelta(seconds=20), match_label="Q19", cart_client=cart_client
            )
            created = ["Q19 original + replay logs", f"Q19 replay video ({vid})"]
            note = "Q19 replay dropped. Keep Active Match Q19 (or assign staged replay card to Q19) -> both runs stay in Q19."

        elif drill_id == "dead_robot_tba":
            self.schedule_delay_minutes = 30
            q25_idx = QUAL_NUMBERS.index(25)
            q25_time = (
                self._schedule_anchor_utc
                - timedelta(minutes=25)
                + timedelta(minutes=q25_idx * 6 + self.schedule_delay_minutes)
            )
            vid = await self._deliver_field_video(
                camera_target, "Q25 DEAD ROBOT", q25_time, match_label="Q25", cart_client=cart_client
            )
            created = ["Optional TBA delay +30m", f"Q25 video only ({vid})"]
            note = "Only Q25 video dropped (no robot log). Set Active Match Q25 or assign via Staged Triage with TBA disabled."

        elif drill_id == "non_fms_test_run":
            self.generate_wpilog(None, now, enabled=True)
            self.generate_hoot(now, prefix="test")
            await asyncio.to_thread(
                self.generate_limelight_clip, self.ll_front_dir, "FRONT", "TEST RUN", now + timedelta(seconds=10)
            )
            created = ["Non-FMS enabled wpilog", "Test hoot", "Test LL clip"]
            note = "Test Run dropped -> saves under <year>_<Event>/Test_<stamp> (Local only), opens in AdvantageScope, stays OFF Drive & Debrief."

        elif drill_id == "back_to_back":
            t_q31 = now - timedelta(minutes=12)
            self.generate_wpilog("Q31", t_q31)
            self.generate_hoot(t_q31 + timedelta(seconds=10))
            v1 = await self._deliver_field_video(
                camera_target, "Q31", t_q31 + timedelta(seconds=25), match_label="Q31", cart_client=cart_client
            )
            self.generate_wpilog("Q38", now)
            self.generate_hoot(now + timedelta(seconds=10))
            v2 = await self._deliver_field_video(
                camera_target, "Q38", now + timedelta(seconds=25), match_label="Q38", cart_client=cart_client
            )
            created = [f"Q31 ({v1.name})", f"Q38 ({v2.name})"]
            note = "Q31 & Q38 pulled together -> verify Staged Triage separates them into two Run Cards for 1-tap assignment."

        elif drill_id == "disabled_boot_unsorted":
            self.generate_wpilog(None, now, enabled=False)
            created = ["Disabled 0s-enabled non-FMS wpilog"]
            note = "Disabled bench boot dropped -> auto-parks in _UNSORTED Vault (off Google Drive & Debrief)."

        elif drill_id == "pit_event_push":
            res = await self.push_active_event_from_pit(
                self.event_code, pit_client=pit_client, cart_client=cart_client
            )
            cart_ev = (res.get("cart_event") or {}).get("event_code")
            created = [f"Pit POST /api/event -> {self.event_code}"]
            if cart_ev:
                created.append(f"Cart GET /api/event -> {cart_ev}")
            note = (
                f"Active event {self.event_code} pushed to Pit"
                + (f"; Cart currently reports {cart_ev}." if cart_ev else "; dock Cart to verify propagation.")
            )

        elif drill_id == "field_recorder_lan_push":
            stamp = now.strftime("%Y%m%d_%H%M%S")
            side_name = f"{stamp}_{self.event_code}_Q42_field-side_sim00001.mp4"
            full_name = f"{stamp}_{self.event_code}_Q42_full-field_sim00002.mp4"
            target_mode = "cart_http" if self.cart_url else camera_target
            v_side = await self._deliver_field_video(
                target_mode,
                "Q42 FIELD-SIDE",
                now,
                filename=side_name,
                match_label="Q42",
                camera_view="Field-side",
                title_card_seconds=1.0,
                cart_client=cart_client,
            )
            v_full = await self._deliver_field_video(
                target_mode,
                "Q42 FULL FIELD",
                now + timedelta(seconds=1),
                filename=full_name,
                match_label="Q42",
                camera_view="Full field",
                title_card_seconds=1.0,
                cart_client=cart_client,
            )
            created = [f"Field-side ({v_side.name})", f"Full field ({v_full.name})"]
            note = (
                "Dual-angle Q42 clips pushed via POST /api/media/push with SHA-256 ACK verified."
                if self.cart_url
                else "Dual-angle Q42 clips staged locally (configure --cart-url to test LAN push ACK)."
            )

        elif drill_id == "mismatch_rescue":
            self.generate_wpilog("Q11", now)
            stale_ts = now - timedelta(minutes=25)
            vid = await self._deliver_field_video(
                camera_target,
                "Q11 MISMATCH",
                stale_ts,
                match_label="Q11",
                cart_client=cart_client,
            )
            created = ["Q11 wpilog (mismatched vs Active Q10)", f"Out-of-window video ({vid.name})"]
            note = "With Active Match set to Q10, confirm Q11 lands in Staged Triage without corrupting Q10; assign to Q11 or park to _UNSORTED."

        else:
            raise HTTPException(status_code=404, detail=f"Unknown drill: {drill_id}")

        self.last_drill = drill_id
        self.last_drill_note = note
        return {"drill_id": drill_id, "created": created, "note": note}

    def reset_drill_files(self) -> None:
        _safe_rm_contents(self.rio_dir)
        _safe_rm_contents(self.ll_front_dir)
        _safe_rm_contents(self.ll_back_dir)
        _safe_rm_contents(self.media_staging_dir)
        self.schedule_delay_minutes = 0
        self.playoffs_published = False
        self.tba_online = True
        self._schedule_anchor_utc = datetime.now(timezone.utc)
        self.last_drill = None
        self.last_drill_note = "Simulator reset"

    async def verify_live_stack(
        self,
        *,
        cart_client: httpx.AsyncClient | None = None,
        pit_client: httpx.AsyncClient | None = None,
        debrief_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "cart_online": False,
            "pit_online": False,
            "debrief_online": False,
            "checks": [],
            "cart_bundles": [],
            "pit_matches": [],
            "debrief_events": [],
            "mock_drive_files": [],
        }
        async with httpx.AsyncClient(timeout=3.0) as default_client:
            c_cli = cart_client or default_client
            p_cli = pit_client or default_client
            d_cli = debrief_client or default_client

            if self.cart_url:
                try:
                    health_resp = await c_cli.get(f"{self.cart_url}/api/health")
                    health = health_resp.json() if health_resp.status_code == 200 else {}
                    ev_resp = await c_cli.get(f"{self.cart_url}/api/event")
                    ev_info = ev_resp.json() if ev_resp.status_code == 200 else {}
                    st = (await c_cli.get(f"{self.cart_url}/api/status")).json()
                    bundles = (await c_cli.get(f"{self.cart_url}/api/bundles")).json()
                    staged_count = st.get("staged_file_count", 0)
                    staging_resp = await c_cli.get(f"{self.cart_url}/api/staging")
                    if staging_resp.status_code == 200:
                        staged_count = staging_resp.json().get("file_count", staged_count)
                    result["cart_online"] = True
                    result["cart_bundles"] = [
                        {
                            "bundle_id": b["bundle_id"],
                            "display_name": b["display_name"],
                            "files": len(b.get("files", [])),
                            "kind": b.get("bundle_kind", "match"),
                        }
                        for b in bundles
                    ]
                    session_info = st.get("session") or {}
                    empty_cart = sum(1 for b in bundles if not b.get("files"))
                    active_ev_code = ev_info.get("event_code") or st.get("event_code")
                    result["checks"].append(
                        {
                            "name": "Cart Hub Online & Active Event",
                            "ok": bool(active_ev_code),
                            "detail": (
                                f"Event={active_ev_code} · Match={session_info.get('display_name', 'UNSET')} · "
                                f"Staged={staged_count} · Unsorted={st.get('unsorted_file_count', 0)}"
                            ),
                        }
                    )
                    result["checks"].append(
                        {
                            "name": "Field Recorder LAN Push Ready (Cart)",
                            "ok": bool(health.get("media_push_supported")),
                            "detail": "POST /api/media/push available"
                            if health.get("media_push_supported")
                            else "Cart Hub does not advertise media_push_supported",
                        }
                    )
                    result["checks"].append(
                        {
                            "name": "No Ghost Empty Bundles (Cart)",
                            "ok": empty_cart == 0,
                            "detail": f"{empty_cart} empty bundles",
                        }
                    )
                except Exception as exc:
                    result["checks"].append(
                        {"name": "Cart Hub Reachable", "ok": False, "detail": str(exc)}
                    )

            if self.pit_url:
                try:
                    st = (await p_cli.get(f"{self.pit_url}/api/status")).json()
                    matches_resp = await p_cli.get(f"{self.pit_url}/api/matches?include_unsorted=true")
                    if matches_resp.status_code == 403:
                        matches_resp = await p_cli.get(f"{self.pit_url}/api/matches")
                    matches = matches_resp.json()
                    result["pit_online"] = True
                    result["pit_matches"] = [
                        {
                            "bundle_id": m["bundle_id"],
                            "display_name": m["display_name"],
                            "files": len(m.get("files", [])),
                            "drive": m.get("sync_state", {}).get("google_drive"),
                            "approval": m.get("drive_approval", "auto"),
                        }
                        for m in matches
                    ]
                    leaked = [
                        m["bundle_id"]
                        for m in matches
                        if (
                            m.get("bundle_kind") in ("unsorted", "staged", "test", "pending")
                            or m.get("drive_approval") in ("local_only", "pending_review")
                        )
                        and m.get("sync_state", {}).get("google_drive") == "complete"
                    ]
                    result["checks"].append(
                        {
                            "name": "Pit Agent Online & Active Event",
                            "ok": bool(st.get("active_event_code")),
                            "detail": (
                                f"Event={st.get('active_event_code')} · Needs Review={st.get('needs_review_count', 0)} · "
                                f"Test Runs={st.get('local_only_count', 0)} · Unsorted={st.get('unsorted_file_count', 0)}"
                            ),
                        }
                    )
                    result["checks"].append(
                        {
                            "name": "Drive Gate (No Unapproved Uploads)",
                            "ok": len(leaked) == 0,
                            "detail": "Clean" if not leaked else f"Leaked: {leaked}",
                        }
                    )
                except Exception as exc:
                    result["checks"].append(
                        {"name": "Pit Agent Reachable", "ok": False, "detail": str(exc)}
                    )

            if self.debrief_url:
                try:
                    d_health = (await d_cli.get(f"{self.debrief_url}/api/health")).json()
                    d_events_resp = (await d_cli.get(f"{self.debrief_url}/api/events")).json()
                    d_events = d_events_resp.get("events", [])
                    leaked_debrief: list[str] = []
                    for ev_item in d_events:
                        ev_dir = str(ev_item.get("event_dir") or "")
                        if ev_dir in ("_UNSORTED", "_STAGING", "UNMATCHED"):
                            leaked_debrief.append(ev_dir)
                            continue
                        ev_matches_resp = await d_cli.get(
                            f"{self.debrief_url}/api/events/{ev_dir}/matches"
                        )
                        if ev_matches_resp.status_code == 200:
                            for dm in ev_matches_resp.json().get("matches", []):
                                bid = str(dm.get("bundle_id") or "")
                                if "_Test_" in bid or bid.startswith(("_UNSORTED", "_STAGING")):
                                    leaked_debrief.append(bid)
                    result["debrief_online"] = True
                    result["debrief_events"] = d_events
                    result["checks"].append(
                        {
                            "name": "Debrief Laptop Online (Match-Only Filter)",
                            "ok": len(leaked_debrief) == 0,
                            "detail": (
                                f"v{d_health.get('version')} · {len(d_events)} event(s) · Match-only clean"
                                if not leaked_debrief
                                else f"Leaked non-match bundles on Debrief: {leaked_debrief}"
                            ),
                        }
                    )
                except Exception as exc:
                    result["checks"].append(
                        {"name": "Debrief Laptop Reachable", "ok": False, "detail": str(exc)}
                    )

        if self.mock_drive_dir and self.mock_drive_dir.exists():
            drive_files = [
                str(p.relative_to(self.mock_drive_dir)).replace("\\", "/")
                for p in sorted(self.mock_drive_dir.rglob("*"))
                if p.is_file()
            ]
            leaked_dirs = [
                rel
                for rel in drive_files
                if any(part in ("_UNSORTED", "_STAGING", "UNMATCHED") for part in Path(rel).parts)
            ]
            result["mock_drive_files"] = drive_files
            result["checks"].append(
                {
                    "name": "Local Mock Drive (FRC_MatchData_TEST)",
                    "ok": len(leaked_dirs) == 0,
                    "detail": (
                        f"{len(drive_files)} uploaded files"
                        if not leaked_dirs
                        else f"Leaked non-match paths: {leaked_dirs}"
                    ),
                }
            )

        return result


DIRECTOR_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Team 118 MARS · Competition Simulator</title>
<style>
  body { margin:0; font-family: system-ui, -apple-system, sans-serif; background:#0a0a0a; color:#f5f5f5; padding:24px; }
  .wrap { max-width:1200px; margin:0 auto; display:flex; flex-direction:column; gap:20px; }
  .card { background:#181818; border:1px solid #333; border-radius:14px; padding:18px; }
  .row { display:flex; flex-wrap:wrap; align-items:center; gap:10px; justify-content:space-between; }
  h1,h2,h3 { margin:0; }
  button { cursor:pointer; border:1px solid #444; background:#262626; color:#f5f5f5; padding:10px 14px; border-radius:10px; font-weight:600; font-size:14px; }
  button:hover { background:#333; }
  button.primary { background:#d4a017; color:#0a0a0a; border-color:#d4a017; font-weight:700; }
  button.danger { background:#c8102e; color:#fff; border-color:#c8102e; }
  button.ok { background:#1fa34a; color:#fff; border-color:#1fa34a; }
  select { background:#111; color:#f5f5f5; border:1px solid #444; padding:10px; border-radius:10px; font-size:14px; }
  .grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(320px, 1fr)); gap:14px; }
  .drill { background:#121212; border:1px solid #2c2c2c; border-radius:12px; padding:14px; display:flex; flex-direction:column; justify-content:space-between; gap:10px; }
  .muted { color:#a3a3a3; font-size:13px; line-height:1.4; }
  .mono { font-family: ui-monospace, Consolas, monospace; font-size:12px; color:#d4d4d4; }
  .pill { display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; border:1px solid #444; }
</style>
</head>
<body>
<div class="wrap">
  <div class="card row">
    <div>
      <h1>Team 118 MARS · Competition-in-a-Box (v1.2+)</h1>
      <div class="muted" id="subline">Loading simulator status…</div>
    </div>
    <div class="row">
      <button id="btn-robot" onclick="toggleRobot()">Robot Tether: OFF</button>
      <button id="btn-debrief" onclick="toggleDebrief()">Debrief Tablet: OFF</button>
      <button id="btn-tba" onclick="toggleTba()">Optional TBA API: ON</button>
      <button id="btn-reallogs" onclick="toggleRealLogs()">Logs: REAL</button>
      <button class="danger" onclick="resetSim()">Reset Drill</button>
    </div>
  </div>

  <div class="card row">
    <div class="row">
      <label class="muted">Field Video Target:</label>
      <select id="camera-target"></select>
      <button onclick="refreshStatus()">Refresh USB Drives</button>
    </div>
    <div class="row">
      <button onclick="setDelay(15)">TBA +15m</button>
      <button onclick="setDelay(30)">TBA +30m</button>
      <button onclick="setDelay(0)">Reset Delay</button>
      <button onclick="togglePlayoffs()" id="btn-playoffs">Publish Playoffs</button>
      <button onclick="pushPitEvent()">Push Event from Pit</button>
      <button class="primary" onclick="verifyStack()">Check Cart &amp; Pit Now</button>
    </div>
  </div>

  <div class="card">
    <div class="row">
      <div id="last-note" class="mono">Ready.</div>
    </div>
    <div id="verify-out" style="margin-top:12px" class="mono"></div>
  </div>

  <div class="grid" id="drills-grid"></div>
</div>
<script>
let simState = null;
async function api(path, body) {
  const r = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return r.json();
}
async function refreshStatus() {
  simState = await api('/api/sim/status');
  document.getElementById('subline').textContent =
    `Event ${simState.event_code} · RIO :${simState.rio_port} · LL :${simState.ll_front_port}/:${simState.ll_back_port} · Delay ${simState.schedule_delay_minutes}m · FFmpeg ${simState.has_ffmpeg ? 'OK' : 'Mock'}`;
  const bRob = document.getElementById('btn-robot');
  bRob.textContent = `Robot Tether: ${simState.robot_connected ? 'CONNECTED' : 'OFF'}`;
  bRob.className = simState.robot_connected ? 'ok' : '';
  const bDeb = document.getElementById('btn-debrief');
  bDeb.textContent = `Debrief Tablet: ${simState.debrief_connected ? 'DOCKED' : 'OFF'}`;
  bDeb.className = simState.debrief_connected ? 'ok' : '';
  const bTba = document.getElementById('btn-tba');
  bTba.textContent = `Optional TBA API: ${simState.tba_online ? 'ONLINE' : 'OFFLINE (503)'}`;
  bTba.className = simState.tba_online ? 'ok' : 'danger';
  document.getElementById('btn-reallogs').textContent = `Logs: ${simState.use_real_logs ? 'REAL .wpilog' : 'Synthetic'}`;
  document.getElementById('btn-playoffs').textContent = simState.playoffs_published ? 'Playoffs: PUBLISHED' : 'Publish Playoffs';
  document.getElementById('last-note').textContent = simState.last_drill_note || 'Ready.';

  const sel = document.getElementById('camera-target');
  const prev = sel.value;
  sel.innerHTML = '';
  for (const u of simState.usb_targets) {
    const o = document.createElement('option');
    o.value = u.id; o.textContent = u.label; sel.appendChild(o);
  }
  const oStg = document.createElement('option');
  oStg.value = 'staging'; oStg.textContent = 'Local Staging Folder'; sel.appendChild(oStg);
  if (simState.cart_url) {
    const oHttp = document.createElement('option');
    oHttp.value = 'cart_http'; oHttp.textContent = 'Push Directly to Cart (/api/media/push + SHA-256)'; sel.appendChild(oHttp);
  }
  if (prev) sel.value = prev;

  const grid = document.getElementById('drills-grid');
  grid.innerHTML = '';
  for (const d of simState.drills) {
    const el = document.createElement('div');
    el.className = 'drill';
    el.innerHTML = `
      <div>
        <h3>${d.title}</h3>
        <p class="muted">${d.summary}</p>
        <p class="muted"><strong>Crew:</strong> ${d.crew_steps}</p>
      </div>
      <button class="primary" onclick="runDrill('${d.id}')">Run Drill</button>
    `;
    grid.appendChild(el);
  }
}
async function toggleRobot() {
  await api(simState.robot_connected ? '/api/sim/robot/disconnect' : '/api/sim/robot/connect', {});
  await refreshStatus();
}
async function toggleDebrief() {
  await api(simState.debrief_connected ? '/api/sim/debrief/disconnect' : '/api/sim/debrief/connect', {});
  await refreshStatus();
}
async function toggleTba() {
  await api('/api/sim/tba/toggle', {enabled: !simState.tba_online});
  await refreshStatus();
}
async function toggleRealLogs() {
  await api('/api/sim/mode', {use_real_logs: !simState.use_real_logs});
  await refreshStatus();
}
async function setDelay(m) {
  await api('/api/sim/tba/delay', {minutes: m});
  await refreshStatus();
}
async function togglePlayoffs() {
  await api('/api/sim/tba/playoffs', {enabled: !simState.playoffs_published});
  await refreshStatus();
}
async function pushPitEvent() {
  const res = await api('/api/sim/pit/push-event', {});
  document.getElementById('last-note').textContent = 'Pushed Pit event: ' + JSON.stringify(res);
}
async function runDrill(id) {
  const target = document.getElementById('camera-target').value || 'staging';
  const res = await api('/api/sim/drill/' + id, {camera_target: target});
  document.getElementById('last-note').textContent = res.note + ' | Created: ' + (res.created || []).join(', ');
}
async function resetSim() {
  await api('/api/sim/reset', {});
  await refreshStatus();
}
async function verifyStack() {
  const v = await api('/api/sim/verify');
  const lines = (v.checks || []).map(c => `[${c.ok ? 'PASS' : 'FAIL'}] ${c.name}: ${c.detail}`);
  document.getElementById('verify-out').innerText = lines.join('\\n');
}
refreshStatus();
</script>
</body>
</html>"""


def create_sim_app(sim: CompetitionSimulator, *, auto_connect_robot: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if auto_connect_robot:
            await sim.set_robot_connected(True)
        try:
            yield
        finally:
            await sim.set_debrief_connected(False)
            await sim.set_robot_connected(False)

    app = FastAPI(title="Team 118 MARS Competition Simulator", lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse)
    async def director_ui() -> str:
        return DIRECTOR_HTML

    # ── Fake Blue Alliance v3 API ──────────────────────────────────────────
    @app.get("/api/v3/team/frc{team_num}/events/{year}/simple")
    async def tba_team_events(team_num: int, year: int) -> list[dict[str, Any]]:
        if not sim.tba_online:
            raise HTTPException(status_code=503, detail="Simulated TBA offline")
        return sim.build_tba_events(year)

    @app.get("/api/v3/team/frc{team_num}/event/{event_key}/matches/simple")
    async def tba_team_event_matches(team_num: int, event_key: str) -> list[dict[str, Any]]:
        if not sim.tba_online:
            raise HTTPException(status_code=503, detail="Simulated TBA offline")
        return sim.build_tba_matches(event_key)

    # ── Director Console API ───────────────────────────────────────────────
    @app.get("/api/sim/status")
    async def sim_status() -> dict[str, Any]:
        return {
            "team_number": sim.team_number,
            "event_code": sim.event_code,
            "rio_port": sim.rio_port,
            "ll_front_port": sim.ll_front_port,
            "ll_back_port": sim.ll_back_port,
            "robot_connected": sim.robot_connected,
            "debrief_connected": sim.debrief_connected,
            "tba_online": sim.tba_online,
            "schedule_delay_minutes": sim.schedule_delay_minutes,
            "playoffs_published": sim.playoffs_published,
            "use_real_logs": sim.use_real_logs,
            "has_real_logs": sim.real_logs_dir is not None,
            "has_ffmpeg": sim.has_ffmpeg(),
            "cart_url": sim.cart_url,
            "pit_url": sim.pit_url,
            "debrief_url": sim.debrief_url,
            "last_drill": sim.last_drill,
            "last_drill_note": sim.last_drill_note,
            "usb_targets": list_removable_usb_targets(),
            "drills": DRILL_CATALOG,
        }

    @app.post("/api/sim/robot/connect")
    async def connect_robot() -> dict[str, bool]:
        return {"robot_connected": await sim.set_robot_connected(True)}

    @app.post("/api/sim/robot/disconnect")
    async def disconnect_robot() -> dict[str, bool]:
        return {"robot_connected": await sim.set_robot_connected(False)}

    @app.post("/api/sim/debrief/connect")
    async def connect_debrief() -> dict[str, bool]:
        return {"debrief_connected": await sim.set_debrief_connected(True)}

    @app.post("/api/sim/debrief/disconnect")
    async def disconnect_debrief() -> dict[str, bool]:
        return {"debrief_connected": await sim.set_debrief_connected(False)}

    @app.post("/api/sim/tba/toggle")
    async def toggle_tba(body: ToggleRequest) -> dict[str, bool]:
        sim.tba_online = body.enabled
        return {"tba_online": sim.tba_online}

    @app.post("/api/sim/tba/delay")
    async def set_delay(body: DelayRequest) -> dict[str, int]:
        sim.schedule_delay_minutes = body.minutes
        return {"schedule_delay_minutes": sim.schedule_delay_minutes}

    @app.post("/api/sim/tba/playoffs")
    async def set_playoffs(body: ToggleRequest) -> dict[str, bool]:
        sim.playoffs_published = body.enabled
        return {"playoffs_published": sim.playoffs_published}

    @app.post("/api/sim/pit/push-event")
    async def push_pit_event() -> dict[str, Any]:
        return await sim.push_active_event_from_pit(sim.event_code)

    @app.post("/api/sim/mode")
    async def set_mode(body: dict[str, bool]) -> dict[str, bool]:
        if "use_real_logs" in body:
            sim.use_real_logs = bool(body["use_real_logs"]) and sim.real_logs_dir is not None
        return {"use_real_logs": sim.use_real_logs}

    @app.post("/api/sim/drill/{drill_id}")
    async def run_drill(drill_id: str, body: DrillRequest | None = None) -> dict[str, Any]:
        target = body.camera_target if body else "staging"
        return await sim.run_drill(drill_id, camera_target=target)

    @app.post("/api/sim/reset")
    async def reset_sim() -> dict[str, str]:
        sim.reset_drill_files()
        return {"status": "reset"}

    @app.get("/api/sim/verify")
    async def verify_sim() -> dict[str, Any]:
        return await sim.verify_live_stack()

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Team 118 MARS Competition-in-a-Box Simulator")
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--real-logs-dir", type=Path, default=DEFAULT_REAL_LOGS_DIR)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--rio-port", type=int, default=2222)
    parser.add_argument("--ll-front-port", type=int, default=5801)
    parser.add_argument("--ll-back-port", type=int, default=5802)
    parser.add_argument("--cart-url", default=None)
    parser.add_argument("--pit-url", default=None)
    parser.add_argument("--debrief-url", default=None)
    parser.add_argument("--mock-drive-dir", type=Path, default=None)
    parser.add_argument("--connect-robot", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sim = CompetitionSimulator(
        work_dir=args.work_dir,
        real_logs_dir=args.real_logs_dir,
        rio_host=args.host,
        rio_port=args.rio_port,
        ll_front_port=args.ll_front_port,
        ll_back_port=args.ll_back_port,
        cart_url=args.cart_url,
        pit_url=args.pit_url,
        debrief_url=args.debrief_url,
        mock_drive_dir=args.mock_drive_dir,
    )
    app = create_sim_app(sim, auto_connect_robot=args.connect_robot)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
