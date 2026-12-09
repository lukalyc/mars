"""Idempotent ingestion engine syncing match bundles from Cart Hub HTTP or FRC_SHUTTLE SSD."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from frc_match_core import (
    BundleFileEntry,
    BundleStore,
    MatchManifest,
    ShuttleMarker,
    StreamingAtomicWriter,
    TransferLedger,
    UpdateWorkflowState,
    compute_file_sha256,
)
from frc_match_core.http_security import (
    PAIRING_CHALLENGE_HEADER,
    PAIRING_NONCE_HEADER,
    PAIRING_RESPONSE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    compute_cart_challenge_proof,
    compute_pit_request_signature,
    new_pairing_challenge,
    split_host,
    verify_cart_response,
)
from frc_match_core.storage import UnsafePathError, safe_join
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
    resp = await client.get(f"{base}/api/health", params={"challenge": challenge})
    resp.raise_for_status()
    actual = str(resp.json().get("pairing_proof") or "").strip().lower()
    expected = compute_cart_challenge_proof(token, challenge)
    if not actual or not actual.isascii() or not hmac.compare_digest(actual, expected):
        raise PermissionError(f"Cart Hub at {base} failed pairing verification.")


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
            response.headers.get("X-Cart-Transcode-Pending-Bundles", ""),
            response.headers.get(PAIRING_RESPONSE_HEADER),
        )
        if not ok:
            raise PermissionError(f"Cart Hub at {base_url} sent a response that failed pairing verification.")
    return response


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

    rclone_available: bool = False
    upload_active_file: str | None = None
    upload_pending_count: int = 0
    upload_failed_count: int = 0
    upload_last_error: str | None = None

    matches_total: int = 0
    archive_root: str = ""

    app_version: str = "0.0.0"
    latest_version: str | None = None
    pit_update_available: bool = False
    cart_version: str | None = None
    cart_update_available: bool = False
    update_state: UpdateWorkflowState = "idle"
    update_detail: str = ""
    update_error: str | None = None
    update_dismissed: bool = False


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
    ) -> None:
        self.config = config
        self.store = store
        self.ledger = ledger
        self.status = status
        self._on_files_ingested = on_files_ingested
        self._on_status_change = on_status_change
        self._on_cart_connected = on_cart_connected
        self._sync_lock = asyncio.Lock()

    async def _notify(self) -> None:
        self.status.matches_total = len(self.store.list_bundles())
        if self._on_status_change is not None:
            await self._on_status_change()

    def _local_file_valid(self, local_path: Path, entry: BundleFileEntry) -> bool:
        if not local_path.is_file() or local_path.stat().st_size != entry.size_bytes:
            return False
        return compute_file_sha256(local_path) == entry.sha256

    async def send_to_cart(
        self, client: httpx.AsyncClient, base_url: str, method: str, url: str, **kwargs: Any
    ) -> httpx.Response:
        return await send_signed_cart_request(
            client, base_url, self.config.pairing_token, method, url, **kwargs
        )

    def is_cart_url_allowed(self, base_url: str) -> bool:
        """Return True iff ``base_url`` is permitted by ``allowed_cart_hosts`` (when configured)."""
        allowed = {split_host(h) for h in self.config.allowed_cart_hosts if h.strip()}
        if not allowed:
            return True
        if self.config.cart_hub_url:
            allowed.add(split_host(urlsplit(self.config.cart_hub_url).netloc))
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
        async with self._sync_lock:
            base = base_url.rstrip("/")
            own_client = http_client is None
            client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(5.0, read=120.0))
            pulled_count = 0
            try:
                await self.verify_cart_trust(base, client)
                resp = await self.send_to_cart(
                    client, base, "GET", f"{base}/api/bundles", params={"role": "pit"}, verify_response=True
                )
                resp.raise_for_status()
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

                for rmanifest in remote_manifests:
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
                        )
                    except UnsafePathError as exc:
                        logger.warning("Skipping unsafe Cart bundle %r: %s", rmanifest.bundle_id, exc)
                        continue

                    newly_added: list[BundleFileEntry] = []
                    for entry in rmanifest.files:
                        try:
                            dest = safe_join(bdir, entry.relative_path)
                        except UnsafePathError as exc:
                            logger.warning("Skipping unsafe Cart file in %s: %s", rmanifest.bundle_id, exc)
                            continue
                        if await self.ledger.is_synced(
                            rmanifest.bundle_id, entry.relative_path, "pit_local", entry.sha256
                        ) and dest.is_file():
                            continue
                        if self._local_file_valid(dest, entry):
                            await self.ledger.mark_sync_status(
                                bundle_id=rmanifest.bundle_id,
                                relative_path=entry.relative_path,
                                target="pit_local",
                                sha256=entry.sha256,
                                status="complete",
                            )
                            self.store.record_file(bdir, entry)
                            newly_added.append(entry)
                            continue

                        self.status.cart_syncing = True
                        self.status.cart_detail = f"Pulling {rmanifest.display_name}: {entry.original_filename}"
                        await self._notify()
                        logger.info(
                            "Pulling from Cart Hub: %s / %s (%.1f MB)",
                            rmanifest.bundle_id,
                            entry.relative_path,
                            entry.size_bytes / (1024 * 1024),
                        )

                        encoded_rel = quote(entry.relative_path.replace("\\", "/"), safe="/")
                        file_url = f"{base}/api/bundles/{quote(rmanifest.bundle_id, safe='')}/files/{encoded_rel}"
                        async with StreamingAtomicWriter(
                            dest, expected_size=entry.size_bytes, expected_sha256=entry.sha256
                        ) as writer:
                            async with client.stream(
                                "GET", file_url, params={"role": "pit"}
                            ) as stream_resp:
                                stream_resp.raise_for_status()
                                async for chunk in stream_resp.aiter_bytes(chunk_size=1024 * 1024):
                                    writer.write(chunk)

                        self.store.record_file(bdir, entry)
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

                    local_manifest = existing_local
                    if newly_added or existing_local.sync_state.pit_pc != "complete":
                        updated = self.store.update_sync_state(rmanifest.bundle_id, pit_pc="complete")
                        if updated is not None:
                            local_manifest = updated
                    if local_manifest and newly_added and self._on_files_ingested is not None:
                        await self._on_files_ingested(bdir, local_manifest, newly_added)

                    # Only acknowledge Pit sync back to Cart Hub when Cart still thinks Pit is pending
                    if newly_added or rmanifest.sync_state.pit_pc != "complete":
                        try:
                            ack_url = f"{base}/api/bundles/{quote(rmanifest.bundle_id, safe='')}/ack-pit-sync"
                            await self.send_to_cart(client, base, "POST", ack_url)
                        except Exception:
                            pass

                self.status.cart_syncing = False
                new_detail = (
                    f"Synced · +{pulled_count} file{'s' if pulled_count != 1 else ''}"
                    if pulled_count > 0
                    else "Connected · Up to date"
                )
                self.status.cart_detail = new_detail
                if not was_connected or pulled_count > 0 or prev_detail != new_detail:
                    await self._notify()
                if self._on_cart_connected is not None:
                    await self._on_cart_connected(base, client)
                return pulled_count
            finally:
                self.status.cart_syncing = False
                if own_client:
                    await client.aclose()

    def validate_shuttle_marker(self, shuttle_root: Path) -> ShuttleMarker | None:
        marker_file = shuttle_root / ".frc-shuttle.json"
        if not marker_file.is_file():
            return None
        try:
            data = json.loads(marker_file.read_text(encoding="utf-8"))
            marker = ShuttleMarker.model_validate(data)
            if marker.label != "FRC_SHUTTLE":
                return None
            return marker
        except Exception:
            return None

    async def sync_from_shuttle_dir(self, shuttle_root: Path) -> int:
        """Ingest new bundles from an attached `FRC_SHUTTLE` volume."""
        marker = self.validate_shuttle_marker(shuttle_root)
        if marker is None:
            return 0

        async with self._sync_lock:
            self.status.shuttle_connected = True
            self.status.shuttle_mount = str(shuttle_root)
            self.status.shuttle_syncing = True
            self.status.shuttle_safe_to_remove = False
            self.status.shuttle_detail = f"Scanning {shuttle_root}..."
            await self._notify()

            shuttle_store = BundleStore(shuttle_root)
            shuttle_manifests = shuttle_store.list_bundles()
            pulled_count = 0

            for smanifest in shuttle_manifests:
                try:
                    sdir = shuttle_store.bundle_path(smanifest.event_dir, smanifest.match_dir)
                    bdir, _ = self.store.ensure_bundle(
                        event_code=smanifest.event_code,
                        season_year=smanifest.season_year,
                        match_type=smanifest.match_type,
                        match_number=smanifest.match_number,
                        display_name=smanifest.display_name,
                        event_dir=smanifest.event_dir,
                        match_dir=smanifest.match_dir,
                        bundle_id=smanifest.bundle_id,
                    )
                except UnsafePathError as exc:
                    logger.warning("Skipping unsafe shuttle bundle %r: %s", smanifest.bundle_id, exc)
                    continue

                newly_added: list[BundleFileEntry] = []
                for entry in smanifest.files:
                    try:
                        src = safe_join(sdir, entry.relative_path)
                        dest = safe_join(bdir, entry.relative_path)
                    except UnsafePathError as exc:
                        logger.warning("Skipping unsafe shuttle file in %s: %s", smanifest.bundle_id, exc)
                        continue
                    if not src.is_file():
                        continue
                    if await self.ledger.is_synced(
                        smanifest.bundle_id, entry.relative_path, "pit_local", entry.sha256
                    ) and dest.is_file():
                        continue
                    if self._local_file_valid(dest, entry):
                        await self.ledger.mark_sync_status(
                            bundle_id=smanifest.bundle_id,
                            relative_path=entry.relative_path,
                            target="pit_local",
                            sha256=entry.sha256,
                            status="complete",
                        )
                        self.store.record_file(bdir, entry)
                        newly_added.append(entry)
                        continue

                    self.status.shuttle_detail = (
                        f"Copying {smanifest.display_name}: {entry.original_filename}"
                    )
                    await self._notify()

                    await self._copy_verified_file(src, dest, entry.size_bytes, entry.sha256)
                    self.store.record_file(bdir, entry)
                    await self.ledger.mark_sync_status(
                        bundle_id=smanifest.bundle_id,
                        relative_path=entry.relative_path,
                        target="pit_local",
                        sha256=entry.sha256,
                        status="complete",
                    )
                    pulled_count += 1
                    newly_added.append(entry)

                local_manifest = self.store.update_sync_state(
                    smanifest.bundle_id, shuttle_ssd="complete", pit_pc="complete"
                )
                if local_manifest and newly_added and self._on_files_ingested is not None:
                    await self._on_files_ingested(bdir, local_manifest, newly_added)

            self.status.shuttle_syncing = False
            self.status.shuttle_safe_to_remove = True
            self.status.shuttle_detail = (
                f"SAFE TO REMOVE SHUTTLE · +{pulled_count} file{'s' if pulled_count != 1 else ''}"
            )
            await self._notify()
            return pulled_count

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
