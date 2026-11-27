"""Smoke tests for local roboRIO SFTP and Limelight HTTP simulators."""

from __future__ import annotations

import asyncio
from pathlib import Path

import asyncssh
import httpx
import pytest

from tools.mock_limelight_http import MockLimelightServer, seed_sample_recordings
from tools.mock_roborio_sftp import MockRoboRioServer, seed_sample_logs


@pytest.mark.asyncio
async def test_mock_roborio_sftp_serves_logs(tmp_path: Path) -> None:
    logs_dir = tmp_path / "rio_logs"
    seed_sample_logs(logs_dir)

    async with MockRoboRioServer(logs_dir=logs_dir) as srv:
        async with asyncssh.connect(
            srv.host,
            port=srv.port,
            username="lvuser",
            password="",
            known_hosts=None,
        ) as conn:
            async with conn.start_sftp_client() as sftp:
                entries = await sftp.listdir("/U/logs")
                assert "FRC_20260329_143001_TXMAN_Q42.wpilog" in entries
                data = bytearray()
                async with sftp.open("/U/logs/FRC_20260329_143001_TXMAN_Q42.wpilog", "rb") as f:
                    chunk = await f.read(4096)
                    data.extend(chunk)
                assert data.startswith(b"WPILOG")


@pytest.mark.asyncio
async def test_mock_limelight_flush_and_download(tmp_path: Path) -> None:
    rec_dir = tmp_path / "ll"
    seed_sample_recordings(rec_dir, clip_name="recording_0042")
    full_size = (rec_dir / "recording_0042.avi").stat().st_size

    async with MockLimelightServer(recordings_dir=rec_dir, simulate_flush_seconds=0.35) as srv:
        base_url = f"http://{srv.host}:{srv.port}"
        async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
            r1 = await client.get("/recording-list")
            assert r1.status_code == 200
            initial_size = r1.json()[0]["size"]
            assert initial_size < full_size

            await asyncio.sleep(0.45)
            r2 = await client.get("/recording-list")
            assert r2.status_code == 200
            assert r2.json()[0]["size"] == full_size

            dl = await client.get("/recording/recording_0042.avi")
            assert dl.status_code == 200
            assert len(dl.content) == full_size
            assert dl.content.startswith(b"RIFF")
