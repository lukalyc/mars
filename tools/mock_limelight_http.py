"""Mock Limelight HTTP Rewind API server (`:5801`) with optional flush simulation."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response


class MockLimelightApp:
    """Builds a FastAPI app mimicking Limelight Rewind REST endpoints."""

    def __init__(self, recordings_dir: Path, simulate_flush_seconds: float = 0.0) -> None:
        self.recordings_dir = Path(recordings_dir)
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self.simulate_flush_seconds = simulate_flush_seconds
        self._first_seen: dict[str, float] = {}
        self._file_signatures: dict[str, tuple[int, int, int, int, int]] = {}
        self.app = self._build_app()

    def _effective_size(
        self, file_path: Path, st: os.stat_result | None = None
    ) -> int:
        if st is None:
            st = file_path.stat()
        full_size = st.st_size
        if self.simulate_flush_seconds <= 0:
            return full_size
        sig = (
            st.st_ino,
            st.st_mtime_ns,
            st.st_ctime_ns,
            getattr(st, "st_birthtime_ns", 0),
            st.st_size,
        )
        now = time.monotonic()
        # Track simulated flush clock per filename & stat signature so unpolled delete+recreate resets
        if self._file_signatures.get(file_path.name) != sig:
            self._file_signatures[file_path.name] = sig
            self._first_seen[file_path.name] = now
        first_seen = self._first_seen[file_path.name]
        elapsed = now - first_seen
        if elapsed >= self.simulate_flush_seconds:
            return full_size
        fraction = max(0.25, min(0.95, elapsed / self.simulate_flush_seconds))
        return max(1024, int(full_size * fraction))

    def _collect_recordings(self) -> list[dict[str, Any]]:
        avi_files = sorted(self.recordings_dir.glob("*.avi"))
        current_names = {p.name for p in avi_files}
        for stale_name in [k for k in self._first_seen if k not in current_names]:
            self._first_seen.pop(stale_name, None)
            self._file_signatures.pop(stale_name, None)

        entries: list[dict[str, Any]] = []
        for avi_path in avi_files:
            try:
                st = avi_path.stat()
            except FileNotFoundError:
                self._first_seen.pop(avi_path.name, None)
                self._file_signatures.pop(avi_path.name, None)
                continue
            stem = avi_path.stem
            manifest_name = f"{stem}_manifest.jsonl"
            bootlog_name = f"{stem}_bootlog.txt.gz"
            manifest_path = self.recordings_dir / manifest_name
            has_manifest = manifest_path.is_file()
            has_bootlog = (self.recordings_dir / bootlog_name).is_file()
            video_size = self._effective_size(avi_path, st=st)
            try:
                manifest_size = manifest_path.stat().st_size if has_manifest else 0
            except FileNotFoundError:
                has_manifest = False
                manifest_size = 0
            entries.append(
                {
                    "name": avi_path.name,
                    "video": avi_path.name,
                    "manifest": manifest_name if has_manifest else None,
                    "bootlog": bootlog_name if has_bootlog else None,
                    "size": video_size + manifest_size,
                    "video_size": video_size,
                }
            )
        return entries

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="Mock Limelight Rewind API")

        @app.get("/recording-list")
        async def recording_list() -> list[dict[str, Any]]:
            return [
                {
                    "video": item["video"],
                    "manifest": item["manifest"],
                    "bootlog": item["bootlog"],
                    "size": item["video_size"],
                }
                for item in self._collect_recordings()
            ]

        @app.get("/videolist")
        async def videolist() -> list[dict[str, Any]]:
            return [{"name": item["name"], "size": item["size"]} for item in self._collect_recordings()]

        @app.get("/recording/{filename}")
        async def download_recording(filename: str) -> Response:
            target = (self.recordings_dir / filename).resolve()
            if target.parent != self.recordings_dir.resolve() or not target.is_file():
                raise HTTPException(status_code=404, detail="Recording not found")
            data = target.read_bytes()
            return Response(content=data, media_type="application/octet-stream")

        return app


class MockLimelightServer:
    """Thread-backed mock Limelight HTTP server for automated integration tests."""

    def __init__(
        self,
        recordings_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        simulate_flush_seconds: float = 0.0,
    ) -> None:
        self.recordings_dir = Path(recordings_dir)
        self.host = host
        self.port = port or self._find_free_port(host)
        self.helper = MockLimelightApp(self.recordings_dir, simulate_flush_seconds=simulate_flush_seconds)
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @staticmethod
    def _find_free_port(host: str) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            return int(sock.getsockname()[1])

    async def start(self) -> int:
        config = uvicorn.Config(
            self.helper.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        for _ in range(50):
            if self._server.started:
                break
            await asyncio.sleep(0.05)
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    async def __aenter__(self) -> MockLimelightServer:
        await self.start()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.stop()


def seed_sample_recordings(recordings_dir: Path, clip_name: str = "recording_0042") -> None:
    """Seed a synthetic .avi + _manifest.jsonl pair for testing."""
    recordings_dir.mkdir(parents=True, exist_ok=True)
    avi_path = recordings_dir / f"{clip_name}.avi"
    if not avi_path.exists():
        # Minimal RIFF/AVI-prefixed test payload
        avi_path.write_bytes(b"RIFF\x24\x00\x00\x00AVI " + b"\xab" * 64_000)

    manifest_path = recordings_dir / f"{clip_name}_manifest.jsonl"
    if not manifest_path.exists():
        lines = [
            json.dumps({"frame": i, "ts_ms": i * 33, "tv": 1, "tx": 0.5 * i})
            for i in range(10)
        ]
        manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock FRC Limelight HTTP Rewind Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5801)
    parser.add_argument("--recordings-dir", default="./data/mock_limelight")
    parser.add_argument("--simulate-flush-seconds", type=float, default=0.0)
    parser.add_argument("--seed", action="store_true")
    args = parser.parse_args()

    rec_dir = Path(args.recordings_dir)
    if args.seed:
        seed_sample_recordings(rec_dir)
    app_helper = MockLimelightApp(rec_dir, simulate_flush_seconds=args.simulate_flush_seconds)
    uvicorn.run(app_helper.app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
