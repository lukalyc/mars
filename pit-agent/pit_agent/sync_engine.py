"""Idempotent ingestion engine syncing match bundles from Cart Hub HTTP or FRC_SHUTTLE SSD."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import hmac
import json
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from frc_match_core import (
    ActiveEventState,
    BundleEditOp,
    BundleFileEntry,
    BundleStore,
    EventScheduleSnapshot,
    MatchManifest,
    ShuttleMarker,
    StreamingAtomicWriter,
    TransferLedger,
    UpdateWorkflowState,
    atomic_write_json,
    compute_drive_approval,
    compute_file_sha256,
    should_upload_to_drive,
)
from frc_match_core.http_security import (
    EMPTY_BODY_SHA256,
    PAIRING_CHALLENGE_HEADER,
    PAIRING_NONCE_HEADER,
    PAIRING_RESPONSE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    build_cart_response_signed_headers,
    compute_cart_challenge_proof,
    compute_pit_request_signature,
    new_pairing_challenge,
    split_host,
    verify_cart_response,
)
from frc_match_core.storage import (
    MIN_FREE_LOG_BYTES,
    MIN_FREE_VIDEO_BYTES,
    WARN_FREE_PIT_GB,
    DiskSpaceError,
    UnsafePathError,
    _existing_ancestor,
    ensure_disk_space,
    safe_join,
)
from pydantic import BaseModel

from .config import PitConfig

logger = logging.getLogger(__name__)


async def verify_cart_pairing(client: httpx.AsyncClient, base_url: str, pairing_token: str) -> None:
    """Challenge the Cart to prove it holds the pairing token, without sending the token."""
    token = (pairing_token or "").strip()
    if not token:
        return
    base = base_url.rstrip("/")
    challenge = new_pairing_challenge()
    resp = await client.get(f"{base}/api/health", params={"challenge": challenge}, timeout=2.5)
    resp.raise_for_status()
    actual = str(resp.json().get("pairing_proof") or "").strip().lower()
    expected = compute_cart_challenge_proof(token, challenge)
    if not actual or not actual.isascii() or not hmac.compare_digest(actual, expected):
        raise PermissionError(f"Cart Hub at {base} failed pairing verification.")


async def signed_cart_headers(
    client: httpx.AsyncClient,
    base_url: str,
    pairing_token: str,
    method: str,
    url: str,
    *,
    body_sha256: str = EMPTY_BODY_SHA256,
    params: Any = None,
) -> tuple[dict[str, str], str]:
    """Fetch a fresh Cart nonce and sign a request without buffering its body."""
    token = (pairing_token or "").strip()
    if not token:
        return {}, ""
    req = client.build_request(method, url, params=params)
    nonce_resp = await client.get(f"{base_url.rstrip('/')}/api/pairing/nonce")
    nonce_resp.raise_for_status()
    nonce = str(nonce_resp.json().get("nonce") or "")
    challenge = new_pairing_challenge()
    signature = compute_pit_request_signature(
        token,
        nonce,
        method,
        req.url.path,
        req.url.query.decode("latin-1"),
        body_sha256,
        challenge,
    )
    if not signature:
        raise PermissionError("Cart Hub returned an invalid pairing nonce.")
    return (
        {
            PAIRING_NONCE_HEADER: nonce,
            PAIRING_SIGNATURE_HEADER: signature,
            PAIRING_CHALLENGE_HEADER: challenge,
        },
        challenge,
    )


async def send_signed_cart_request(
    client: httpx.AsyncClient,
    base_url: str,
    pairing_token: str,
    method: str,
    url: str,
    *,
    verify_response: bool = False,
    **kwargs: Any,
) -> httpx.Response:
    """Send one Pit request to the Cart, signed over a fresh Cart nonce (method, path, query, body).

    With ``verify_response`` the Cart's MAC over the response is checked against a challenge the Pit
    generated for this request, so a device relaying traffic can't alter or replay what the Pit receives.
    """
    request = client.build_request(method, url, **kwargs)
    token = (pairing_token or "").strip()
    if not token:
        return await client.send(request)
    nonce_resp = await client.get(f"{base_url.rstrip('/')}/api/pairing/nonce")
    nonce_resp.raise_for_status()
    nonce = str(nonce_resp.json().get("nonce") or "")
    body = request.read()
    challenge = new_pairing_challenge()
    signature = compute_pit_request_signature(
        token,
        nonce,
        method,
        request.url.path,
        request.url.query.decode("latin-1"),
        hashlib.sha256(body).hexdigest(),
        challenge,
    )
    if not signature:
        raise PermissionError("Cart Hub returned an invalid pairing nonce.")
    request.headers[PAIRING_NONCE_HEADER] = nonce
    request.headers[PAIRING_SIGNATURE_HEADER] = signature
    request.headers[PAIRING_CHALLENGE_HEADER] = challenge
    response = await client.send(request)
    if verify_response and response.status_code < 400:
        ok = verify_cart_response(
            token,
            challenge,
            response.status_code,
            response.content,
            build_cart_response_signed_headers(
                response.headers.get("X-Cart-Transcode-Pending-Bundles", ""),
                response.headers.get("X-Cart-Transcode-Pending-Files", ""),
            ),
            response.headers.get(PAIRING_RESPONSE_HEADER),
        )
        if not ok:
            raise PermissionError(f"Cart Hub at {base_url} sent a response that failed pairing verification.")
    return response


async def send_signed_multipart_file_upload(
    client: httpx.AsyncClient,
    base_url: str,
    pairing_token: str,
    url: str,
    *,
    data: dict[str, str],
    file_field: str,
    file_path: Path,
    filename: str | None = None,
    content_type: str = "application/zip",
) -> httpx.Response:
    """Stream a signed multipart/form-data file upload using constant memory.

    Pass 1 hashes the multipart preamble, file chunks (256 KB), and epilogue to obtain
    the SHA-256 over the exact wire payload for pairing signature computation; pass 2
    streams the identical bytes to Cart Hub.
    """
    import uuid

    boundary = f"team118ota{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for k, v in data.items():
        safe_k = str(k).replace("\r", "").replace("\n", "").replace('"', "")
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{safe_k}"\r\n\r\n'
            f"{v}\r\n".encode("utf-8")
        )
    safe_field = str(file_field).replace("\r", "").replace("\n", "").replace('"', "")
    safe_name = Path(filename or file_path.name).name.replace("\r", "").replace("\n", "").replace('"', "")
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{safe_field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
    )
    preamble = b"".join(parts)
    epilogue = f"\r\n--{boundary}--\r\n".encode("utf-8")
    file_size = file_path.stat().st_size
    total_length = len(preamble) + file_size + len(epilogue)

    def _compute_sha() -> str:
        digest = hashlib.sha256()
        digest.update(preamble)
        with open(file_path, "rb") as handle:
            while True:
                chunk = handle.read(256 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        digest.update(epilogue)
        return digest.hexdigest()

    headers: dict[str, str] = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(total_length),
    }
    if (pairing_token or "").strip():
        body_sha = await asyncio.to_thread(_compute_sha)
        sig_headers, _ = await signed_cart_headers(
            client,
            base_url,
            pairing_token,
            "POST",
            url,
            body_sha256=body_sha,
        )
        headers.update(sig_headers)

    async def _stream_body():
        yield preamble
        with open(file_path, "rb") as handle:
            while True:
                chunk = await asyncio.to_thread(handle.read, 256 * 1024)
                if not chunk:
                    break
                yield chunk
        yield epilogue

    return await client.post(url, headers=headers, content=_stream_body())


class PitLiveStatus(BaseModel):
    """Snapshot exposed over `/api/status` and `/ws/status` on the Pit Dashboard."""

    team_number: int = 118
    cart_connected: bool = False
    cart_url: str | None = None
    cart_syncing: bool = False
    cart_detail: str = "Waiting for Cart Ethernet"

    shuttle_connected: bool = False
    shuttle_mount: str | None = None
    shuttle_syncing: bool = False
    shuttle_safe_to_remove: bool = False
    shuttle_detail: str = "Insert FRC_SHUTTLE SSD if cart is rushed"

    ffmpeg_enabled: bool = False
    ffmpeg_available: bool = False
    ffmpeg_active_file: str | None = None
    ffmpeg_pending_count: int = 0

    rclone_enabled: bool = True
    rclone_available: bool = False
    rclone_path: str | None = None
    advantagescope_available: bool = False
    doglog_studio_available: bool = False
    upload_active_file: str | None = None
    upload_active_pct: float | None = None
    upload_pending_count: int = 0
    upload_completed_count: int = 0
    upload_failed_count: int = 0
    upload_last_error: str | None = None

    matches_total: int = 0
    archive_root: str = ""
    disk_pit_free_gb: float = 0.0
    disk_pit_total_gb: float = 0.0
    disk_pit_low: bool = False

    active_event_code: str = "TEST"
    active_event_name: str | None = None
    tba_configured: bool = False
    tba_fetched_at: datetime | None = None
    tba_match_count: int = 0
    tba_last_error: str | None = None
    needs_review_count: int = 0
    local_only_count: int = 0
    unsorted_file_count: int = 0

    app_version: str = "0.0.0"
    latest_version: str | None = None
    pit_update_available: bool = False
    cart_version: str | None = None
    cart_update_available: bool = False
    update_state: UpdateWorkflowState = "idle"
    update_detail: str = ""
    update_error: str | None = None
    update_dismissed: bool = False
    update_progress_pct: float | None = None


OnBundleFilesCallback = Callable[[Path, MatchManifest, list[BundleFileEntry]], Awaitable[None]]
OnCartConnectedCallback = Callable[[str, httpx.AsyncClient], Awaitable[None]]


class PitSyncEngine:
    """Pulls missing bundle files from Cart Hub HTTP API or FRC_SHUTTLE USB volumes."""

    def __init__(
        self,
        config: PitConfig,
        store: BundleStore,
        ledger: TransferLedger,
        status: PitLiveStatus,
        *,
        on_files_ingested: OnBundleFilesCallback | None = None,
        on_status_change: Callable[[], Awaitable[None]] | None = None,
        on_cart_connected: OnCartConnectedCallback | None = None,
        get_schedule: Callable[[], EventScheduleSnapshot | None] | None = None,
        get_active_event: Callable[[], ActiveEventState | None] | None = None,
        on_edit_op: Callable[[BundleEditOp], Awaitable[bool]] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.ledger = ledger
        self.status = status
        self._on_files_ingested = on_files_ingested
        self._on_status_change = on_status_change
        self._on_cart_connected = on_cart_connected
        self._get_schedule = get_schedule
        self._get_active_event = get_active_event
        self._on_edit_op = on_edit_op
        self._cart_sync_lock = asyncio.Lock()
        self._shuttle_sync_lock = asyncio.Lock()
        self._bundle_sync_locks: dict[str, asyncio.Lock] = {}
        self._disk_usage_cache: tuple[float, float, float, bool] | None = None
        self._disk_usage_gen: int = 0

    def invalidate_disk_usage_cache(self) -> None:
        self._disk_usage_gen += 1
        self._disk_usage_cache = None

    def _read_disk_usage_sync(self) -> tuple[float, float, bool]:
        target = _existing_ancestor(self.config.archive_path)
        usage = shutil.disk_usage(target)
        free_gb = round(usage.free / (1024**3), 1)
        total_gb = round(usage.total / (1024**3), 1)
        low = bool(usage.total > 0 and usage.free < int(WARN_FREE_PIT_GB * (1024**3)))
        return free_gb, total_gb, low

    async def refresh_disk_usage(self, *, force: bool = False) -> None:
        now = time.monotonic()
        cached = self._disk_usage_cache
        if not force and cached is not None and (now - cached[0]) < 5.0:
            free_gb, total_gb, low = cached[1], cached[2], cached[3]
        else:
            gen = self._disk_usage_gen
            try:
                free_gb, total_gb, low = await asyncio.to_thread(self._read_disk_usage_sync)
            except OSError:
                return
            if self._disk_usage_gen == gen:
                self._disk_usage_cache = (now, free_gb, total_gb, low)
        self.status.disk_pit_free_gb = free_gb
        self.status.disk_pit_total_gb = total_gb
        self.status.disk_pit_low = low

    def _get_bundle_lock(self, bundle_id: str) -> asyncio.Lock:
        lock = self._bundle_sync_locks.get(bundle_id)
        if lock is None:
            lock = asyncio.Lock()
            self._bundle_sync_locks[bundle_id] = lock
        return lock

    def _reconcile_synced_bundle_metadata(
        self,
        bdir: Path,
        local_manifest: MatchManifest,
        existing_local: MatchManifest | None,
        remote_manifest: MatchManifest,
        *,
        bundle_had_error: bool,
    ) -> tuple[MatchManifest, bool]:
        """Reconcile bundle_kind, timestamps, custom_label, and drive_approval after sync."""
        candidate_approval = compute_drive_approval(
            local_manifest.model_copy(update={"bundle_kind": remote_manifest.bundle_kind})
        )
        if local_manifest.bundle_kind == remote_manifest.bundle_kind:
            preserved_local = (
                "local_only"
                if existing_local is not None
                and existing_local.bundle_kind == remote_manifest.bundle_kind
                and existing_local.drive_approval == "local_only"
                else local_manifest.drive_approval
            )
            target_approval = (
                preserved_local
                if preserved_local in ("approved", "local_only")
                else (
                    remote_manifest.drive_approval
                    if remote_manifest.drive_approval in ("approved", "local_only")
                    else candidate_approval
                )
            )
        else:
            target_approval = (
                remote_manifest.drive_approval
                if remote_manifest.drive_approval in ("approved", "local_only")
                else candidate_approval
            )

        # Do not promote a non-uploadable bundle (e.g. test -> match or partial pending_review) to uploadable if files failed mid-sync
        if (
            bundle_had_error
            and local_manifest.drive_approval in ("local_only", "pending_review")
            and target_approval not in ("local_only", "pending_review")
        ):
            effective_kind = local_manifest.bundle_kind
            target_approval = local_manifest.drive_approval
        else:
            effective_kind = remote_manifest.bundle_kind

        meta_changed = (
            local_manifest.bundle_kind != effective_kind
            or local_manifest.match_started_at != remote_manifest.match_started_at
            or local_manifest.match_ended_at != remote_manifest.match_ended_at
            or local_manifest.custom_label != remote_manifest.custom_label
            or local_manifest.drive_approval != target_approval
        )
        if meta_changed:
            local_manifest.bundle_kind = effective_kind
            local_manifest.match_started_at = remote_manifest.match_started_at
            local_manifest.match_ended_at = remote_manifest.match_ended_at
            local_manifest.custom_label = remote_manifest.custom_label
            local_manifest.drive_approval = target_approval
            self.store.save_manifest(bdir, local_manifest)
        return local_manifest, meta_changed

    async def _notify(self) -> None:
        if self._on_status_change is not None:
            await self._on_status_change()

    async def _local_file_valid(self, local_path: Path, entry: BundleFileEntry) -> bool:
        if not local_path.is_file() or local_path.stat().st_size != entry.size_bytes:
            return False
        return (await asyncio.to_thread(compute_file_sha256, local_path)) == entry.sha256

    async def send_to_cart(
        self, client: httpx.AsyncClient, base_url: str, method: str, url: str, **kwargs: Any
    ) -> httpx.Response:
        return await send_signed_cart_request(
            client, base_url, self.config.pairing_token, method, url, **kwargs
        )

    async def signed_cart_headers(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        method: str,
        url: str,
        *,
        body_sha256: str = EMPTY_BODY_SHA256,
        params: Any = None,
    ) -> tuple[dict[str, str], str]:
        return await signed_cart_headers(
            client,
            base_url,
            self.config.pairing_token,
            method,
            url,
            body_sha256=body_sha256,
            params=params,
        )

    def is_cart_url_allowed(self, base_url: str) -> bool:
        """Return True iff ``base_url`` is permitted by ``allowed_cart_hosts`` (when configured)."""
        allowed = {split_host(h) for h in self.config.allowed_cart_hosts if h.strip()}
        if not allowed:
            return True
        host = split_host(urlsplit(base_url).netloc)
        return bool(host) and host in allowed

    async def verify_cart_trust(self, base_url: str, client: httpx.AsyncClient) -> None:
        """Verify Cart host allowlist and optional cryptographic pairing proof before syncing."""
        base = base_url.rstrip("/")
        if not self.is_cart_url_allowed(base):
            raise PermissionError(f"Cart Hub URL {base!r} is not in allowed_cart_hosts.")
        await verify_cart_pairing(client, base, self.config.pairing_token)

    async def sync_from_cart_http(
        self,
        base_url: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> int:
        """Query Cart Hub `/api/bundles` and pull any missing/changed files atomically."""
        connected_callback_args: tuple[str, httpx.AsyncClient | None] | None = None
        pulled_count = 0
        async with self._cart_sync_lock:
            base = base_url.rstrip("/")
            own_client = http_client is None
            client = http_client or httpx.AsyncClient(
                timeout=httpx.Timeout(connect=2.5, read=15.0, write=10.0, pool=2.5)
            )
            try:
                await self.verify_cart_trust(base, client)

                # 1) Pull Cart-originated edit ops so Pit converges to Cart moves/deletes
                if self._on_edit_op is not None:
                    try:
                        edits_resp = await self.send_to_cart(
                            client, base, "GET", f"{base}/api/edits", params={"role": "pit"}
                        )
                        if edits_resp.status_code == 200:
                            for raw_op in edits_resp.json():
                                op = BundleEditOp.model_validate(raw_op)
                                await self._on_edit_op(op)
                    except Exception as exc:
                        logger.debug("Pulling Cart edits skipped: %s", exc)

                # 2) Push Pit-originated edit ops to Cart
                try:
                    local_edits = await self.ledger.list_edits(origin="pit")
                    if local_edits:
                        await self.send_to_cart(
                            client,
                            base,
                            "POST",
                            f"{base}/api/edits",
                            json=[op.model_dump(mode="json") for op in local_edits],
                        )
                except Exception as exc:
                    logger.debug("Pushing Pit edits skipped: %s", exc)

                # 3) Push Pit's authoritative Active Event down to Cart (and dormant TBA schedule if enabled)
                if self._get_active_event is not None:
                    ev_state = self._get_active_event()
                    if ev_state is not None:
                        try:
                            await self.send_to_cart(
                                client,
                                base,
                                "POST",
                                f"{base}/api/event",
                                json=ev_state.model_dump(mode="json"),
                            )
                        except Exception as exc:
                            logger.debug("Pushing Active Event to Cart skipped: %s", exc)

                if self.config.tba_enabled and self._get_schedule is not None:
                    sched = self._get_schedule()
                    if sched is not None:
                        try:
                            await self.send_to_cart(
                                client,
                                base,
                                "POST",
                                f"{base}/api/schedule",
                                json=sched.model_dump(mode="json"),
                            )
                        except Exception as exc:
                            logger.debug("Pushing TBA schedule to Cart skipped: %s", exc)

                resp = await self.send_to_cart(
                    client,
                    base,
                    "GET",
                    f"{base}/api/bundles",
                    params={"role": "pit"},
                    verify_response=True,
                )
                resp.raise_for_status()
                pending_files: set[tuple[str, str]] = set()
                raw_pf = resp.headers.get("x-cart-transcode-pending-files", "")
                if raw_pf:
                    try:
                        parsed_pf = json.loads(raw_pf)
                        if isinstance(parsed_pf, list):
                            for pair in parsed_pf:
                                if isinstance(pair, list) and len(pair) == 2:
                                    pending_files.add((str(pair[0]), str(pair[1]).replace("\\", "/")))
                    except Exception as exc:
                        logger.debug("Ignoring malformed X-Cart-Transcode-Pending-Files header: %s", exc)
                remote_manifests = [MatchManifest.model_validate(item) for item in resp.json()]

                was_connected = self.status.cart_connected
                prev_detail = self.status.cart_detail
                self.status.cart_connected = True
                self.status.cart_url = base
                if not was_connected:
                    logger.info("Connected to Cart Hub at %s (%d bundles)", base, len(remote_manifests))
                    self.status.cart_syncing = True
                    self.status.cart_detail = f"Connected ({len(remote_manifests)} bundles)"
                    await self._notify()

                any_bundle_error = False
                low_disk_error = False
                for rmanifest in remote_manifests:
                    if not rmanifest.files:
                        continue
                    ack_needed = False
                    async with self._get_bundle_lock(rmanifest.bundle_id):
                        if await self.ledger.is_bundle_superseded(
                            rmanifest.bundle_id, bundle_updated_at=rmanifest.updated_at
                        ):
                            continue
                        has_pending_field_video = any(
                            e.category == "field_video"
                            and (rmanifest.bundle_id, e.relative_path.replace("\\", "/"))
                            in pending_files
                            for e in rmanifest.files
                        )
                        active_remote_files = [
                            e
                            for e in rmanifest.files
                            if (
                                e.category != "field_video"
                                or (rmanifest.bundle_id, e.relative_path.replace("\\", "/")) not in pending_files
                            )
                            and not await self.ledger.is_file_moved_or_deleted(
                                rmanifest.bundle_id,
                                e.relative_path,
                                e.sha256,
                                ingested_at=e.ingested_at,
                                bundle_updated_at=rmanifest.updated_at,
                            )
                        ]
                        if not active_remote_files:
                            continue
                        # Manifests come over the network: reject names that would escape the archive
                        try:
                            bdir, existing_local = self.store.ensure_bundle(
                                event_code=rmanifest.event_code,
                                season_year=rmanifest.season_year,
                                match_type=rmanifest.match_type,
                                match_number=rmanifest.match_number,
                                display_name=rmanifest.display_name,
                                event_dir=rmanifest.event_dir,
                                match_dir=rmanifest.match_dir,
                                bundle_id=rmanifest.bundle_id,
                                bundle_kind=rmanifest.bundle_kind,
                                drive_approval=rmanifest.drive_approval,
                                custom_label=rmanifest.custom_label,
                            )
                        except UnsafePathError as exc:
                            logger.warning("Skipping unsafe Cart bundle %r: %s", rmanifest.bundle_id, exc)
                            continue
                        except OSError as exc:
                            if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                any_bundle_error = True
                                low_disk_error = True
                                self.invalidate_disk_usage_cache()
                                if self.status.cart_detail != "Low disk space on Pit PC":
                                    self.status.cart_detail = "Low disk space on Pit PC"
                                    await self._notify()
                                logger.warning(
                                    "Low disk creating bundle %s from Cart: %s",
                                    rmanifest.bundle_id,
                                    exc,
                                )
                                continue
                            raise

                        prev_uploadable = should_upload_to_drive(existing_local)
                        if (
                            existing_local.drive_approval not in ("approved", "local_only")
                            and rmanifest.drive_approval == "local_only"
                            and rmanifest.bundle_kind != "staged"
                            and rmanifest.event_code != "_STAGING"
                        ):
                            existing_local.drive_approval = "local_only"
                            try:
                                self.store.save_manifest(bdir, existing_local)
                            except OSError as exc:
                                if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                    any_bundle_error = True
                                    low_disk_error = True
                                    self.invalidate_disk_usage_cache()
                                    if self.status.cart_detail != "Low disk space on Pit PC":
                                        self.status.cart_detail = "Low disk space on Pit PC"
                                        await self._notify()
                                    continue
                                raise

                        newly_added: list[BundleFileEntry] = []
                        bundle_had_error = False
                        try:
                            for entry in active_remote_files:
                                try:
                                    dest = safe_join(bdir, entry.relative_path)
                                except UnsafePathError as exc:
                                    logger.warning(
                                        "Skipping unsafe Cart file in %s: %s", rmanifest.bundle_id, exc
                                    )
                                    continue
                                if await self.ledger.is_synced(
                                    rmanifest.bundle_id, entry.relative_path, "pit_local", entry.sha256
                                ) and dest.is_file():
                                    continue
                                if await self._local_file_valid(dest, entry):
                                    await self.ledger.mark_sync_status(
                                        bundle_id=rmanifest.bundle_id,
                                        relative_path=entry.relative_path,
                                        target="pit_local",
                                        sha256=entry.sha256,
                                        status="complete",
                                    )
                                    try:
                                        self.store.record_file(
                                            bdir,
                                            entry,
                                            preserve_local_only=True,
                                            preserve_approval=True,
                                        )
                                    except FileNotFoundError:
                                        bundle_had_error = True
                                        break
                                    except OSError as exc:
                                        if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                            bundle_had_error = True
                                            any_bundle_error = True
                                            low_disk_error = True
                                            self.invalidate_disk_usage_cache()
                                            if self.status.cart_detail != "Low disk space on Pit PC":
                                                self.status.cart_detail = "Low disk space on Pit PC"
                                                await self._notify()
                                            break
                                        raise
                                    newly_added.append(entry)
                                    continue

                                min_reserve = (
                                    MIN_FREE_VIDEO_BYTES
                                    if entry.category in ("field_video", "limelight_video")
                                    else MIN_FREE_LOG_BYTES
                                )
                                try:
                                    ensure_disk_space(
                                        dest.parent,
                                        needed_bytes=entry.size_bytes,
                                        min_free_bytes=min_reserve,
                                        label="Pit archive disk",
                                    )
                                except DiskSpaceError as exc:
                                    bundle_had_error = True
                                    any_bundle_error = True
                                    low_disk_error = True
                                    self.invalidate_disk_usage_cache()
                                    detail_changed = (
                                        self.status.cart_detail != "Low disk space on Pit PC"
                                    )
                                    self.status.cart_detail = "Low disk space on Pit PC"
                                    logger.warning(
                                        "Stopping Cart pull for %s/%s: %s",
                                        rmanifest.bundle_id,
                                        entry.relative_path,
                                        exc,
                                    )
                                    if detail_changed:
                                        await self._notify()
                                    continue

                                self.status.cart_syncing = True
                                self.status.cart_detail = (
                                    f"Pulling {rmanifest.display_name}: {entry.original_filename}"
                                )
                                await self._notify()
                                logger.info(
                                    "Pulling from Cart Hub: %s / %s (%.1f MB)",
                                    rmanifest.bundle_id,
                                    entry.relative_path,
                                    entry.size_bytes / (1024 * 1024),
                                )

                                try:
                                    encoded_rel = quote(entry.relative_path.replace("\\", "/"), safe="/")
                                    file_url = f"{base}/api/bundles/{quote(rmanifest.bundle_id, safe='')}/files/{encoded_rel}"
                                    dl_headers, _ = await self.signed_cart_headers(
                                        client, base, "GET", file_url, params={"role": "pit"}
                                    )
                                    async with StreamingAtomicWriter(
                                        dest, expected_size=entry.size_bytes, expected_sha256=entry.sha256
                                    ) as writer:
                                        async with client.stream(
                                            "GET", file_url, params={"role": "pit"}, headers=dl_headers
                                        ) as stream_resp:
                                            stream_resp.raise_for_status()
                                            async for chunk in stream_resp.aiter_bytes(chunk_size=1024 * 1024):
                                                writer.write(chunk)
                                except Exception as exc:
                                    bundle_had_error = True
                                    any_bundle_error = True
                                    if isinstance(exc, DiskSpaceError) or (
                                        isinstance(exc, OSError) and exc.errno == errno.ENOSPC
                                    ):
                                        low_disk_error = True
                                        self.invalidate_disk_usage_cache()
                                    logger.warning(
                                        "Failed pulling Cart file %s/%s: %s",
                                        rmanifest.bundle_id,
                                        entry.relative_path,
                                        exc,
                                    )
                                    continue

                                try:
                                    self.store.record_file(
                                        bdir,
                                        entry,
                                        preserve_local_only=True,
                                        preserve_approval=True,
                                    )
                                except FileNotFoundError:
                                    dest.unlink(missing_ok=True)
                                    bundle_had_error = True
                                    break
                                except OSError as exc:
                                    if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                        dest.unlink(missing_ok=True)
                                        bundle_had_error = True
                                        any_bundle_error = True
                                        low_disk_error = True
                                        self.invalidate_disk_usage_cache()
                                        if self.status.cart_detail != "Low disk space on Pit PC":
                                            self.status.cart_detail = "Low disk space on Pit PC"
                                            await self._notify()
                                        break
                                    raise
                                await self.ledger.mark_sync_status(
                                    bundle_id=rmanifest.bundle_id,
                                    relative_path=entry.relative_path,
                                    target="pit_local",
                                    sha256=entry.sha256,
                                    status="complete",
                                )
                                pulled_count += 1
                                newly_added.append(entry)
                                logger.info(
                                    "Synced from Cart Hub: %s / %s (sha256=%s)",
                                    rmanifest.bundle_id,
                                    entry.relative_path,
                                    entry.sha256[:12],
                                )
                        except BaseException:
                            current_local = self.store.load_manifest(bdir)
                            if (
                                current_local is not None
                                and not current_local.files
                                and current_local.bundle_kind != "staged"
                            ):
                                self.store.delete_bundle(current_local.bundle_id)
                            raise

                        local_manifest = self.store.load_manifest(bdir)
                        if local_manifest is None:
                            continue
                        if bundle_had_error and not local_manifest.files:
                            if local_manifest.bundle_kind != "staged":
                                self.store.delete_bundle(local_manifest.bundle_id)
                            continue

                        local_manifest, _ = self._reconcile_synced_bundle_metadata(
                            bdir,
                            local_manifest,
                            existing_local,
                            rmanifest,
                            bundle_had_error=bundle_had_error,
                        )
                        if (
                            not bundle_had_error
                            and not has_pending_field_video
                            and (newly_added or local_manifest.sync_state.pit_pc != "complete")
                        ):
                            updated = self.store.update_sync_state(
                                local_manifest.bundle_id, pit_pc="complete"
                            )
                            if updated is not None:
                                local_manifest = updated
                        became_uploadable = not prev_uploadable and should_upload_to_drive(local_manifest)
                        if (newly_added or became_uploadable) and self._on_files_ingested is not None:
                            await self._on_files_ingested(bdir, local_manifest, newly_added)

                        ack_needed = (
                            not bundle_had_error
                            and not has_pending_field_video
                            and bool(newly_added or rmanifest.sync_state.pit_pc != "complete")
                        )

                    # Only acknowledge Pit sync back to Cart Hub when no errors occurred and Cart is pending
                    if ack_needed:
                        try:
                            ack_url = f"{base}/api/bundles/{quote(rmanifest.bundle_id, safe='')}/ack-pit-sync"
                            await self.send_to_cart(client, base, "POST", ack_url)
                        except Exception:
                            pass

                self.status.cart_syncing = False
                if low_disk_error:
                    new_detail = "Low disk space on Pit PC"
                elif pulled_count > 0:
                    new_detail = (
                        f"Synced · +{pulled_count} file{'s' if pulled_count != 1 else ''}"
                    )
                elif any_bundle_error:
                    new_detail = "Connected · Sync error (will retry)"
                else:
                    new_detail = "Connected · Up to date"
                self.status.cart_detail = new_detail
                if not was_connected or pulled_count > 0 or prev_detail != new_detail:
                    await self._notify()
                if self._on_cart_connected is not None:
                    connected_callback_args = (base, None if own_client else client)
            finally:
                self.status.cart_syncing = False
                if own_client:
                    await client.aclose()

        if connected_callback_args is not None and self._on_cart_connected is not None:
            await self._on_cart_connected(*connected_callback_args)
        return pulled_count

    def validate_shuttle_marker(self, shuttle_root: Path) -> ShuttleMarker | None:
        marker_file = shuttle_root / ".frc-shuttle.json"
        if not marker_file.is_file():
            return None
        try:
            data = json.loads(marker_file.read_text(encoding="utf-8-sig"))
            marker = ShuttleMarker.model_validate(data)
            if marker.label != "FRC_SHUTTLE":
                return None
            return marker
        except Exception:
            return None

    @staticmethod
    def _write_json_if_changed(path: Path, payload: dict[str, Any]) -> bool:
        """Write JSON atomically only when missing or content actually changed."""
        if path.is_file():
            try:
                if json.loads(path.read_text(encoding="utf-8-sig")) == payload:
                    return False
            except Exception:
                pass
        atomic_write_json(path, payload)
        return True

    async def sync_from_shuttle_dir(self, shuttle_root: Path) -> int:
        """Ingest new bundles from an attached `FRC_SHUTTLE` volume."""
        marker = self.validate_shuttle_marker(shuttle_root)
        if marker is None:
            return 0

        async with self._shuttle_sync_lock:
            mount_str = str(shuttle_root)
            already_ready = (
                self.status.shuttle_connected
                and self.status.shuttle_safe_to_remove
                and self.status.shuttle_mount == mount_str
            )
            self.status.shuttle_connected = True
            self.status.shuttle_mount = mount_str
            pulled_count = 0
            had_file_error = False
            shuttle_low_disk = False

            try:
                shuttle_store = BundleStore(shuttle_root)
                shuttle_manifests = shuttle_store.list_bundles()

                # Write Active Event (and optional dormant TBA schedule) to shuttle SSD only when changed
                if self._get_active_event is not None:
                    ev_state = self._get_active_event()
                    if ev_state is not None:
                        try:
                            await asyncio.to_thread(
                                self._write_json_if_changed,
                                shuttle_root / ".frc-event.json",
                                ev_state.model_dump(mode="json"),
                            )
                        except Exception as exc:
                            logger.debug("Writing shuttle event file skipped: %s", exc)

                if self.config.tba_enabled and self._get_schedule is not None:
                    sched = self._get_schedule()
                    if sched is not None:
                        try:
                            await asyncio.to_thread(
                                self._write_json_if_changed,
                                shuttle_root / ".frc-schedule.json",
                                sched.model_dump(mode="json"),
                            )
                        except Exception as exc:
                            logger.debug("Writing shuttle schedule skipped: %s", exc)

                for smanifest in shuttle_manifests:
                    if not smanifest.files:
                        continue
                    async with self._get_bundle_lock(smanifest.bundle_id):
                        if await self.ledger.is_bundle_superseded(
                            smanifest.bundle_id, bundle_updated_at=smanifest.updated_at
                        ):
                            continue
                        active_shuttle_files = [
                            e
                            for e in smanifest.files
                            if not await self.ledger.is_file_moved_or_deleted(
                                smanifest.bundle_id,
                                e.relative_path,
                                e.sha256,
                                ingested_at=e.ingested_at,
                                bundle_updated_at=smanifest.updated_at,
                            )
                        ]
                        if not active_shuttle_files:
                            continue
                        try:
                            sdir = shuttle_store.bundle_path(smanifest.event_dir, smanifest.match_dir)
                            bdir, existing_local = self.store.ensure_bundle(
                                event_code=smanifest.event_code,
                                season_year=smanifest.season_year,
                                match_type=smanifest.match_type,
                                match_number=smanifest.match_number,
                                display_name=smanifest.display_name,
                                event_dir=smanifest.event_dir,
                                match_dir=smanifest.match_dir,
                                bundle_id=smanifest.bundle_id,
                                bundle_kind=smanifest.bundle_kind,
                                drive_approval=smanifest.drive_approval,
                                custom_label=smanifest.custom_label,
                            )
                        except UnsafePathError as exc:
                            logger.warning(
                                "Skipping unsafe shuttle bundle %r: %s", smanifest.bundle_id, exc
                            )
                            continue
                        except OSError as exc:
                            if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                had_file_error = True
                                shuttle_low_disk = True
                                self.status.shuttle_safe_to_remove = False
                                self.invalidate_disk_usage_cache()
                                if self.status.shuttle_detail != "Low disk space on Pit PC":
                                    self.status.shuttle_detail = "Low disk space on Pit PC"
                                    await self._notify()
                                logger.warning(
                                    "Low disk creating shuttle bundle %s: %s",
                                    smanifest.bundle_id,
                                    exc,
                                )
                                continue
                            raise

                        prev_uploadable = should_upload_to_drive(existing_local)
                        if (
                            existing_local.drive_approval not in ("approved", "local_only")
                            and smanifest.drive_approval == "local_only"
                            and smanifest.bundle_kind != "staged"
                            and smanifest.event_code != "_STAGING"
                        ):
                            existing_local.drive_approval = "local_only"
                            try:
                                self.store.save_manifest(bdir, existing_local)
                            except OSError as exc:
                                if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                    had_file_error = True
                                    shuttle_low_disk = True
                                    self.status.shuttle_safe_to_remove = False
                                    self.invalidate_disk_usage_cache()
                                    if self.status.shuttle_detail != "Low disk space on Pit PC":
                                        self.status.shuttle_detail = "Low disk space on Pit PC"
                                        await self._notify()
                                    continue
                                raise

                        newly_added: list[BundleFileEntry] = []
                        bundle_had_error = False
                        try:
                            for entry in active_shuttle_files:
                                try:
                                    src = safe_join(sdir, entry.relative_path)
                                    dest = safe_join(bdir, entry.relative_path)
                                except UnsafePathError as exc:
                                    logger.warning(
                                        "Skipping unsafe shuttle file in %s: %s",
                                        smanifest.bundle_id,
                                        exc,
                                    )
                                    continue
                                if not src.is_file():
                                    continue
                                if await self.ledger.is_synced(
                                    smanifest.bundle_id,
                                    entry.relative_path,
                                    "pit_local",
                                    entry.sha256,
                                ) and dest.is_file():
                                    continue
                                if await self._local_file_valid(dest, entry):
                                    await self.ledger.mark_sync_status(
                                        bundle_id=smanifest.bundle_id,
                                        relative_path=entry.relative_path,
                                        target="pit_local",
                                        sha256=entry.sha256,
                                        status="complete",
                                    )
                                    try:
                                        self.store.record_file(
                                            bdir,
                                            entry,
                                            preserve_local_only=True,
                                            preserve_approval=True,
                                        )
                                    except FileNotFoundError:
                                        bundle_had_error = True
                                        break
                                    except OSError as exc:
                                        if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                            bundle_had_error = True
                                            had_file_error = True
                                            shuttle_low_disk = True
                                            self.status.shuttle_safe_to_remove = False
                                            self.invalidate_disk_usage_cache()
                                            if self.status.shuttle_detail != "Low disk space on Pit PC":
                                                self.status.shuttle_detail = "Low disk space on Pit PC"
                                                await self._notify()
                                            break
                                        raise
                                    newly_added.append(entry)
                                    continue

                                min_reserve = (
                                    MIN_FREE_VIDEO_BYTES
                                    if entry.category in ("field_video", "limelight_video")
                                    else MIN_FREE_LOG_BYTES
                                )
                                try:
                                    ensure_disk_space(
                                        dest.parent,
                                        needed_bytes=entry.size_bytes,
                                        min_free_bytes=min_reserve,
                                        label="Pit archive disk",
                                    )
                                except DiskSpaceError as exc:
                                    bundle_had_error = True
                                    had_file_error = True
                                    shuttle_low_disk = True
                                    self.status.shuttle_safe_to_remove = False
                                    self.invalidate_disk_usage_cache()
                                    detail_changed = (
                                        self.status.shuttle_detail != "Low disk space on Pit PC"
                                    )
                                    self.status.shuttle_detail = "Low disk space on Pit PC"
                                    logger.warning(
                                        "Stopping Shuttle copy for %s/%s: %s",
                                        smanifest.bundle_id,
                                        entry.relative_path,
                                        exc,
                                    )
                                    if detail_changed:
                                        await self._notify()
                                    continue

                                self.status.shuttle_syncing = True
                                self.status.shuttle_safe_to_remove = False
                                self.status.shuttle_detail = (
                                    f"Copying {smanifest.display_name}: {entry.original_filename}"
                                )
                                await self._notify()

                                try:
                                    await self._copy_verified_file(
                                        src, dest, entry.size_bytes, entry.sha256
                                    )
                                except Exception as exc:
                                    bundle_had_error = True
                                    had_file_error = True
                                    if isinstance(exc, DiskSpaceError) or (
                                        isinstance(exc, OSError) and exc.errno == errno.ENOSPC
                                    ):
                                        shuttle_low_disk = True
                                        self.invalidate_disk_usage_cache()
                                    logger.warning(
                                        "Failed copying shuttle file %s/%s: %s",
                                        smanifest.bundle_id,
                                        entry.relative_path,
                                        exc,
                                    )
                                    continue

                                try:
                                    self.store.record_file(
                                        bdir,
                                        entry,
                                        preserve_local_only=True,
                                        preserve_approval=True,
                                    )
                                except FileNotFoundError:
                                    dest.unlink(missing_ok=True)
                                    bundle_had_error = True
                                    break
                                except OSError as exc:
                                    if isinstance(exc, DiskSpaceError) or exc.errno == errno.ENOSPC:
                                        dest.unlink(missing_ok=True)
                                        bundle_had_error = True
                                        had_file_error = True
                                        shuttle_low_disk = True
                                        self.status.shuttle_safe_to_remove = False
                                        self.invalidate_disk_usage_cache()
                                        if self.status.shuttle_detail != "Low disk space on Pit PC":
                                            self.status.shuttle_detail = "Low disk space on Pit PC"
                                            await self._notify()
                                        break
                                    raise
                                await self.ledger.mark_sync_status(
                                    bundle_id=smanifest.bundle_id,
                                    relative_path=entry.relative_path,
                                    target="pit_local",
                                    sha256=entry.sha256,
                                    status="complete",
                                )
                                pulled_count += 1
                                newly_added.append(entry)
                        except BaseException:
                            current_local = self.store.load_manifest(bdir)
                            if (
                                current_local is not None
                                and not current_local.files
                                and current_local.bundle_kind != "staged"
                            ):
                                self.store.delete_bundle(current_local.bundle_id)
                            raise

                        local_manifest = self.store.load_manifest(bdir)
                        if local_manifest is None:
                            continue
                        if bundle_had_error and not local_manifest.files:
                            if local_manifest.bundle_kind != "staged":
                                self.store.delete_bundle(local_manifest.bundle_id)
                            continue

                        local_manifest, _ = self._reconcile_synced_bundle_metadata(
                            bdir,
                            local_manifest,
                            existing_local,
                            smanifest,
                            bundle_had_error=bundle_had_error,
                        )

                        if not bundle_had_error and (
                            newly_added or local_manifest.sync_state.shuttle_ssd != "complete"
                        ):
                            updated = self.store.update_sync_state(
                                local_manifest.bundle_id,
                                shuttle_ssd="complete",
                                pit_pc="complete",
                            )
                            if updated is not None:
                                local_manifest = updated
                        became_uploadable = not prev_uploadable and should_upload_to_drive(
                            local_manifest
                        )
                        if (newly_added or became_uploadable) and self._on_files_ingested is not None:
                            await self._on_files_ingested(bdir, local_manifest, newly_added)

                self.status.shuttle_syncing = False
                self.status.shuttle_safe_to_remove = not had_file_error
                if already_ready and pulled_count == 0 and not had_file_error:
                    return pulled_count
                if shuttle_low_disk:
                    self.status.shuttle_detail = "Low disk space on Pit PC"
                elif had_file_error:
                    self.status.shuttle_detail = (
                        f"Shuttle sync incomplete (+{pulled_count} file"
                        f"{'s' if pulled_count != 1 else ''}; check logs)"
                    )
                else:
                    self.status.shuttle_detail = (
                        f"SAFE TO REMOVE SHUTTLE · +{pulled_count} file"
                        f"{'s' if pulled_count != 1 else ''}"
                    )
                await self._notify()
                return pulled_count
            finally:
                if self.status.shuttle_syncing:
                    self.status.shuttle_syncing = False
                    await self._notify()

    async def _copy_verified_file(
        self, src: Path, dest: Path, expected_size: int, expected_sha256: str
    ) -> None:
        def _copy() -> None:
            with StreamingAtomicWriter(
                dest, expected_size=expected_size, expected_sha256=expected_sha256
            ) as writer:
                with open(src, "rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        writer.write(chunk)

        await asyncio.to_thread(_copy)
