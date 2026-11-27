"""Mock roboRIO SSH/SFTP server serving `/U/logs` from a local directory.

Supports programmatic start/stop inside pytest as well as standalone CLI use.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path

import asyncssh

logger = logging.getLogger(__name__)


class _RoboRioSftpHandler(asyncssh.SFTPServer):
    """Map SFTP requests under /U/logs and /home/lvuser/logs to a local directory."""

    def __init__(self, chan: asyncssh.SSHServerChannel, logs_dir: Path) -> None:
        self._logs_dir = logs_dir.resolve()
        super().__init__(chan, chroot=str(self._logs_dir))

    def map_path(self, path: bytes) -> bytes:
        decoded = path.decode("utf-8", errors="replace").replace("\\", "/")
        for prefix in ("/U/logs", "/home/lvuser/logs", "/media/sda1/logs"):
            if decoded == prefix:
                return super().map_path(b"/")
            if decoded.startswith(prefix + "/"):
                rel = decoded[len(prefix) :]
                return super().map_path(rel.encode("utf-8"))
        return super().map_path(path)


class _RoboRioSshServer(asyncssh.SSHServer):
    """Permissive SSH server mimicking roboRIO `lvuser` (blank password)."""

    def connection_made(self, conn: asyncssh.SSHServerConnection) -> None:
        logger.debug("Mock roboRIO connection from %s", conn.get_extra_info("peername"))

    def begin_auth(self, username: str) -> bool:
        return username != "lvuser"

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username == "lvuser" and password == ""


class MockRoboRioServer:
    """Async context-manageable mock roboRIO SFTP server."""

    def __init__(self, logs_dir: Path, host: str = "127.0.0.1", port: int = 0) -> None:
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.requested_port = port
        self.port: int = port
        self._server: asyncssh.SSHAcceptor | None = None

    async def start(self) -> int:
        host_key = asyncssh.generate_private_key("ssh-ed25519")
        self._server = await asyncssh.create_server(
            _RoboRioSshServer,
            self.host,
            self.requested_port,
            server_host_keys=[host_key],
            sftp_factory=lambda chan: _RoboRioSftpHandler(chan, self.logs_dir),
            allow_scp=True,
        )
        sockets = self._server.sockets
        if sockets:
            self.port = sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> MockRoboRioServer:
        await self.start()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.stop()


def seed_sample_logs(logs_dir: Path) -> list[Path]:
    """Create realistic Team 118 mock .wpilog files (safe fake payloads, never touches real archive)."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    samples = {
        "FRC_20260329_143001_TXMAN_Q42.wpilog": 120_000,
        "FRC_20260321_195500_TXHOU_E11.wpilog": 140_000,
        "FRC_20260626_213946_TXHOU1_Q23.wpilog": 95_000,
        "FRC_20260626_214023_TXHOU1_Q23.wpilog": 110_000,
        "FRC_20260320_140215.wpilog": 80_000,
        "FRC_20260329_140100.wpilog": 12_000,  # Boot stub (< 50 KB)
    }
    created: list[Path] = []
    header = b"WPILOG\x00\x01\x00\x00\x00\x00"
    for name, size in samples.items():
        path = logs_dir / name
        if not path.exists():
            payload = header + os.urandom(max(0, size - len(header)))
            path.write_bytes(payload)
        created.append(path)
    return created


async def _run_cli(args: argparse.Namespace) -> None:
    logs_dir = Path(args.logs_dir)
    if args.seed:
        seed_sample_logs(logs_dir)
    async with MockRoboRioServer(logs_dir=logs_dir, host=args.host, port=args.port) as srv:
        print(f"Mock roboRIO SFTP listening on {args.host}:{srv.port} serving {logs_dir.resolve()}")
        print("Connect with username='lvuser', password='' at /U/logs")
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock FRC roboRIO SFTP Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=2222)
    parser.add_argument("--logs-dir", default="./data/mock_roborio_logs")
    parser.add_argument("--seed", action="store_true", help="Seed sample Team 118 .wpilog files")
    args = parser.parse_args()
    try:
        asyncio.run(_run_cli(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
