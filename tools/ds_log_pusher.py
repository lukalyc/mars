"""Driver Station background pusher syncing DS logs to Cart Hub over Ethernet.

Watches the 2027 (`C:\\Users\\Public\\Documents\\FIRSTDriverStation\\Logs`) and legacy
2026 (`C:\\Users\\Public\\Documents\\FRC\\Log Files`) Driver Station log directories,
remaining dormant on the field and uploading recent `.wpilog` / `.wpilogxz` / `.dslog` /
`.dsevents` files whenever the Driver Station laptop is docked to the Robot Cart switch.

Usage:
    python -m tools.ds_log_pusher --config ds-pusher.yaml
    python -m tools.ds_log_pusher --cart-url http://10.1.18.250:8080
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import os
import signal
import struct
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from frc_match_core import atomic_write_json, is_ds_log, parse_ds_wpilog_filename
from frc_match_core.config import load_yaml_dict
from frc_match_core.http_security import signed_cart_headers, verify_cart_pairing

logger = logging.getLogger(__name__)
DEFAULT_DS_LOG_DIR = Path(r"C:\Users\Public\Documents\FRC\Log Files")
DEFAULT_DS_LOG_DIR_2027 = Path(r"C:\Users\Public\Documents\FIRSTDriverStation\Logs")
DEFAULT_DS_LOG_DIRS: tuple[Path, ...] = (DEFAULT_DS_LOG_DIR_2027, DEFAULT_DS_LOG_DIR)
DEFAULT_DS_WEB_URL = "http://127.0.0.1:6768"
DEFAULT_HEALTH_TIMEOUT_SECONDS = 1.5
DEFAULT_DS_WEB_TIMEOUT_SECONDS = 0.5
DEFAULT_OPEN_FILE_GRACE_SECONDS = 2.0
DEFAULT_SNAPSHOT_GROWTH_THRESHOLD_BYTES = 65_536
MIN_POLL_INTERVAL_SECONDS = 0.1
MAX_HEARTBEAT_PENDING_FILES = 10_000

_UPLOAD_CHUNK_SIZE = 1024 * 1024
_WPILOG_MAGIC = b"WPILOG"
_WPILOG_VERSION = 0x0100
_MAX_WPILOG_EXTRA_HEADER_BYTES = 16 * 1024 * 1024
_MAX_WPILOG_RECORD_BYTES = 16 * 1024 * 1024
_MAX_WPILOG_RECORDS = 5_000_000
_DISCONNECT_ERRORS = (
    httpx.ConnectError,
    httpx.TimeoutException,
    httpx.WriteError,
    httpx.ReadError,
    httpx.CloseError,
    httpx.RemoteProtocolError,
)


def default_ds_state_path() -> Path:
    """Return the default pusher state path kept outside FIRST log directories."""
    if os.name == "nt":
        program_data = Path(os.environ.get("ProgramData") or r"C:\ProgramData")
        return program_data / "Team118" / "ds_companion" / "ds-pusher-state.json"
    return Path.home() / ".local" / "state" / "team118-mars" / "ds-pusher-state.json"


def compute_wpilog_complete_prefix(
    path: Path,
    max_bytes: int | None = None,
    start_offset: int = 0,
) -> int:
    """Return the byte offset ending at the last complete WPILOG v1.0 record within `max_bytes`.

    When `start_offset` points past the WPILOG header to a previously verified record
    boundary, scanning resumes incrementally from `start_offset` without re-reading
    earlier records. Returns `0` if the file cannot be read, lacks a valid WPILOG v1.0
    header, has an incomplete header, encounters an invalid first record at `start_offset`,
    or contains zero complete records. Stops safely before any truncated, reserved-bit,
    or oversized malformed record without allocating payloads.
    """
    try:
        with open(path, "rb") as fh:
            file_size = os.fstat(fh.fileno()).st_size
            limit = file_size if max_bytes is None else min(file_size, max(0, int(max_bytes)))
            if limit < 12:
                return 0
            header = fh.read(12)
            if len(header) < 12 or header[:6] != _WPILOG_MAGIC:
                return 0
            version, extra_len = struct.unpack("<HI", header[6:12])
            if version != _WPILOG_VERSION or extra_len > _MAX_WPILOG_EXTRA_HEADER_BYTES:
                return 0
            header_end = 12 + extra_len
            if header_end > limit:
                return 0

            resume = max(0, int(start_offset))
            resuming = header_end <= resume <= limit
            if resuming:
                offset = resume
                last_complete = resume
                fh.seek(offset, os.SEEK_SET)
            else:
                offset = header_end
                last_complete = 0
                if extra_len > 0:
                    fh.seek(offset, os.SEEK_SET)

            record_count = 0
            while offset < limit and record_count < _MAX_WPILOG_RECORDS:
                bitfield_b = fh.read(1)
                if not bitfield_b:
                    break
                hdr = bitfield_b[0]
                if hdr & 0x80:
                    if resuming and record_count == 0:
                        return 0
                    break
                entry_len = (hdr & 0x03) + 1
                size_len = ((hdr >> 2) & 0x03) + 1
                ts_len = ((hdr >> 4) & 0x07) + 1
                meta_len = entry_len + size_len + ts_len
                if offset + 1 + meta_len > limit:
                    break
                meta = fh.read(meta_len)
                if len(meta) < meta_len:
                    break
                payload_len = int.from_bytes(
                    meta[entry_len : entry_len + size_len], "little", signed=False
                )
                if payload_len > _MAX_WPILOG_RECORD_BYTES:
                    if resuming and record_count == 0:
                        return 0
                    break
                record_end = offset + 1 + meta_len + payload_len
                if record_end > limit:
                    break
                if payload_len > 0:
                    fh.seek(payload_len, os.SEEK_CUR)
                offset = record_end
                last_complete = record_end
                record_count += 1
            return last_complete
    except OSError:
        return 0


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


def _hash_multipart_file(
    path: Path,
    header: bytes,
    footer: bytes,
    max_bytes: int | None = None,
) -> tuple[str, int, int]:
    digest = hashlib.sha256()
    digest.update(header)
    file_size = 0
    limit = None if max_bytes is None else max(0, int(max_bytes))
    with open(path, "rb") as fh:
        mtime_ns = os.fstat(fh.fileno()).st_mtime_ns
        while True:
            if limit is not None:
                remaining = limit - file_size
                if remaining <= 0:
                    break
                to_read = min(_UPLOAD_CHUNK_SIZE, remaining)
            else:
                to_read = _UPLOAD_CHUNK_SIZE
            chunk = fh.read(to_read)
            if not chunk:
                break
            digest.update(chunk)
            file_size += len(chunk)
    if limit is not None and file_size < limit:
        raise OSError(f"DS log file truncated during hash: {path.name}")
    digest.update(footer)
    return digest.hexdigest(), file_size, mtime_ns


def _is_active_wpilog_candidate(filename: str) -> bool:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return name.startswith("FIRST_DS_") and name.lower().endswith(".wpilog")


def _clamp_poll_interval(value: float) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        return 3.0
    return max(MIN_POLL_INTERVAL_SECONDS, parsed)


def _clamp_pending_files(value: int) -> int:
    return min(MAX_HEARTBEAT_PENDING_FILES, max(0, int(value)))


def _normalize_log_dirs(
    log_dir: Path | None,
    log_dirs: Sequence[Path] | None,
) -> tuple[Path, ...]:
    if log_dirs is not None:
        raw_dirs = [Path(d) for d in log_dirs]
    elif log_dir is not None:
        raw_dirs = [Path(log_dir)]
    else:
        raw_dirs = list(DEFAULT_DS_LOG_DIRS)
    seen: set[str] = set()
    unique: list[Path] = []
    for entry in raw_dirs:
        key = os.path.normcase(str(entry))
        if key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return tuple(unique)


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


@dataclass(frozen=True, slots=True)
class _UploadCandidate:
    path: Path
    size_bytes: int
    mtime_ns: int
    is_snapshot: bool = False
    snapshot_len: int | None = None


class DsLogPusher:
    """Watches Driver Station log directories and pushes recent DS logs to Cart Hub."""

    def __init__(
        self,
        *,
        cart_url: str = "http://10.1.18.250:8080",
        log_dir: Path | None = None,
        log_dirs: Sequence[Path] | None = None,
        max_age_hours: float = 24.0,
        poll_interval: float = 3.0,
        state_path: Path | None = None,
        pairing_token: str = "",
        ds_web_url: str | None = DEFAULT_DS_WEB_URL,
        open_file_grace_seconds: float = DEFAULT_OPEN_FILE_GRACE_SECONDS,
        snapshot_growth_threshold_bytes: int = DEFAULT_SNAPSHOT_GROWTH_THRESHOLD_BYTES,
        enable_dock_probe: bool = True,
        enable_heartbeat: bool = True,
    ) -> None:
        self.cart_url = cart_url.rstrip("/")
        self.log_dirs: tuple[Path, ...] = _normalize_log_dirs(log_dir, log_dirs)
        self.log_dir: Path = self.log_dirs[0] if self.log_dirs else DEFAULT_DS_LOG_DIR_2027
        self.max_age_hours = max_age_hours
        self.poll_interval = _clamp_poll_interval(poll_interval)
        self.pairing_token = pairing_token
        self.ds_web_url: str | None = (
            ds_web_url.rstrip("/") if ds_web_url and ds_web_url.strip() else None
        )
        self.open_file_grace_seconds = max(0.0, float(open_file_grace_seconds))
        self.snapshot_growth_threshold_bytes = max(0, int(snapshot_growth_threshold_bytes))
        self.enable_dock_probe = bool(enable_dock_probe)
        self.enable_heartbeat = bool(enable_heartbeat)
        self.state_path: Path = state_path if state_path is not None else default_ds_state_path()
        self._pushed_keys: set[tuple[str, int]] = set()
        self._pushed_snapshots: dict[str, int] = {}
        self._pending_snapshots: dict[str, tuple[int, int]] = {}
        self._first_seen_mono: dict[str, float] = {}
        self._growth_polls: dict[str, int] = {}
        self._state_dirty = False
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
        if not isinstance(raw, dict):
            return
        items = raw.get("pushed")
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, (list, tuple)) and len(entry) == 2:
                    try:
                        self._pushed_keys.add((str(entry[0]), int(entry[1])))
                    except (TypeError, ValueError):
                        continue
        snapshots = raw.get("snapshots")
        if isinstance(snapshots, dict):
            for name, size in snapshots.items():
                try:
                    parsed_size = int(size)
                except (TypeError, ValueError):
                    continue
                if parsed_size > 0:
                    self._pushed_snapshots[str(name)] = parsed_size

    def _save_state(self) -> bool:
        payload: dict[str, Any] = {
            "version": 1,
            "pushed": sorted([name, size] for name, size in self._pushed_keys),
        }
        if self._pushed_snapshots:
            payload["snapshots"] = dict(sorted(self._pushed_snapshots.items()))
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.state_path, payload)
            return True
        except OSError as exc:
            logger.warning("Failed persisting DS pusher state to %s: %s", self.state_path, exc)
            return False

    def _find_snapshot_entry(self, norm_name: str) -> tuple[str | None, int]:
        for key, value in self._pushed_snapshots.items():
            if os.path.normcase(key) == norm_name:
                return key, value
        return None, 0

    def _pop_snapshot_entries(self, norm_name: str) -> bool:
        matching = [k for k in self._pushed_snapshots if os.path.normcase(k) == norm_name]
        for key in matching:
            self._pushed_snapshots.pop(key, None)
        return bool(matching)

    def _collect_ds_files(self) -> tuple[dict[str, tuple[Path, os.stat_result]], bool]:
        cutoff = time.time() - (self.max_age_hours * 3600.0) if self.max_age_hours > 0 else 0.0
        selected: dict[str, tuple[Path, os.stat_result]] = {}
        all_dirs_readable = True
        for directory in self.log_dirs:
            if not directory.is_dir():
                all_dirs_readable = False
                continue
            try:
                entries = list(directory.iterdir())
            except OSError:
                all_dirs_readable = False
                continue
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
                norm_name = os.path.normcase(path.name)
                existing = selected.get(norm_name)
                if existing is None:
                    selected[norm_name] = (path, st)
                else:
                    _, old_st = existing
                    if (st.st_mtime_ns, st.st_size) > (old_st.st_mtime_ns, old_st.st_size):
                        selected[norm_name] = (path, st)
        return selected, all_dirs_readable

    def _find_latest_fms_match(
        self,
        files_by_name: dict[str, tuple[Path, os.stat_result]] | None = None,
    ) -> str | None:
        entries = self._collect_ds_files()[0] if files_by_name is None else files_by_name
        best_key: tuple[float, int] | None = None
        best_match: str | None = None
        for _, (path, st) in entries.items():
            if not path.name.startswith("FIRST_DS_"):
                continue
            parsed = parse_ds_wpilog_filename(path.name)
            if parsed is None or not parsed.is_fms or parsed.is_timed or not parsed.match_id:
                continue
            sort_key = (parsed.started_at_utc.timestamp(), int(st.st_mtime_ns))
            if best_key is None or sort_key > best_key:
                best_key = sort_key
                best_match = parsed.match_id
        return best_match

    def _discover_upload_candidates(
        self,
        files_by_name: dict[str, tuple[Path, os.stat_result]] | None = None,
        *,
        all_dirs_readable: bool | None = None,
    ) -> tuple[list[_UploadCandidate], int]:
        if files_by_name is None:
            entries, readable = self._collect_ds_files()
        else:
            entries = files_by_name
            readable = True if all_dirs_readable is None else all_dirs_readable

        if not entries:
            if readable:
                self._pending_snapshots.clear()
                self._first_seen_mono.clear()
                self._growth_polls.clear()
                if self._pushed_snapshots:
                    self._pushed_snapshots.clear()
                    self._state_dirty = True
            return [], 0

        now_mono = time.monotonic()
        ready: list[tuple[int, _UploadCandidate]] = []
        seen_names: set[str] = set()
        pushed_norm = {(os.path.normcase(n), s) for n, s in self._pushed_keys}
        unsettled_count = 0

        for norm_name, (path, st) in entries.items():
            name = path.name
            size = int(st.st_size)
            mtime_ns = int(st.st_mtime_ns)
            if (norm_name, size) in pushed_norm:
                self._pending_snapshots.pop(norm_name, None)
                self._first_seen_mono.pop(norm_name, None)
                self._growth_polls.pop(norm_name, None)
                if self._pop_snapshot_entries(norm_name):
                    self._state_dirty = True
                continue

            seen_names.add(norm_name)
            sig = (size, mtime_ns)
            prev_sig = self._pending_snapshots.get(norm_name)
            _, prev_snap = self._find_snapshot_entry(norm_name)

            if prev_sig is None:
                self._pending_snapshots[norm_name] = sig
                self._first_seen_mono[norm_name] = now_mono
                self._growth_polls[norm_name] = 0
                unsettled_count += 1
                continue

            if prev_sig == sig:
                # Track A: closed/rotated/stable across 2 consecutive polls.
                if prev_snap > 0 and size == prev_snap:
                    self._pushed_keys.add((name, size))
                    pushed_norm.add((norm_name, size))
                    self._pop_snapshot_entries(norm_name)
                    self._pending_snapshots.pop(norm_name, None)
                    self._first_seen_mono.pop(norm_name, None)
                    self._growth_polls.pop(norm_name, None)
                    self._state_dirty = True
                    continue
                ready.append(
                    (
                        mtime_ns,
                        _UploadCandidate(
                            path=path,
                            size_bytes=size,
                            mtime_ns=mtime_ns,
                            is_snapshot=False,
                            snapshot_len=None,
                        ),
                    )
                )
                continue

            # Size or mtime changed since previous poll.
            prev_size, _ = prev_sig
            self._pending_snapshots[norm_name] = sig
            if size < prev_size:
                # File replaced or truncated — clear stale snapshot state unconditionally.
                self._first_seen_mono[norm_name] = now_mono
                self._growth_polls[norm_name] = 0
                if self._pop_snapshot_entries(norm_name):
                    self._state_dirty = True
                unsettled_count += 1
                continue

            if not _is_active_wpilog_candidate(name):
                self._growth_polls[norm_name] = 0
                unsettled_count += 1
                continue

            # Track B: active growing 2027 FIRST_DS_*.wpilog bounded record-aligned snapshot.
            if size > prev_size:
                self._growth_polls[norm_name] = self._growth_polls.get(norm_name, 0) + 1
            first_seen = self._first_seen_mono.setdefault(norm_name, now_mono)
            grace_ready = (now_mono - first_seen) >= self.open_file_grace_seconds
            polls_ready = self._growth_polls.get(norm_name, 0) >= 2
            if not (grace_ready or polls_ready):
                if prev_snap == 0:
                    unsettled_count += 1
                continue
            if prev_snap > 0 and (size - prev_snap) < self.snapshot_growth_threshold_bytes:
                continue
            snapshot_len = compute_wpilog_complete_prefix(
                path,
                max_bytes=size,
                start_offset=prev_snap,
            )
            if snapshot_len <= 0 and prev_snap > 0:
                snapshot_len = compute_wpilog_complete_prefix(path, max_bytes=size)
            if snapshot_len <= 0:
                unsettled_count += 1
                continue
            if prev_snap > 0 and (snapshot_len - prev_snap) < self.snapshot_growth_threshold_bytes:
                continue
            ready.append(
                (
                    mtime_ns,
                    _UploadCandidate(
                        path=path,
                        size_bytes=size,
                        mtime_ns=mtime_ns,
                        is_snapshot=True,
                        snapshot_len=snapshot_len,
                    ),
                )
            )

        if readable:
            for stale_name in [n for n in self._pending_snapshots if n not in seen_names]:
                self._pending_snapshots.pop(stale_name, None)
                self._first_seen_mono.pop(stale_name, None)
                self._growth_polls.pop(stale_name, None)
            for snap_name in [
                k for k in list(self._pushed_snapshots) if os.path.normcase(k) not in seen_names
            ]:
                self._pushed_snapshots.pop(snap_name, None)
                self._state_dirty = True

        ready.sort(key=lambda item: item[0], reverse=True)
        return [candidate for _, candidate in ready], unsettled_count

    def _scan_for_sync(self) -> tuple[list[_UploadCandidate], str | None, int]:
        files_by_name, all_dirs_readable = self._collect_ds_files()
        candidates, unsettled_count = self._discover_upload_candidates(
            files_by_name,
            all_dirs_readable=all_dirs_readable,
        )
        latest_fms_match = (
            self._find_latest_fms_match(files_by_name) if self.enable_heartbeat else None
        )
        return candidates, latest_fms_match, unsettled_count

    def discover_candidates(self) -> list[Path]:
        candidates, _ = self._discover_upload_candidates()
        return [item.path for item in candidates]

    async def _probe_cart_reachable(self, client: httpx.AsyncClient) -> bool:
        try:
            resp = await client.get(
                f"{self.cart_url}/api/health",
                timeout=DEFAULT_HEALTH_TIMEOUT_SECONDS,
            )
        except (httpx.HTTPError, OSError):
            return False
        if resp.status_code != 200:
            return False
        try:
            payload = resp.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and payload.get("status") == "ok"

    async def _probe_ds_fms_controlled(self, client: httpx.AsyncClient) -> bool:
        if not self.ds_web_url:
            return False
        try:
            resp = await client.get(
                f"{self.ds_web_url}/ip",
                timeout=DEFAULT_DS_WEB_TIMEOUT_SECONDS,
            )
        except (httpx.HTTPError, OSError):
            return False
        if resp.status_code != 200:
            return False
        try:
            payload = resp.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and payload.get("fmsControlled") is True

    async def _send_heartbeat(
        self,
        client: httpx.AsyncClient,
        *,
        paired: bool,
        status: str,
        pending_files: int,
        latest_fms_match: str | None,
        batch_in_progress: bool,
    ) -> bool:
        """Send DS pusher heartbeat to Cart Hub. Returns False if caller should stop."""
        payload: dict[str, Any] = {
            "status": status,
            "pending_files": _clamp_pending_files(pending_files),
            "latest_fms_match": latest_fms_match,
            "batch_in_progress": bool(batch_in_progress),
        }
        url = f"{self.cart_url}/api/ds/heartbeat"
        try:
            if paired:
                body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                body_sha256 = hashlib.sha256(body_bytes).hexdigest()
                headers, _ = await signed_cart_headers(
                    client,
                    self.cart_url,
                    self.pairing_token,
                    "POST",
                    url,
                    body_sha256=body_sha256,
                )
                headers["Content-Type"] = "application/json"
                resp = await client.post(url, content=body_bytes, headers=headers)
            else:
                resp = await client.post(url, json=payload)
        except PermissionError as exc:
            logger.warning("DS log pusher pairing failed while signing heartbeat: %s", exc)
            return False
        except _DISCONNECT_ERRORS:
            return False
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                logger.warning("DS heartbeat rejected: HTTP %s", exc.response.status_code)
                return False
            logger.debug("DS heartbeat non-fatal HTTP %s", exc.response.status_code)
            return True
        if resp.status_code in (401, 403):
            logger.warning("DS heartbeat pairing rejected: HTTP %s", resp.status_code)
            return False
        if resp.status_code >= 400:
            logger.debug("DS heartbeat returned HTTP %s (ignoring)", resp.status_code)
        return True

    async def sync_once(self, *, http_client: httpx.AsyncClient | None = None) -> int:
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(3.0, read=60.0))
        pushed = 0
        paired = bool(self.pairing_token.strip())
        try:
            # Step 1: Dock gate — skip all local probes/disk scans/hashing when Cart is unreachable.
            if self.enable_dock_probe:
                if not await self._probe_cart_reachable(client):
                    return 0
                # Step 2: Defer uploads while FMS-controlled (fail-open if :6768 unavailable).
                if await self._probe_ds_fms_controlled(client):
                    logger.debug("Deferring DS log sync while fmsControlled=true")
                    return 0

            # Step 3: Discover Track A (stable) and Track B (growing .wpilog snapshot) candidates.
            candidates, latest_fms_match, unsettled_count = await asyncio.to_thread(
                self._scan_for_sync
            )
            if self._state_dirty and await asyncio.to_thread(self._save_state):
                self._state_dirty = False

            if not candidates and not self.enable_heartbeat:
                return 0

            # Step 4: Verify Cart pairing before heartbeats or uploads.
            if paired:
                try:
                    await verify_cart_pairing(client, self.cart_url, self.pairing_token)
                except PermissionError as exc:
                    logger.warning("DS log pusher pairing verification failed: %s", exc)
                    return pushed
                except _DISCONNECT_ERRORS:
                    return pushed
                except httpx.HTTPStatusError as exc:
                    logger.warning(
                        "DS log pusher pairing check rejected: HTTP %s",
                        exc.response.status_code,
                    )
                    return pushed

            if not candidates:
                if self.enable_heartbeat:
                    idle_status = "idle" if unsettled_count > 0 else "ready"
                    await self._send_heartbeat(
                        client,
                        paired=paired,
                        status=idle_status,
                        pending_files=unsettled_count,
                        latest_fms_match=latest_fms_match,
                        batch_in_progress=False,
                    )
                return 0

            if self.enable_heartbeat:
                hb_ok = await self._send_heartbeat(
                    client,
                    paired=paired,
                    status="syncing",
                    pending_files=len(candidates) + unsettled_count,
                    latest_fms_match=latest_fms_match,
                    batch_in_progress=True,
                )
                if not hb_ok:
                    return 0

            had_error = False
            disconnected = False
            auth_aborted = False
            stopped = False
            for idx, item in enumerate(candidates):
                if self._stop_event.is_set():
                    stopped = True
                    break
                path = item.path
                remaining = len(candidates) - idx - 1
                batch_header = {"X-Team118-Batch-Remaining": str(remaining)}
                hashed_mtime_ns = 0
                size = item.size_bytes
                is_snapshot = item.is_snapshot and item.snapshot_len is not None
                try:
                    if paired or is_snapshot:
                        boundary = f"----Team118MarsDs{uuid.uuid4().hex}"
                        safe_name = path.name.replace('"', "_").replace("\r", "").replace("\n", "")
                        header = (
                            f"--{boundary}\r\n"
                            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
                            f"Content-Type: application/octet-stream\r\n\r\n"
                        ).encode("utf-8")
                        footer = f"\r\n--{boundary}--\r\n".encode("utf-8")
                        if paired:
                            if is_snapshot:
                                body_sha256, size, hashed_mtime_ns = await asyncio.to_thread(
                                    _hash_multipart_file,
                                    path,
                                    header,
                                    footer,
                                    max_bytes=item.snapshot_len,
                                )
                            else:
                                # Preserve 3-positional-arg call for full-file uploads.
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
                                auth_aborted = True
                                break
                        else:
                            assert item.snapshot_len is not None
                            size = item.snapshot_len
                            hashed_mtime_ns = item.mtime_ns
                            headers = {}
                        total_len = len(header) + size + len(footer)
                        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
                        headers["Content-Length"] = str(total_len)
                        headers.update(batch_header)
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
                                headers=batch_header,
                            )
                    resp.raise_for_status()
                except _DISCONNECT_ERRORS:
                    disconnected = True
                    break
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 403:
                        if not paired:
                            logger.warning(
                                "DS log upload rejected (HTTP 403 — Cart Hub requires a pairing token; "
                                "pass --pairing-token or set MARS_PAIRING_TOKEN); stopping batch"
                            )
                            auth_aborted = True
                            break
                        try:
                            st = path.stat()
                            if is_snapshot:
                                changed = st.st_size < size
                            else:
                                changed = (st.st_size, st.st_mtime_ns) != (size, hashed_mtime_ns)
                        except OSError:
                            changed = False
                        if changed:
                            logger.warning(
                                "DS log %s changed during upload; will retry next pass",
                                path.name,
                            )
                            had_error = True
                            continue
                        detail = _extract_error_detail(exc.response)
                        logger.warning(
                            "DS log upload pairing rejected (%s) for %s; stopping batch",
                            detail,
                            path.name,
                        )
                        auth_aborted = True
                        break
                    logger.warning(
                        "DS log upload rejected for %s: HTTP %s",
                        path.name,
                        exc.response.status_code,
                    )
                    had_error = True
                    continue
                except OSError as exc:
                    logger.warning("Skipping locked/unreadable DS log %s: %s", path.name, exc)
                    had_error = True
                    continue

                norm_name = os.path.normcase(path.name)
                if is_snapshot:
                    self._pop_snapshot_entries(norm_name)
                    self._pushed_snapshots[path.name] = size
                    await asyncio.to_thread(self._save_state)
                    pushed += 1
                    logger.info(
                        "Uploaded DS log snapshot %s (%.1f KB) to %s",
                        path.name,
                        size / 1024,
                        self.cart_url,
                    )
                else:
                    self._pushed_keys.add((path.name, size))
                    self._pop_snapshot_entries(norm_name)
                    self._pending_snapshots.pop(norm_name, None)
                    self._first_seen_mono.pop(norm_name, None)
                    self._growth_polls.pop(norm_name, None)
                    await asyncio.to_thread(self._save_state)
                    pushed += 1
                    logger.info(
                        "Uploaded DS log %s (%.1f KB) to %s",
                        path.name,
                        size / 1024,
                        self.cart_url,
                    )

            if self.enable_heartbeat and not disconnected and not auth_aborted and not stopped:
                if had_error:
                    final_status = "error"
                    final_pending = max(0, len(candidates) - pushed) + unsettled_count
                elif unsettled_count > 0:
                    final_status = "idle"
                    final_pending = unsettled_count
                else:
                    final_status = "ready"
                    final_pending = 0
                await self._send_heartbeat(
                    client,
                    paired=paired,
                    status=final_status,
                    pending_files=final_pending,
                    latest_fms_match=latest_fms_match,
                    batch_in_progress=False,
                )
            return pushed
        finally:
            if own_client:
                await client.aclose()

    def stop(self) -> None:
        self._stop_event.set()

    async def run(self) -> None:
        dirs_display = ", ".join(str(d) for d in self.log_dirs)
        logger.info("Watching DS logs in %s -> %s", dirs_display, self.cart_url)
        while not self._stop_event.is_set():
            sync_task = asyncio.create_task(self.sync_once())
            stop_task = asyncio.create_task(self._stop_event.wait())
            try:
                done, pending = await asyncio.wait(
                    (sync_task, stop_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if stop_task in done and sync_task in pending:
                    sync_task.cancel()
                    try:
                        await asyncio.wait_for(sync_task, timeout=2.0)
                    except (asyncio.CancelledError, asyncio.TimeoutError):
                        pass
                elif sync_task in done:
                    stop_task.cancel()
                    try:
                        await stop_task
                    except asyncio.CancelledError:
                        pass
                    if not sync_task.cancelled():
                        exc = sync_task.exception()
                        if exc is not None:
                            logger.warning("DS log push error: %s", exc)
            except asyncio.CancelledError:
                for task in (sync_task, stop_task):
                    task.cancel()
                await asyncio.gather(sync_task, stop_task, return_exceptions=True)
                raise
            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass


def build_pusher_from_args(argv: Sequence[str] | None = None) -> DsLogPusher:
    """Parse CLI args and optional `--config` YAML into a configured `DsLogPusher`."""
    parser = argparse.ArgumentParser(description="Team 118 Driver Station Log Pusher")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--cart-url", default=None)
    parser.add_argument("--log-dir", type=Path, default=None)
    parser.add_argument("--max-age-hours", type=float, default=None)
    parser.add_argument("--poll-interval", type=float, default=None)
    parser.add_argument("--state-file", type=Path, default=None)
    parser.add_argument("--pairing-token", default=None)
    parser.add_argument("--ds-web-url", default=None)
    args = parser.parse_args(argv)

    if args.config is not None and not args.config.is_file():
        parser.error(f"Config file not found: {args.config}")
    cfg: dict[str, Any] = load_yaml_dict(args.config) if args.config is not None else {}

    cart_url = (
        args.cart_url
        if args.cart_url is not None
        else str(cfg.get("cart_url") or "http://10.1.18.250:8080")
    )

    log_dirs: tuple[Path, ...] | None = None
    if args.log_dir is not None:
        log_dirs = (args.log_dir,)
    elif isinstance(cfg.get("log_dirs"), list) and cfg["log_dirs"]:
        parsed_dirs = [Path(str(item)) for item in cfg["log_dirs"] if str(item).strip()]
        if parsed_dirs:
            log_dirs = tuple(parsed_dirs)
    elif cfg.get("log_dir") and str(cfg["log_dir"]).strip():
        log_dirs = (Path(str(cfg["log_dir"])),)

    if args.state_file is not None:
        state_path: Path | None = args.state_file
    elif cfg.get("state_file") and str(cfg["state_file"]).strip():
        state_path = Path(str(cfg["state_file"]))
    else:
        state_path = None

    if args.pairing_token is not None:
        pairing_token = args.pairing_token
    else:
        yaml_token = str(cfg.get("pairing_token") or "").strip()
        pairing_token = yaml_token if yaml_token else os.environ.get("MARS_PAIRING_TOKEN", "")

    if args.poll_interval is not None:
        poll_interval = float(args.poll_interval)
    elif cfg.get("poll_interval_seconds") is not None:
        poll_interval = float(cfg["poll_interval_seconds"])
    elif cfg.get("poll_interval") is not None:
        poll_interval = float(cfg["poll_interval"])
    else:
        poll_interval = 3.0

    if args.max_age_hours is not None:
        max_age_hours = float(args.max_age_hours)
    elif cfg.get("max_age_hours") is not None:
        max_age_hours = float(cfg["max_age_hours"])
    else:
        max_age_hours = 24.0

    if args.ds_web_url is not None:
        ds_web_url: str | None = args.ds_web_url.strip() or None
    elif "ds_web_url" in cfg:
        raw_ds_web = cfg["ds_web_url"]
        ds_web_url = str(raw_ds_web).strip() or None if raw_ds_web else None
    else:
        ds_web_url = DEFAULT_DS_WEB_URL

    return DsLogPusher(
        cart_url=cart_url,
        log_dirs=log_dirs,
        max_age_hours=max_age_hours,
        poll_interval=poll_interval,
        state_path=state_path,
        pairing_token=pairing_token,
        ds_web_url=ds_web_url,
    )


async def _run_with_signals(pusher: DsLogPusher) -> None:
    loop = asyncio.get_running_loop()

    def _request_stop(_signum: int, _frame: object) -> None:
        try:
            loop.call_soon_threadsafe(pusher.stop)
        except RuntimeError:
            pusher.stop()

    sig_list: list[int] = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGBREAK"):
        sig_list.append(signal.SIGBREAK)

    prev_handlers: dict[int, Any] = {}
    for sig in sig_list:
        try:
            prev = signal.getsignal(sig)
            signal.signal(sig, _request_stop)
        except (OSError, ValueError):
            continue
        if prev is not None:
            prev_handlers[sig] = prev
    try:
        await pusher.run()
    finally:
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)
            except (OSError, ValueError):
                pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    pusher = build_pusher_from_args()
    asyncio.run(_run_with_signals(pusher))


if __name__ == "__main__":
    main()
