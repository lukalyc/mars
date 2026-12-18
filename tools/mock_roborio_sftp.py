"""Mock roboRIO SSH/SFTP server serving `/U/logs` and `/U/ctre-logs` from local directories.

Supports programmatic start/stop inside pytest as well as standalone CLI use.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import posixpath
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import asyncssh

logger = logging.getLogger(__name__)


def _local_path_to_sftp_bytes(path: Path) -> bytes:
    raw = os.fsencode(str(path))
    if sys.platform == "win32":
        raw = raw.replace(b"\\", b"/")
        if raw[:1] != b"/" and raw[1:2] == b":":
            raw = b"/" + raw
    return raw


def _sftp_bytes_to_local_path(path: bytes) -> Path:
    if sys.platform == "win32":
        text = os.fsdecode(path)
        if text[:1] == "/" and text[2:3] == ":":
            text = text[1:]
        return Path(text.replace("/", "\\"))
    return Path(os.fsdecode(path))


class _RoboRioSftpHandler(asyncssh.SFTPServer):
    """Map SFTP requests for WPILib and CTRE log paths without triple-listing."""

    def __init__(
        self,
        chan: asyncssh.SSHServerChannel,
        logs_dir: Path,
        ctre_logs_dir: Path | None = None,
        empty_root: Path | None = None,
    ) -> None:
        super().__init__(chan, chroot=None)
        self._logs_dir = logs_dir.resolve()
        self._empty_root = (empty_root or self._logs_dir).resolve()
        self._mounts: list[tuple[str, Path]] = [("/U/logs", self._logs_dir)]

        if ctre_logs_dir is not None:
            ctre_target = ctre_logs_dir.resolve()
        elif (self._logs_dir / "ctre-logs").is_dir():
            ctre_target = (self._logs_dir / "ctre-logs").resolve()
        else:
            ctre_target = self._sub_empty("u_ctre")
        self._mounts.append(("/U/ctre-logs", ctre_target))

        self._mounts.extend(
            [
                ("/home/lvuser/logs", self._sub_empty("lvuser_logs")),
                ("/media/sda1/logs", self._sub_empty("sda1_logs")),
                ("/home/lvuser/ctre-logs", self._sub_empty("lvuser_ctre")),
                ("/media/sda1/ctre-logs", self._sub_empty("sda1_ctre")),
            ]
        )
        # Exact virtual parent directories needed by asyncssh SFTP scandir's '..' lstat
        self._virtual_parents: dict[str, Path] = {
            "/": self._sub_empty("v_root"),
            "/U": self._sub_empty("v_u"),
            "/home": self._sub_empty("v_home"),
            "/home/lvuser": self._sub_empty("v_lvuser"),
            "/media": self._sub_empty("v_media"),
            "/media/sda1": self._sub_empty("v_sda1"),
        }

    def _sub_empty(self, name: str) -> Path:
        p = self._empty_root / name
        p.mkdir(parents=True, exist_ok=True)
        return p.resolve()

    def map_path(self, path: bytes) -> bytes:
        decoded = path.decode("utf-8", errors="replace").replace("\\", "/")
        if "\x00" in decoded:
            raise asyncssh.SFTPNoSuchFile("File not found")

        raw_parts = [part for part in decoded.split("/") if part not in ("", ".")]

        # Virtual root & parent directories (never allow '..' to escape or jump across paths)
        if not raw_parts or raw_parts == [".."]:
            return _local_path_to_sftp_bytes(self._virtual_parents["/"])

        raw_virtual = "/" + "/".join(raw_parts)
        if raw_virtual in self._virtual_parents:
            return _local_path_to_sftp_bytes(self._virtual_parents[raw_virtual])

        # Single trailing '..' on a virtual parent (needed by asyncssh SFTPServer.scandir)
        if raw_parts[-1] == ".." and ".." not in raw_parts[:-1]:
            parent_virtual = "/" + "/".join(raw_parts[:-1])
            if parent_virtual in self._virtual_parents:
                grandparent = posixpath.dirname(parent_virtual)
                return _local_path_to_sftp_bytes(self._virtual_parents[grandparent])

        # Match virtual mount prefix BEFORE resolving any '..' segments
        mounts_by_virtual_depth = sorted(
            self._mounts,
            key=lambda item: len([p for p in item[0].split("/") if p]),
            reverse=True,
        )
        for prefix, root in mounts_by_virtual_depth:
            mount_parts = [p for p in prefix.split("/") if p]
            if raw_parts[: len(mount_parts)] != mount_parts:
                continue
            rel_parts = raw_parts[len(mount_parts) :]
            if not rel_parts:
                return _local_path_to_sftp_bytes(root)
            # Single trailing '..' on mount root itself maps to virtual parent for scandir lstat
            if rel_parts == [".."]:
                parent_prefix = "/" + "/".join(mount_parts[:-1])
                vdir = self._virtual_parents.get(parent_prefix)
                if vdir is not None:
                    return _local_path_to_sftp_bytes(vdir)
                raise asyncssh.SFTPNoSuchFile("File not found")

            cur = root
            for part in rel_parts:
                if part == "..":
                    if cur == root or not cur.is_dir():
                        raise asyncssh.SFTPNoSuchFile("File not found")
                    cur = cur.parent.resolve()
                else:
                    cur = (cur / part).resolve()
                if cur != root and not cur.is_relative_to(root):
                    raise asyncssh.SFTPNoSuchFile("File not found")
            return _local_path_to_sftp_bytes(cur)

        raise asyncssh.SFTPNoSuchFile("File not found")

    def reverse_map_path(self, path: bytes) -> bytes:
        local = _sftp_bytes_to_local_path(path).resolve()
        for prefix, vdir in self._virtual_parents.items():
            if local == vdir:
                return prefix.encode("utf-8")
        # Prefer the deepest/most-specific mount root (e.g. /U/ctre-logs before /U/logs when nested)
        for prefix, root in sorted(
            self._mounts,
            key=lambda item: len(item[1].parts),
            reverse=True,
        ):
            if local == root:
                return prefix.encode("utf-8")
            if local.is_relative_to(root):
                rel = local.relative_to(root).as_posix()
                return f"{prefix}/{rel}".encode("utf-8")
        raise asyncssh.SFTPNoSuchFile("File not found")

    def _mount_root_for_local(self, local: Path) -> Path | None:
        if local in self._virtual_parents.values():
            return None
        for _prefix, root in sorted(
            self._mounts,
            key=lambda item: len(item[1].parts),
            reverse=True,
        ):
            if local == root or local.is_relative_to(root):
                return root
        return None

    async def scandir(self, path: bytes) -> AsyncIterator[asyncssh.SFTPName]:
        mapped = _sftp_bytes_to_local_path(self.map_path(path)).resolve()
        mount_root = self._mount_root_for_local(mapped)
        async for entry in super().scandir(path):
            fname = os.fsdecode(entry.filename)
            if fname in (".", ".."):
                yield entry
                continue
            if mount_root is not None:
                target = (mapped / fname).resolve()
                if target != mount_root and not target.is_relative_to(mount_root):
                    continue
            yield entry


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

    def __init__(
        self,
        logs_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        ctre_logs_dir: Path | None = None,
    ) -> None:
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.ctre_logs_dir = Path(ctre_logs_dir) if ctre_logs_dir is not None else None
        if self.ctre_logs_dir is not None:
            self.ctre_logs_dir.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.requested_port = port
        self.port: int = port
        self._server: asyncssh.SSHAcceptor | None = None
        self._empty_tmpdir: tempfile.TemporaryDirectory[str] | None = None

    async def start(self) -> int:
        self._empty_tmpdir = tempfile.TemporaryDirectory(prefix="mock_rio_empty_")
        empty_root = Path(self._empty_tmpdir.name)
        host_key = asyncssh.generate_private_key("ssh-ed25519")
        self._server = await asyncssh.create_server(
            _RoboRioSshServer,
            self.host,
            self.requested_port,
            server_host_keys=[host_key],
            sftp_factory=lambda chan: _RoboRioSftpHandler(
                chan,
                self.logs_dir,
                ctre_logs_dir=self.ctre_logs_dir,
                empty_root=empty_root,
            ),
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
        if self._empty_tmpdir is not None:
            self._empty_tmpdir.cleanup()
            self._empty_tmpdir = None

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
    ctre_dir = Path(args.ctre_logs_dir) if args.ctre_logs_dir else None
    if args.seed:
        seed_sample_logs(logs_dir)
    async with MockRoboRioServer(
        logs_dir=logs_dir,
        host=args.host,
        port=args.port,
        ctre_logs_dir=ctre_dir,
    ) as srv:
        print(f"Mock roboRIO SFTP listening on {args.host}:{srv.port} serving {logs_dir.resolve()}")
        if ctre_dir is not None:
            print(f"Serving CTRE .hoot logs at /U/ctre-logs -> {ctre_dir.resolve()}")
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
    parser.add_argument("--ctre-logs-dir", default=None, help="Optional directory served at /U/ctre-logs")
    parser.add_argument("--seed", action="store_true", help="Seed sample Team 118 .wpilog files")
    args = parser.parse_args()
    try:
        asyncio.run(_run_cli(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
