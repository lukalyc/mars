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
import socket
from pathlib import Path
from urllib.parse import quote

import httpx
from frc_match_core import BundleStore, MatchManifest, StreamingAtomicWriter, compute_file_sha256
from frc_match_core.storage import UnsafePathError, safe_join

logger = logging.getLogger(__name__)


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
    ) -> None:
        self.device_id = device_id
        self.label = label
        self.cart_url = cart_url.rstrip("/")
        self.store = BundleStore(archive_root)
        self.max_recent_bundles = max_recent_bundles
        self.poll_interval = poll_interval
        self._stop_event = asyncio.Event()
        self._last_acked_signature: str | None = None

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
            await client.post(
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
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(4.0, read=120.0))
        pulled = 0
        try:
            resp = await client.get(f"{self.cart_url}/api/bundles", params={"role": "debrief"})
            resp.raise_for_status()
            pending_hdr = resp.headers.get("x-cart-transcode-pending-bundles", "")
            pending_transcode = {b.strip() for b in pending_hdr.split(",") if b.strip()}
            manifests = [MatchManifest.model_validate(item) for item in resp.json()]
            if not manifests:
                await self._send_heartbeat(client, status="idle", detail="Docked · Waiting for match")
                return 0

            targets = manifests[: self.max_recent_bundles]
            latest = targets[0]
            valid_bundle_ids = {m.bundle_id for m in manifests}

            # Prune local bundles that were reassigned or deleted on Cart
            for local_b in self.store.list_bundles():
                if local_b.bundle_id not in valid_bundle_ids:
                    self.store.delete_bundle(local_b.bundle_id)

            # Build per-bundle filtered file lists: prefer Cart-converted .mp4 over raw MJPEG .avi
            # so debrief tablets receive directly playable Limelight video without duplicate .avi bloat.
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
                    if (
                        dest.is_file()
                        and dest.stat().st_size == entry.size_bytes
                        and compute_file_sha256(dest) == entry.sha256
                    ):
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
                    with StreamingAtomicWriter(
                        dest, expected_size=entry.size_bytes, expected_sha256=entry.sha256
                    ) as writer:
                        async with client.stream("GET", file_url, params={"role": "debrief"}) as sresp:
                            sresp.raise_for_status()
                            async for chunk in sresp.aiter_bytes(chunk_size=1024 * 1024):
                                writer.write(chunk)
                    self.store.record_file(bdir, entry, reset_downstream_sync=False)
                    pulled += 1
                    done_files += 1

                # Reconcile stale files moved out of this bundle on Cart (except intentional .avi->.mp4 replacement)
                expected_rels = {e.relative_path.replace("\\", "/") for e in entries}
                local_m = self.store.load_manifest(bdir)
                if local_m is not None:
                    stale_rels = [
                        lf.relative_path
                        for lf in local_m.files
                        if lf.relative_path.replace("\\", "/") not in expected_rels
                    ]
                    for s_rel in stale_rels:
                        self.store.delete_file(rmanifest.bundle_id, s_rel)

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

            sig = f"{latest.bundle_id}:{len(latest_entries)}:{','.join(f.sha256[:8] for f in latest_entries)}"
            if pulled > 0 or sig != self._last_acked_signature:
                await client.post(
                    f"{self.cart_url}/api/debrief/ack",
                    json={
                        "device_id": self.device_id,
                        "label": self.label,
                        "bundle_id": latest.bundle_id,
                        "files_synced": len(latest_entries),
                    },
                )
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
        except (httpx.ConnectError, httpx.TimeoutException, OSError):
            return pulled
        finally:
            if own_client:
                await client.aclose()

    async def run(self) -> None:
        logger.info("Debrief sync client '%s' watching %s -> %s", self.label, self.cart_url, self.store.root)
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
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    client = DebriefSyncClient(
        device_id=args.device_id,
        label=args.label,
        cart_url=args.cart_url,
        archive_root=args.archive_root,
        max_recent_bundles=args.max_recent,
        poll_interval=args.poll_interval,
    )
    asyncio.run(client.run())


if __name__ == "__main__":
    main()
