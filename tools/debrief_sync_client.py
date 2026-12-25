"""Flight Crew Debrief Tablet Sync Client (runs on cart-docked Windows 11 debrief tablets).

Polls Cart Hub over Gigabit Ethernet (`http://10.1.18.250:8080/api/bundles?role=debrief`),
downloads the latest match bundle(s) (`.wpilog`, `.hoot`, `.dslog`, field video, Limelight clips)
into `C:\\FRC_DebriefData\\<Event>\\<Match>\\` with atomic SHA-256 verification, sends live
progress heartbeats to `/api/debrief/heartbeat`, and acknowledges completion via `/api/debrief/ack`
so the Cart touchscreen flashes GREEN ("DEBRIEF DEVICES READY TO UNPLUG").

Usage:
    python -m tools.debrief_sync_client --device-id debrief-1 --label "Debrief 1" --cart-url http://10.1.18.250:8080
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import stat
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import httpx
from frc_match_core import (
    BundleStore,
    MatchManifest,
    StreamingAtomicWriter,
    cleanup_part_files,
    compute_file_sha256,
)
from frc_match_core.http_security import (
    send_signed_cart_request,
    signed_cart_headers,
    verify_cart_pairing,
)
from frc_match_core.storage import UnsafePathError, safe_join

logger = logging.getLogger(__name__)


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


class DebriefSyncClient:
    """Pulls latest match bundles from Cart Hub onto a docked flight crew debrief tablet."""

    def __init__(
        self,
        *,
        device_id: str,
        label: str,
        cart_url: str = "http://10.1.18.250:8080",
        archive_root: Path = Path(r"C:\FRC_DebriefData"),
        max_recent_bundles: int = 3,
        poll_interval: float = 2.0,
        pairing_token: str = "",
    ) -> None:
        self.device_id = device_id
        self.label = label
        self.cart_url = cart_url.rstrip("/")
        self.store = BundleStore(archive_root)
        self.max_recent_bundles = max_recent_bundles
        self.poll_interval = poll_interval
        self.pairing_token = pairing_token
        self._stop_event = asyncio.Event()
        self._last_acked_signature: str | None = None
        self._sha256_cache: dict[tuple[str, int, int], str] = {}
        self._startup_cleaned: bool = False

    def cleanup_startup_parts(self) -> int:
        return cleanup_part_files(self.store.root)

    def stop(self) -> None:
        self._stop_event.set()

    def _store_cached_sha256(self, path: Path, size: int, mtime_ns: int, digest: str) -> None:
        path_str = str(path)
        for old_key in [k for k in self._sha256_cache if k[0] == path_str]:
            self._sha256_cache.pop(old_key, None)
        if len(self._sha256_cache) >= 4096:
            self._sha256_cache.clear()
        self._sha256_cache[(path_str, size, mtime_ns)] = digest

    def _evict_cached_bundle(self, bundle_dir: Path) -> None:
        prefix = str(bundle_dir)
        sep_prefix = prefix + os.sep
        for k in [k for k in self._sha256_cache if k[0] == prefix or k[0].startswith(sep_prefix)]:
            self._sha256_cache.pop(k, None)

    async def _cached_file_sha256(self, path: Path, size: int, mtime_ns: int) -> str:
        key = (str(path), size, mtime_ns)
        cached = self._sha256_cache.get(key)
        if cached is not None:
            return cached
        digest = await asyncio.to_thread(compute_file_sha256, path)
        self._store_cached_sha256(path, size, mtime_ns, digest)
        return digest

    async def _send_heartbeat(
        self,
        client: httpx.AsyncClient,
        *,
        status: str,
        bundle: MatchManifest | None = None,
        progress_pct: float = 0.0,
        files_synced: int = 0,
        detail: str = "",
    ) -> None:
        try:
            await send_signed_cart_request(
                client,
                self.cart_url,
                self.pairing_token,
                "POST",
                f"{self.cart_url}/api/debrief/heartbeat",
                json={
                    "device_id": self.device_id,
                    "label": self.label,
                    "status": status,
                    "synced_bundle_id": bundle.bundle_id if bundle else None,
                    "synced_display_name": bundle.display_name if bundle else None,
                    "progress_pct": progress_pct,
                    "files_synced": files_synced,
                    "detail": detail,
                },
            )
        except Exception:
            pass

    async def sync_once(self, *, http_client: httpx.AsyncClient | None = None) -> int:
        if not self._startup_cleaned:
            self._startup_cleaned = True
            await asyncio.to_thread(self.cleanup_startup_parts)
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(4.0, read=120.0))
        pulled = 0
        try:
            if self.pairing_token.strip():
                await verify_cart_pairing(client, self.cart_url, self.pairing_token)
            resp = await send_signed_cart_request(
                client,
                self.cart_url,
                self.pairing_token,
                "GET",
                f"{self.cart_url}/api/bundles",
                params={"role": "debrief"},
                verify_response=bool(self.pairing_token.strip()),
            )
            resp.raise_for_status()
            pending_hdr = resp.headers.get("x-cart-transcode-pending-bundles", "")
            pending_transcode = {b.strip() for b in pending_hdr.split(",") if b.strip()}
            pending_files: set[tuple[str, str]] = set()
            raw_pf = resp.headers.get("x-cart-transcode-pending-files", "")
            if raw_pf:
                try:
                    import json as _json

                    parsed_pf = _json.loads(raw_pf)
                    if isinstance(parsed_pf, list):
                        for pair in parsed_pf:
                            if isinstance(pair, list) and len(pair) == 2:
                                pending_files.add((str(pair[0]), str(pair[1]).replace("\\", "/")))
                except Exception as exc:
                    logger.debug("Ignoring malformed X-Cart-Transcode-Pending-Files header: %s", exc)
            manifests = [MatchManifest.model_validate(item) for item in resp.json()]
            valid_bundle_ids = {m.bundle_id for m in manifests}

            # Prune local bundles that were reassigned or deleted on Cart (including manifests == [])
            for local_b in self.store.list_bundles():
                if local_b.bundle_id not in valid_bundle_ids:
                    self._evict_cached_bundle(
                        self.store.bundle_path(local_b.event_dir, local_b.match_dir)
                    )
                    self.store.delete_bundle(local_b.bundle_id)

            if not manifests:
                self._last_acked_signature = None
                await self._send_heartbeat(client, status="idle", detail="Docked · Waiting for match")
                return 0

            targets = manifests[: self.max_recent_bundles]
            latest = targets[0]

            # Build per-bundle filtered file lists: prefer Cart-converted .mp4 over raw MJPEG .avi
            # and skip raw field videos still being normalized on Cart Hub.
            target_entries: list[tuple[MatchManifest, list]] = []
            for rmanifest in targets:
                mp4_rels = {
                    f.relative_path.replace("\\", "/")
                    for f in rmanifest.files
                    if f.category == "limelight_video" and f.original_filename.lower().endswith(".mp4")
                }
                is_converting = rmanifest.bundle_id in pending_transcode
                selected = []
                for entry in rmanifest.files:
                    norm_rel = entry.relative_path.replace("\\", "/")
                    if pending_files and (rmanifest.bundle_id, norm_rel) in pending_files:
                        continue
                    if (
                        entry.category == "limelight_video"
                        and entry.original_filename.lower().endswith(".avi")
                    ):
                        expected_mp4 = str(Path(entry.relative_path).with_suffix(".mp4")).replace("\\", "/")
                        if expected_mp4 in mp4_rels or is_converting:
                            continue
                    selected.append(entry)
                target_entries.append((rmanifest, selected))

            total_files = sum(len(entries) for _, entries in target_entries)
            done_files = 0
            had_missing_in_latest = False

            for rmanifest, entries in target_entries:
                # Names come from the Cart over the network: never write outside the local archive
                try:
                    bdir, _ = self.store.ensure_bundle(
                        event_code=rmanifest.event_code,
                        season_year=rmanifest.season_year,
                        match_type=rmanifest.match_type,
                        match_number=rmanifest.match_number,
                        display_name=rmanifest.display_name,
                        event_dir=rmanifest.event_dir,
                        match_dir=rmanifest.match_dir,
                        bundle_id=rmanifest.bundle_id,
                    )
                except UnsafePathError:
                    continue
                for entry in entries:
                    try:
                        dest = safe_join(bdir, entry.relative_path)
                    except UnsafePathError:
                        continue
                    try:
                        st = dest.stat()
                    except OSError:
                        st = None
                    if st is not None and stat.S_ISREG(st.st_mode) and st.st_size == entry.size_bytes:
                        if await self._cached_file_sha256(dest, st.st_size, st.st_mtime_ns) == entry.sha256:
                            done_files += 1
                            continue

                    pct = (done_files / max(1, total_files)) * 100.0
                    await self._send_heartbeat(
                        client,
                        status="syncing",
                        bundle=rmanifest,
                        progress_pct=pct,
                        files_synced=done_files,
                        detail=f"Pulling {rmanifest.display_name}: {entry.original_filename}",
                    )
                    encoded_rel = quote(entry.relative_path.replace("\\", "/"), safe="/")
                    file_url = (
                        f"{self.cart_url}/api/bundles/{quote(rmanifest.bundle_id, safe='')}/files/{encoded_rel}"
                    )
                    dl_params = {"role": "debrief"}
                    try:
                        dl_headers, _ = await signed_cart_headers(
                            client,
                            self.cart_url,
                            self.pairing_token,
                            "GET",
                            file_url,
                            params=dl_params,
                        )
                        async with client.stream(
                            "GET", file_url, params=dl_params, headers=dl_headers
                        ) as sresp:
                            sresp.raise_for_status()
                            writer = StreamingAtomicWriter(
                                dest, expected_size=entry.size_bytes, expected_sha256=entry.sha256
                            )
                            try:
                                await asyncio.to_thread(writer.open)
                                async for chunk in sresp.aiter_bytes(chunk_size=1024 * 1024):
                                    await asyncio.to_thread(writer.write, chunk)
                                await asyncio.to_thread(writer.commit)
                            except BaseException:
                                await asyncio.to_thread(writer.abort)
                                raise
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code == 404:
                            logger.warning(
                                "Skipping missing Cart file (%s/%s): HTTP 404",
                                rmanifest.bundle_id,
                                entry.relative_path,
                            )
                            if rmanifest.bundle_id == latest.bundle_id:
                                had_missing_in_latest = True
                            continue
                        raise

                    try:
                        st_new = dest.stat()
                        self._store_cached_sha256(
                            dest, st_new.st_size, st_new.st_mtime_ns, writer.sha256
                        )
                    except OSError:
                        pass
                    await asyncio.to_thread(
                        self.store.record_file, bdir, entry, reset_downstream_sync=False
                    )
                    pulled += 1
                    done_files += 1

                # Reconcile stale files moved out of this bundle on Cart; retain local .avi until .mp4 lands locally
                remote_rels = {f.relative_path.replace("\\", "/") for f in rmanifest.files}
                expected_rels = {e.relative_path.replace("\\", "/") for e in entries}
                local_m = self.store.load_manifest(bdir)
                if local_m is not None:
                    local_rels = {lf.relative_path.replace("\\", "/") for lf in local_m.files}
                    stale_rels: list[str] = []
                    for lf in local_m.files:
                        norm_rel = lf.relative_path.replace("\\", "/")
                        if norm_rel in expected_rels:
                            continue
                        if (
                            norm_rel in remote_rels
                            and pending_files
                            and (rmanifest.bundle_id, norm_rel) in pending_files
                        ):
                            continue
                        if (
                            lf.category == "limelight_video"
                            and lf.original_filename.lower().endswith(".avi")
                            and norm_rel in remote_rels
                        ):
                            expected_mp4 = PurePosixPath(norm_rel).with_suffix(".mp4").as_posix()
                            try:
                                mp4_on_disk = safe_join(bdir, expected_mp4).is_file()
                            except UnsafePathError:
                                mp4_on_disk = False
                            if expected_mp4 not in local_rels or not mp4_on_disk:
                                continue
                        stale_rels.append(lf.relative_path)
                    for s_rel in stale_rels:
                        try:
                            s_path = safe_join(bdir, s_rel)
                            for k in [k for k in self._sha256_cache if k[0] == str(s_path)]:
                                self._sha256_cache.pop(k, None)
                        except UnsafePathError:
                            pass
                        try:
                            self.store.delete_file(rmanifest.bundle_id, s_rel)
                        except OSError as exc:
                            logger.debug(
                                "Deferring stale file removal for %s/%s (%s)",
                                rmanifest.bundle_id,
                                s_rel,
                                exc,
                            )

            latest_entries = target_entries[0][1]
            if latest.bundle_id in pending_transcode:
                pct = min(95.0, (done_files / max(1, total_files + 1)) * 100.0)
                await self._send_heartbeat(
                    client,
                    status="syncing",
                    bundle=latest,
                    progress_pct=pct,
                    files_synced=done_files,
                    detail=f"Waiting for {latest.display_name} Limelight → MP4 conversion…",
                )
                return pulled

            if had_missing_in_latest:
                pct = (done_files / max(1, total_files)) * 100.0
                await self._send_heartbeat(
                    client,
                    status="syncing",
                    bundle=latest,
                    progress_pct=pct,
                    files_synced=done_files,
                    detail=f"{latest.display_name} partial sync · waiting for missing file",
                )
                return pulled

            sig = f"{latest.bundle_id}:{len(latest_entries)}:{','.join(f.sha256[:8] for f in latest_entries)}"
            if pulled > 0 or sig != self._last_acked_signature:
                ack_resp = await send_signed_cart_request(
                    client,
                    self.cart_url,
                    self.pairing_token,
                    "POST",
                    f"{self.cart_url}/api/debrief/ack",
                    json={
                        "device_id": self.device_id,
                        "label": self.label,
                        "bundle_id": latest.bundle_id,
                        "files_synced": len(latest_entries),
                    },
                )
                ack_resp.raise_for_status()
                self._last_acked_signature = sig
                logger.info(
                    "Debrief tablet '%s' ready for %s (%d files)",
                    self.label,
                    latest.bundle_id,
                    len(latest_entries),
                )
            else:
                await self._send_heartbeat(
                    client,
                    status="ready",
                    bundle=latest,
                    progress_pct=100.0,
                    files_synced=len(latest_entries),
                    detail=f"{latest.display_name} synced · Ready to grab",
                )
            return pulled
        except PermissionError as exc:
            logger.warning("Debrief pairing verification failed: %s", exc)
            return pulled
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403:
                try:
                    await exc.response.aread()
                except Exception:
                    pass
                detail = _extract_error_detail(exc.response)
                if not self.pairing_token.strip():
                    logger.warning(
                        "Cart Hub requires a pairing token (%s) — "
                        "pass --pairing-token or set MARS_PAIRING_TOKEN.",
                        detail,
                    )
                else:
                    logger.warning(
                        "Cart Hub rejected pairing (%s) — "
                        "check --pairing-token / MARS_PAIRING_TOKEN.",
                        detail,
                    )
                return pulled
            raise
        except (httpx.ConnectError, httpx.TimeoutException, OSError):
            return pulled
        finally:
            if own_client:
                await client.aclose()

    async def run(self) -> None:
        logger.info("Debrief sync client '%s' watching %s -> %s", self.label, self.cart_url, self.store.root)
        await asyncio.to_thread(self.cleanup_startup_parts)
        self._startup_cleaned = True
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as exc:
                logger.warning("Debrief sync error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass


def main() -> None:
    default_host = socket.gethostname()
    parser = argparse.ArgumentParser(description="Team 118 Flight Crew Debrief Tablet Sync Client")
    parser.add_argument("--device-id", default=default_host.lower())
    parser.add_argument("--label", default=default_host)
    parser.add_argument("--cart-url", default="http://10.1.18.250:8080")
    parser.add_argument("--archive-root", type=Path, default=Path(r"C:\FRC_DebriefData"))
    parser.add_argument("--max-recent", type=int, default=3)
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--pairing-token", default=os.environ.get("MARS_PAIRING_TOKEN", ""))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    client = DebriefSyncClient(
        device_id=args.device_id,
        label=args.label,
        cart_url=args.cart_url,
        archive_root=args.archive_root,
        max_recent_bundles=args.max_recent,
        poll_interval=args.poll_interval,
        pairing_token=args.pairing_token,
    )
    asyncio.run(client.run())


if __name__ == "__main__":
    main()
