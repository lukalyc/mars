"""Driver Station background pusher syncing `.dslog` & `.dsevents` to Cart Hub over Ethernet.

Watches the standard FRC Driver Station log directory (`C:\\Users\\Public\\Documents\\FRC\\Log Files`)
and pushes recent unsynced `.dslog` / `.dsevents` files to `http://10.1.18.250:8080/api/ds/upload`
whenever the Driver Station laptop is plugged into the Robot Cart switch.

Usage:
    python -m tools.ds_log_pusher --cart-url http://10.1.18.250:8080
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
from frc_match_core import atomic_write_json, is_ds_log
from frc_match_core.http_security import signed_cart_headers, verify_cart_pairing

logger = logging.getLogger(__name__)
DEFAULT_DS_LOG_DIR = Path(r"C:\Users\Public\Documents\FRC\Log Files")
_UPLOAD_CHUNK_SIZE = 1024 * 1024


def _extract_error_detail(resp: httpx.Response) -> str:
    try:
        payload = resp.json()
    except Exception:
        return f"HTTP {resp.status_code}"
    if isinstance(payload, dict):
        detail = str(payload.get("detail") or "").strip()
        if detail:
            return detail
    return f"HTTP {resp.status_code}"


def _hash_multipart_file(path: Path, header: bytes, footer: bytes) -> tuple[str, int, int]:
    digest = hashlib.sha256()
    digest.update(header)
    file_size = 0
    with open(path, "rb") as fh:
        mtime_ns = os.fstat(fh.fileno()).st_mtime_ns
        while True:
            chunk = fh.read(_UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            file_size += len(chunk)
    digest.update(footer)
    return digest.hexdigest(), file_size, mtime_ns


class _MultipartFileStream(httpx.AsyncByteStream):
    """Streams multipart header, bounded file chunks, and footer with O(1) RAM."""

    def __init__(
        self,
        path: Path,
        header: bytes,
        footer: bytes,
        file_size: int,
        chunk_size: int = _UPLOAD_CHUNK_SIZE,
    ) -> None:
        self._path = path
        self._header = header
        self._footer = footer
        self._file_size = file_size
        self._chunk_size = chunk_size

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._header
        remaining = self._file_size
        with open(self._path, "rb") as fh:
            while remaining > 0:
                chunk = await asyncio.to_thread(fh.read, min(self._chunk_size, remaining))
                if not chunk:
                    raise OSError(f"DS log file truncated during upload: {self._path.name}")
                remaining -= len(chunk)
                yield chunk
        yield self._footer


class DsLogPusher:
    """Watches a Driver Station log directory and pushes recent `.dslog`/`.dsevents` to Cart Hub."""

    def __init__(
        self,
        *,
        cart_url: str = "http://10.1.18.250:8080",
        log_dir: Path = DEFAULT_DS_LOG_DIR,
        max_age_hours: float = 24.0,
        poll_interval: float = 3.0,
        state_path: Path | None = None,
        pairing_token: str = "",
    ) -> None:
        self.cart_url = cart_url.rstrip("/")
        self.log_dir = log_dir
        self.max_age_hours = max_age_hours
        self.poll_interval = poll_interval
        self.pairing_token = pairing_token
        self._explicit_state_path = state_path is not None
        self.state_path: Path = state_path or (self.log_dir / ".mars_ds_pusher_state.json")
        self._pushed_keys: set[tuple[str, int]] = set()
        self._pending_snapshots: dict[str, tuple[int, int]] = {}
        self._stop_event = asyncio.Event()
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            logger.warning("Ignoring corrupt DS pusher state file %s: %s", self.state_path, exc)
            return
        items = raw.get("pushed") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            return
        for entry in items:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                try:
                    self._pushed_keys.add((str(entry[0]), int(entry[1])))
                except (TypeError, ValueError):
                    continue

    def _save_state(self) -> None:
        if not self._explicit_state_path and not self.log_dir.is_dir():
            return
        payload = {
            "version": 1,
            "pushed": sorted([name, size] for name, size in self._pushed_keys),
        }
        try:
            if self._explicit_state_path:
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.state_path, payload)
        except OSError as exc:
            logger.warning("Failed persisting DS pusher state to %s: %s", self.state_path, exc)

    def discover_candidates(self) -> list[Path]:
        if not self.log_dir.is_dir():
            self._pending_snapshots.clear()
            return []
        cutoff = time.time() - (self.max_age_hours * 3600.0) if self.max_age_hours > 0 else 0.0
        stable: list[tuple[int, Path]] = []
        seen_names: set[str] = set()
        try:
            entries = list(self.log_dir.iterdir())
        except OSError:
            return []
        for path in entries:
            if not path.is_file() or not is_ds_log(path.name):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            if cutoff > 0 and st.st_mtime < cutoff:
                continue
            if (path.name, st.st_size) in self._pushed_keys:
                self._pending_snapshots.pop(path.name, None)
                continue
            seen_names.add(path.name)
            sig = (int(st.st_size), int(st.st_mtime_ns))
            if self._pending_snapshots.get(path.name) == sig:
                stable.append((int(st.st_mtime_ns), path))
            else:
                self._pending_snapshots[path.name] = sig
        for stale_name in [name for name in self._pending_snapshots if name not in seen_names]:
            self._pending_snapshots.pop(stale_name, None)
        stable.sort(key=lambda item: item[0], reverse=True)
        return [path for _, path in stable]

    async def sync_once(self, *, http_client: httpx.AsyncClient | None = None) -> int:
        candidates = self.discover_candidates()
        if not candidates:
            return 0
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(3.0, read=60.0))
        pushed = 0
        paired = bool(self.pairing_token.strip())
        try:
            if paired:
                try:
                    await verify_cart_pairing(client, self.cart_url, self.pairing_token)
                except PermissionError as exc:
                    logger.warning("DS log pusher pairing verification failed: %s", exc)
                    return pushed
                except (
                    httpx.ConnectError,
                    httpx.TimeoutException,
                    httpx.WriteError,
                    httpx.RemoteProtocolError,
                ):
                    return pushed
                except httpx.HTTPStatusError as exc:
                    logger.warning(
                        "DS log pusher pairing check rejected: HTTP %s",
                        exc.response.status_code,
                    )
                    return pushed
            for path in candidates:
                hashed_mtime_ns = 0
                try:
                    if paired:
                        boundary = f"----Team118MarsDs{uuid.uuid4().hex}"
                        safe_name = path.name.replace('"', "_").replace("\r", "").replace("\n", "")
                        header = (
                            f"--{boundary}\r\n"
                            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
                            f"Content-Type: application/octet-stream\r\n\r\n"
                        ).encode("utf-8")
                        footer = f"\r\n--{boundary}--\r\n".encode("utf-8")
                        body_sha256, size, hashed_mtime_ns = await asyncio.to_thread(
                            _hash_multipart_file, path, header, footer
                        )
                        try:
                            headers, _ = await signed_cart_headers(
                                client,
                                self.cart_url,
                                self.pairing_token,
                                "POST",
                                f"{self.cart_url}/api/ds/upload",
                                body_sha256=body_sha256,
                            )
                        except PermissionError as exc:
                            logger.warning(
                                "DS log pusher pairing failed while signing %s: %s",
                                path.name,
                                exc,
                            )
                            return pushed
                        total_len = len(header) + size + len(footer)
                        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
                        headers["Content-Length"] = str(total_len)
                        stream = _MultipartFileStream(path, header, footer, size)
                        resp = await client.post(
                            f"{self.cart_url}/api/ds/upload",
                            content=stream,
                            headers=headers,
                        )
                    else:
                        size = path.stat().st_size
                        with open(path, "rb") as fh:
                            resp = await client.post(
                                f"{self.cart_url}/api/ds/upload",
                                files={"file": (path.name, fh, "application/octet-stream")},
                            )
                    resp.raise_for_status()
                except (
                    httpx.ConnectError,
                    httpx.TimeoutException,
                    httpx.WriteError,
                    httpx.RemoteProtocolError,
                ):
                    return pushed
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 403:
                        if not paired:
                            logger.warning(
                                "DS log upload rejected (HTTP 403 — Cart Hub requires a pairing token; "
                                "pass --pairing-token or set MARS_PAIRING_TOKEN); stopping batch"
                            )
                            break
                        try:
                            st = path.stat()
                            changed = (st.st_size, st.st_mtime_ns) != (size, hashed_mtime_ns)
                        except OSError:
                            changed = False
                        if changed:
                            logger.warning(
                                "DS log %s changed during upload; will retry next pass",
                                path.name,
                            )
                            continue
                        detail = _extract_error_detail(exc.response)
                        logger.warning(
                            "DS log upload pairing rejected (%s) for %s; stopping batch",
                            detail,
                            path.name,
                        )
                        break
                    logger.warning(
                        "DS log upload rejected for %s: HTTP %s",
                        path.name,
                        exc.response.status_code,
                    )
                    continue
                except OSError as exc:
                    logger.warning("Skipping locked/unreadable DS log %s: %s", path.name, exc)
                    continue
                self._pushed_keys.add((path.name, size))
                self._pending_snapshots.pop(path.name, None)
                await asyncio.to_thread(self._save_state)
                pushed += 1
                logger.info("Uploaded DS log %s (%.1f KB) to %s", path.name, size / 1024, self.cart_url)
            return pushed
        finally:
            if own_client:
                await client.aclose()

    def stop(self) -> None:
        self._stop_event.set()

    async def run(self) -> None:
        logger.info("Watching DS logs in %s -> %s", self.log_dir, self.cart_url)
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as exc:
                logger.warning("DS log push error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Team 118 Driver Station Log Pusher")
    parser.add_argument("--cart-url", default="http://10.1.18.250:8080")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_DS_LOG_DIR)
    parser.add_argument("--max-age-hours", type=float, default=24.0)
    parser.add_argument("--poll-interval", type=float, default=3.0)
    parser.add_argument("--state-file", type=Path, default=None)
    parser.add_argument("--pairing-token", default=os.environ.get("MARS_PAIRING_TOKEN", ""))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    pusher = DsLogPusher(
        cart_url=args.cart_url,
        log_dir=args.log_dir,
        max_age_hours=args.max_age_hours,
        poll_interval=args.poll_interval,
        state_path=args.state_file,
        pairing_token=args.pairing_token,
    )
    asyncio.run(pusher.run())


if __name__ == "__main__":
    main()
