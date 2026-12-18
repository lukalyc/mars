"""Background GitHub Release checker, local package cache, and Pit-to-Cart OTA orchestrator."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from frc_match_core import (
    NodeVersionResponse,
    StreamingAtomicWriter,
    UpdateOfferPayload,
    UpdateWorkflowState,
    atomic_write_json,
    compute_file_sha256,
    get_installed_version,
    is_managed_install,
    is_newer_version,
    launch_detached_deploy,
    load_cart_config_migrations,
    normalize_version,
    read_local_github_token,
    read_ota_log_tail,
    read_ota_progress,
    require_valid_release_signature,
    validate_cart_config_overrides,
)
from frc_match_core.http_security import split_host
from frc_match_core.models import utc_now
from frc_match_core.storage import UnsafePathError, safe_join, safe_path_segment
from frc_match_core.updater import ota_progress_file_path
from pydantic import BaseModel, Field

from .config import PitConfig
from .sync_engine import (
    PitLiveStatus,
    send_signed_cart_request,
    send_signed_multipart_file_upload,
    verify_cart_pairing,
)

logger = logging.getLogger(__name__)


class ReleaseMetadata(BaseModel):
    """Latest release metadata discovered from the GitHub Releases API."""

    version: str
    tag: str
    published_at: str = ""
    release_notes: str = ""
    asset_name: str = ""
    asset_id: int | None = None
    asset_download_url: str = ""
    asset_size_mb: float | None = None
    sha256: str = ""
    signature: str = ""


class PitUpdateSnapshot(BaseModel):
    """Complete Pit + Cart software update state exposed at `GET /api/updates`."""

    pit_version: str
    pit_install_managed: bool
    latest_version: str | None = None
    latest_tag: str | None = None
    latest_published_at: str | None = None
    latest_release_notes: str = ""
    latest_asset_name: str | None = None
    latest_asset_size_mb: float | None = None
    latest_sha256: str | None = None
    pit_update_available: bool = False
    cart_connected: bool = False
    cart_url: str | None = None
    cart_version: str | None = None
    cart_install_managed: bool = False
    cart_update_available: bool = False
    cart_update_state: UpdateWorkflowState = "idle"
    state: UpdateWorkflowState = "idle"
    detail: str = ""
    error: str | None = None
    last_checked_at: str | None = None
    dismissed_version: str | None = None
    has_github_token: bool = False
    progress_pct: float | None = None
    log_tail: list[str] = Field(default_factory=list)
    cart_config: dict[str, Any] = Field(default_factory=dict)
    cart_config_schema: list[dict[str, Any]] = Field(default_factory=list)
    cart_config_overrides: dict[str, Any] = Field(default_factory=dict)
    cart_config_missing_keys: list[str] = Field(default_factory=list)


ReleaseFetcher = Callable[[], Awaitable[ReleaseMetadata | None]]
PackageDownloader = Callable[[ReleaseMetadata], Awaitable[tuple[Path, str]]]
DeployExecutor = Callable[..., Path]


class PitUpdateManager:
    """Checks GitHub for official releases and orchestrates Pit & Cart OTA updates."""

    def __init__(
        self,
        config: PitConfig,
        status: PitLiveStatus,
        *,
        on_status_change: Callable[[], Awaitable[None]] | None = None,
        release_fetcher: ReleaseFetcher | None = None,
        package_downloader: PackageDownloader | None = None,
        deploy_executor: DeployExecutor | None = None,
    ) -> None:
        self.config = config
        self.status = status
        self._on_status_change = on_status_change
        self._release_fetcher = release_fetcher
        self._package_downloader = package_downloader
        self._deploy_executor = deploy_executor

        self.pit_version: str = get_installed_version(config.install_root)
        self.pit_install_managed: bool = is_managed_install(config.install_root)
        self.latest: ReleaseMetadata | None = None
        self.cart_version: str | None = None
        self.cart_install_managed: bool = False
        self.cart_update_state: UpdateWorkflowState = "idle"
        self.state: UpdateWorkflowState = "idle"
        self.detail: str = ""
        self.error: str | None = None
        self.last_checked_at: str | None = None
        self.dismissed_version: str | None = None
        self.progress_pct: float | None = None
        self.cart_config: dict[str, Any] = {}
        self.cart_config_overrides: dict[str, Any] = self._load_persisted_cart_overrides()
        self.cart_log_tail: list[str] = []

        self._stop_event = asyncio.Event()
        self._op_lock = asyncio.Lock()
        self._op_active: bool = False
        self._bg_op_task: asyncio.Task[Any] | None = None
        self._bg_push_task: asyncio.Task[Any] | None = None
        self._last_notified_cart_key: tuple[str, str] | None = None

        self._sync_live_status_fields()

    @property
    def cache_dir(self) -> Path:
        return self.config.data_root_dir / "updates" / "cache"

    @property
    def cart_overrides_path(self) -> Path:
        return self.config.data_root_dir / "updates" / "cart-config-overrides.json"

    def _load_persisted_cart_overrides(self) -> dict[str, Any]:
        p = self.cart_overrides_path
        if not p.is_file():
            return {}
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                return validate_cart_config_overrides(raw)
        except Exception as exc:
            logger.debug("Ignoring invalid persisted cart_config_overrides at %s: %s", p, exc)
        return {}

    def _persist_cart_overrides(self) -> None:
        if not self.cart_config_overrides:
            self.cart_overrides_path.unlink(missing_ok=True)
            return
        atomic_write_json(self.cart_overrides_path, self.cart_config_overrides)

    def clear_cart_config_overrides(self) -> None:
        self.cart_config_overrides = {}
        self.cart_overrides_path.unlink(missing_ok=True)

    def _clear_pit_progress_file(self) -> None:
        ota_progress_file_path(self.config.data_root_dir, "Pit").unlink(missing_ok=True)

    def start_background_operation(self, coro_factory: Callable[[], Awaitable[Any]]) -> bool:
        """Atomically start one background OTA task without a check-then-act lock race."""
        if self._op_active or self._op_lock.locked():
            return False
        if self._bg_op_task is not None and not self._bg_op_task.done():
            return False
        self._op_active = True

        async def _runner() -> None:
            try:
                await coro_factory()
            finally:
                self._op_active = False

        self._bg_op_task = asyncio.create_task(_runner())
        return True

    @property
    def pit_update_available(self) -> bool:
        return bool(self.latest and is_newer_version(self.latest.version, self.pit_version))

    @property
    def cart_update_available(self) -> bool:
        return bool(
            self.status.cart_connected
            and self.cart_version
            and self.latest
            and is_newer_version(self.latest.version, self.cart_version)
        )

    def _sync_live_status_fields(self) -> None:
        latest_ver = self.latest.version if self.latest else None
        self.status.app_version = self.pit_version
        self.status.latest_version = latest_ver
        self.status.pit_update_available = self.pit_update_available
        self.status.cart_version = self.cart_version if self.status.cart_connected else None
        self.status.cart_update_available = self.cart_update_available
        self.status.update_state = self.state
        self.status.update_detail = self.detail
        self.status.update_error = self.error
        self.status.update_dismissed = bool(latest_ver and self.dismissed_version == latest_ver)
        self.status.update_progress_pct = self.progress_pct

    def _compute_cart_schema_and_missing(self) -> tuple[list[dict[str, Any]], list[str]]:
        zip_candidate: Path | None = None
        if self.latest is not None:
            raw_fname = self.latest.asset_name or f"team118-mars-{self.latest.version}.zip"
            try:
                safe_fname = safe_path_segment(Path(raw_fname).name)
                cand = safe_join(self.cache_dir, safe_fname)
                if cand.is_file():
                    zip_candidate = cand
            except UnsafePathError:
                pass
        schema = load_cart_config_migrations(
            zip_path=zip_candidate,
            install_root=Path(self.config.install_root) if self.config.install_root else None,
        )
        missing: list[str] = []
        if self.cart_config:
            for item in schema:
                key = str(item.get("key") or "")
                if not key:
                    continue
                if item.get("required_if_missing") and key not in self.cart_config and key not in self.cart_config_overrides:
                    missing.append(key)
        return schema, missing

    def set_cart_config_overrides(self, raw_overrides: dict[str, Any]) -> dict[str, Any]:
        validated = validate_cart_config_overrides(raw_overrides)
        self.cart_config_overrides = {**self.cart_config_overrides, **validated}
        self._persist_cart_overrides()
        return dict(self.cart_config_overrides)

    async def _notify(self) -> None:
        self._sync_live_status_fields()
        if self._on_status_change is not None:
            await self._on_status_change()

    def build_snapshot(self) -> PitUpdateSnapshot:
        token = read_local_github_token(self.config.github_token_file)
        effective_state = self.state
        effective_detail = self.detail
        effective_error = self.error
        effective_pct = self.progress_pct
        log_tail: list[str] = []

        if self.state in ("installing", "restarting", "error"):
            disk_prog = read_ota_progress(self.config.data_root_dir, "Pit")
            if disk_prog is not None:
                if disk_prog.progress_pct is not None:
                    effective_pct = disk_prog.progress_pct
                if disk_prog.detail:
                    effective_detail = disk_prog.detail
                if disk_prog.error:
                    effective_error = disk_prog.error
                    effective_state = "error"
            log_tail = read_ota_log_tail(self.config.data_root_dir, "Pit", max_lines=80)
        elif self.cart_log_tail:
            log_tail = list(self.cart_log_tail)

        schema, missing = self._compute_cart_schema_and_missing()
        return PitUpdateSnapshot(
            pit_version=self.pit_version,
            pit_install_managed=self.pit_install_managed or self._deploy_executor is not None,
            latest_version=self.latest.version if self.latest else None,
            latest_tag=self.latest.tag if self.latest else None,
            latest_published_at=self.latest.published_at if self.latest else None,
            latest_release_notes=self.latest.release_notes if self.latest else "",
            latest_asset_name=self.latest.asset_name if self.latest else None,
            latest_asset_size_mb=self.latest.asset_size_mb if self.latest else None,
            latest_sha256=self.latest.sha256 if self.latest else None,
            pit_update_available=self.pit_update_available,
            cart_connected=self.status.cart_connected,
            cart_url=self.status.cart_url,
            cart_version=self.cart_version if self.status.cart_connected else None,
            cart_install_managed=self.cart_install_managed,
            cart_update_available=self.cart_update_available,
            cart_update_state=self.cart_update_state if self.status.cart_connected else "idle",
            state=effective_state,
            detail=effective_detail,
            error=effective_error,
            last_checked_at=self.last_checked_at,
            dismissed_version=self.dismissed_version,
            has_github_token=bool(token),
            progress_pct=effective_pct,
            log_tail=log_tail,
            cart_config=dict(self.cart_config) if self.status.cart_connected else {},
            cart_config_schema=schema,
            cart_config_overrides=dict(self.cart_config_overrides),
            cart_config_missing_keys=missing if self.status.cart_connected else [],
        )

    async def dismiss_current_update(self) -> PitUpdateSnapshot:
        if self.latest:
            self.dismissed_version = self.latest.version
        await self._notify()
        return self.build_snapshot()

    async def mark_cart_disconnected(self) -> None:
        self._last_notified_cart_key = None
        self.cart_update_state = "idle"
        self._sync_live_status_fields()

    async def _default_fetch_release(self) -> ReleaseMetadata | None:
        token = read_local_github_token(self.config.github_token_file)
        timeout = httpx.Timeout(8.0, read=15.0)
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "Team118-MARS-PitAgent-Updater",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        async with httpx.AsyncClient(timeout=timeout) as client:
            try:
                api_url = f"https://api.github.com/repos/{self.config.update_repo}/releases/latest"
                resp = await client.get(api_url, headers=headers)
                if resp.status_code == 200:
                    rel = resp.json()
                    tag = str(rel.get("tag_name") or "").strip()
                    if tag:
                        assets = rel.get("assets") or []
                        zip_asset = next(
                            (a for a in assets if str(a.get("name", "")).endswith(".zip")),
                            None,
                        )
                        sha_asset = next(
                            (a for a in assets if str(a.get("name", "")).endswith(".sha256")),
                            None,
                        )
                        sig_asset = next(
                            (a for a in assets if str(a.get("name", "")).endswith(".sig")),
                            None,
                        )
                        sha_val = ""
                        if sha_asset:
                            sha_val = await self._fetch_text_asset(client, sha_asset, token, first_token=True)
                        sig_val = ""
                        if sig_asset:
                            sig_val = await self._fetch_text_asset(client, sig_asset, token, first_token=True)
                        return ReleaseMetadata(
                            version=normalize_version(tag),
                            tag=tag,
                            published_at=str(rel.get("published_at") or ""),
                            release_notes=str(rel.get("body") or ""),
                            asset_name=str(zip_asset["name"]) if zip_asset else "",
                            asset_id=int(zip_asset["id"]) if zip_asset else None,
                            asset_download_url=(
                                str(zip_asset.get("browser_download_url") or "")
                                if zip_asset
                                else ""
                            ),
                            asset_size_mb=(
                                round(int(zip_asset["size"]) / (1024 * 1024), 1)
                                if zip_asset and zip_asset.get("size")
                                else None
                            ),
                            sha256=sha_val.lower(),
                            signature=sig_val,
                        )
            except Exception as exc:
                logger.debug("GitHub Releases API check failed: %s", exc)
        return None

    async def _fetch_text_asset(
        self,
        client: httpx.AsyncClient,
        asset: dict[str, Any],
        token: str,
        *,
        first_token: bool = False,
    ) -> str:
        text = ""
        if token and asset.get("id"):
            url = f"https://api.github.com/repos/{self.config.update_repo}/releases/assets/{int(asset['id'])}"
            resp = await client.get(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/octet-stream",
                    "User-Agent": "Team118-MARS-PitAgent-Updater",
                },
                follow_redirects=False,
            )
            if resp.status_code in (301, 302, 303, 307, 308) and "location" in resp.headers:
                dl = await client.get(resp.headers["location"], follow_redirects=True)
                if dl.status_code == 200:
                    text = dl.text.strip()
            elif resp.status_code == 200:
                text = resp.text.strip()
        elif asset.get("browser_download_url"):
            dl = await client.get(
                str(asset["browser_download_url"]),
                headers={"User-Agent": "Team118-MARS-PitAgent-Updater"},
                follow_redirects=True,
            )
            if dl.status_code == 200:
                text = dl.text.strip()
        if not text:
            return ""
        return text.split()[0] if first_token else text

    async def check_for_updates(self) -> PitUpdateSnapshot:
        """Query GitHub for the latest official release and refresh Pit/Cart availability."""
        prev_state = self.state
        if prev_state not in ("downloading", "transferring", "installing", "restarting"):
            self.state = "checking"
            self.detail = "Checking GitHub Releases…"
            self.error = None
            await self._notify()

        try:
            fetcher = self._release_fetcher or self._default_fetch_release
            found = await fetcher()
            self.last_checked_at = utc_now().isoformat()
            if found is not None:
                self.latest = found
            if prev_state not in ("downloading", "transferring", "installing", "restarting"):
                if self.pit_update_available or self.cart_update_available:
                    self.state = "available"
                    self.detail = f"v{self.latest.version} available" if self.latest else ""
                elif self.latest is not None:
                    self.state = "up_to_date"
                    self.detail = f"Up to date (v{self.pit_version})"
                else:
                    self.state = "idle"
                    self.detail = "Offline or unable to reach GitHub Releases"
        except Exception as exc:
            logger.warning("Update check failed: %s", exc)
            if prev_state not in ("downloading", "transferring", "installing", "restarting"):
                self.state = "error"
                self.error = str(exc)
                self.detail = f"Update check failed: {exc}"

        await self._notify()
        return self.build_snapshot()

    async def _default_download_package(self, rel: ReleaseMetadata) -> tuple[Path, str]:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        raw_fname = rel.asset_name or f"team118-mars-{rel.version}.zip"
        fname = safe_path_segment(Path(raw_fname).name)
        dest_zip = safe_join(self.cache_dir, fname)

        # Reuse verified local cache if already downloaded
        if dest_zip.is_file() and rel.sha256:
            existing_sha = compute_file_sha256(dest_zip).lower()
            if existing_sha == rel.sha256.lower():
                logger.info("Reusing cached release package %s", dest_zip)
                return dest_zip, existing_sha

        token = read_local_github_token(self.config.github_token_file)
        timeout = httpx.Timeout(15.0, read=180.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            asset_id = rel.asset_id
            download_url = rel.asset_download_url
            expected_sha = rel.sha256

            if not download_url and asset_id is None:
                api_url = f"https://api.github.com/repos/{self.config.update_repo}/releases/tags/{rel.tag}"
                req_headers = {
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "Team118-MARS-PitAgent-Updater",
                }
                if token:
                    req_headers["Authorization"] = f"Bearer {token}"
                r = await client.get(api_url, headers=req_headers)
                r.raise_for_status()
                data = r.json()
                assets = data.get("assets") or []
                zip_asset = next((a for a in assets if str(a.get("name", "")).endswith(".zip")), None)
                if zip_asset is None:
                    raise RuntimeError(f"Release {rel.tag} has no .zip asset.")
                asset_id = int(zip_asset["id"])
                download_url = str(zip_asset.get("browser_download_url") or "")
                fname = safe_path_segment(Path(str(zip_asset["name"])).name)
                dest_zip = safe_join(self.cache_dir, fname)
                if not expected_sha:
                    sha_asset = next(
                        (a for a in assets if str(a.get("name", "")).endswith(".sha256")),
                        None,
                    )
                    if sha_asset:
                        expected_sha = (
                            await self._fetch_text_asset(client, sha_asset, token, first_token=True)
                        ).lower()
                if not rel.signature:
                    sig_asset = next(
                        (a for a in assets if str(a.get("name", "")).endswith(".sig")),
                        None,
                    )
                    if sig_asset:
                        rel.signature = await self._fetch_text_asset(
                            client, sig_asset, token, first_token=True
                        )

            if asset_id is not None and token:
                # Authenticated download (for private forks): get pre-signed redirect without forwarding Authorization
                api_asset_url = (
                    f"https://api.github.com/repos/{self.config.update_repo}/releases/assets/{asset_id}"
                )
                head_resp = await client.get(
                    api_asset_url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/octet-stream",
                        "User-Agent": "Team118-MARS-PitAgent-Updater",
                    },
                    follow_redirects=False,
                )
                if head_resp.status_code in (301, 302, 303, 307, 308) and "location" in head_resp.headers:
                    final_url = head_resp.headers["location"]
                elif head_resp.status_code == 200:
                    with StreamingAtomicWriter(dest_zip) as writer:
                        writer.write(head_resp.content)
                    actual_sha = writer.sha256.lower()
                    if expected_sha and actual_sha != expected_sha.lower():
                        dest_zip.unlink(missing_ok=True)
                        raise ValueError("Downloaded release SHA-256 mismatch!")
                    return dest_zip, actual_sha
                else:
                    raise RuntimeError(f"GitHub asset download failed (HTTP {head_resp.status_code})")
            elif download_url:
                final_url = download_url
            else:
                raise RuntimeError(
                    f"No downloadable release archive found for {self.config.update_repo} {rel.tag}."
                )

            async with client.stream("GET", final_url, follow_redirects=True) as stream:
                stream.raise_for_status()
                total_bytes = int(stream.headers.get("content-length") or 0)
                if not total_bytes and rel.asset_size_mb:
                    total_bytes = int(rel.asset_size_mb * 1024 * 1024)
                bytes_done = 0
                last_notify_t = time.monotonic()
                with StreamingAtomicWriter(dest_zip) as writer:
                    async for chunk in stream.aiter_bytes(chunk_size=256 * 1024):
                        writer.write(chunk)
                        bytes_done += len(chunk)
                        now_t = time.monotonic()
                        if now_t - last_notify_t >= 0.25:
                            last_notify_t = now_t
                            mb_done = bytes_done / (1024 * 1024)
                            if total_bytes > 0:
                                pct = min(45.0, (bytes_done / total_bytes) * 45.0)
                                mb_tot = total_bytes / (1024 * 1024)
                                self.progress_pct = round(pct, 1)
                                self.detail = f"Downloading v{rel.version} ({mb_done:.1f} / {mb_tot:.1f} MB)…"
                            else:
                                self.detail = f"Downloading v{rel.version} ({mb_done:.1f} MB)…"
                            await self._notify()
            actual_sha = writer.sha256.lower()
            if expected_sha and actual_sha != expected_sha.lower():
                dest_zip.unlink(missing_ok=True)
                raise ValueError(
                    f"SHA-256 mismatch for {dest_zip.name} (expected {expected_sha[:12]}, got {actual_sha[:12]})"
                )
            return dest_zip, actual_sha

    async def _send_to_cart(
        self, client: httpx.AsyncClient, base_url: str, method: str, url: str, **kwargs: Any
    ) -> httpx.Response:
        return await send_signed_cart_request(
            client, base_url, self.config.pairing_token, method, url, **kwargs
        )

    async def _verify_cart_trust(self, base_url: str, client: httpx.AsyncClient) -> None:
        base = base_url.rstrip("/")
        allowed = {split_host(h) for h in self.config.allowed_cart_hosts if h.strip()}
        if allowed:
            host = split_host(urlsplit(base).netloc)
            if not host or host not in allowed:
                raise PermissionError(f"Cart Hub URL {base!r} is not in allowed_cart_hosts.")
        await verify_cart_pairing(client, base, self.config.pairing_token)

    async def _run_bg_cart_push(self, base_url: str) -> None:
        try:
            await self.push_update_to_cart(cart_url=base_url)
        except Exception as exc:
            logger.warning("Background Cart push failed (%s): %s", base_url, exc)

    async def sync_with_cart(
        self,
        cart_url: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Query connected Cart Hub version, advertise available updates, and fulfill Cart requests."""
        base = cart_url.rstrip("/")
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.5, read=10.0, write=10.0, pool=2.5)
        )
        try:
            await self._verify_cart_trust(base, client)
            resp = await self._send_to_cart(
                client, base, "GET", f"{base}/api/version", params={"role": "pit"}
            )
            if resp.status_code != 200:
                return
            info = NodeVersionResponse.model_validate(resp.json())
            prev_ver = self.cart_version
            prev_state = self.cart_update_state
            self.cart_version = info.version
            self.cart_install_managed = info.install_managed
            self.cart_update_state = info.update_state
            cart_active = self.cart_update_state in (
                "requested",
                "transferring",
                "installing",
                "restarting",
            )
            if info.update_progress_pct is not None and (
                self.state in ("transferring", "installing", "restarting") or cart_active
            ):
                self.progress_pct = info.update_progress_pct
            if info.update_log_tail:
                self.cart_log_tail = list(info.update_log_tail)

            # Best-effort fetch of Cart's public config so Pit can surface any missing fields
            try:
                cfg_resp = await self._send_to_cart(
                    client, base, "GET", f"{base}/api/config", params={"role": "pit"}
                )
                if cfg_resp.status_code == 200:
                    raw_cfg = cfg_resp.json()
                    if isinstance(raw_cfg, dict):
                        self.cart_config = raw_cfg
            except Exception:
                pass

            # Notify Cart if Pit knows about a newer release
            if self.latest and is_newer_version(self.latest.version, info.version):
                notify_key = (base, self.latest.version)
                if self._last_notified_cart_key != notify_key or info.update_state == "idle":
                    offer = UpdateOfferPayload(
                        latest_version=self.latest.version,
                        release_notes=self.latest.release_notes,
                        asset_name=self.latest.asset_name,
                        asset_size_mb=self.latest.asset_size_mb,
                        pit_version=self.pit_version,
                        config_overrides_ready=bool(self.cart_config_overrides),
                    )
                    nresp = await self._send_to_cart(
                        client,
                        base,
                        "POST",
                        f"{base}/api/update/notify",
                        json=offer.model_dump(mode="json"),
                    )
                    if nresp.status_code == 200:
                        self._last_notified_cart_key = notify_key
                        updated_info = NodeVersionResponse.model_validate(nresp.json())
                        self.cart_update_state = updated_info.update_state
                        info = updated_info

            if prev_ver != self.cart_version or prev_state != self.cart_update_state:
                await self._notify()

            # If someone tapped "Update Cart Now" on the Cart touchscreen, push!
            if info.update_state == "requested" and self.latest is not None:
                logger.info(
                    "Cart Hub at %s requested OTA update to v%s — pushing from Pit PC",
                    base,
                    self.latest.version,
                )
                if not own_client:
                    await self.push_update_to_cart(cart_url=base, http_client=client)
                elif (self._bg_push_task is None or self._bg_push_task.done()) and not self._op_lock.locked():
                    self._bg_push_task = asyncio.create_task(self._run_bg_cart_push(base))
        except Exception as exc:
            logger.debug("Cart update handshake skipped (%s): %s", base, exc)
        finally:
            if own_client:
                await client.aclose()

    async def push_update_to_cart(
        self,
        *,
        cart_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Download (or reuse cached) release zip and stream it to the connected Cart Hub."""
        async with self._op_lock:
            target_url = (cart_url or self.status.cart_url or self.config.cart_hub_url or "").rstrip("/")
            if not target_url:
                raise RuntimeError("Cart Hub is not connected. Plug Cart into Pit Ethernet first.")
            if self.latest is None:
                await self.check_for_updates()
            if self.latest is None:
                raise RuntimeError("No official release metadata available. Check Pit internet access.")

            rel = self.latest
            self._clear_pit_progress_file()
            self.state = "downloading"
            self.progress_pct = 5.0
            self.detail = f"Downloading v{rel.version} for Cart Hub…"
            self.error = None
            await self._notify()

            try:
                downloader = self._package_downloader or self._default_download_package
                zip_path, sha256 = await downloader(rel)
                self.progress_pct = 45.0
                require_valid_release_signature(
                    rel.version,
                    sha256,
                    rel.signature,
                    public_key_b64=self.config.release_signing_public_key,
                )

                self.state = "transferring"
                self.cart_update_state = "transferring"
                self.progress_pct = 55.0
                self.detail = f"Pushing v{rel.version} to Cart Hub over Ethernet…"
                await self._notify()

                own_client = http_client is None
                client = http_client or httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=10.0, read=180.0, write=180.0, pool=10.0)
                )
                try:
                    await self._verify_cart_trust(target_url, client)
                    form_data: dict[str, str] = {
                        "version": rel.version,
                        "sha256": sha256,
                        "signature": rel.signature,
                    }
                    if self.cart_config_overrides:
                        form_data["config_overrides"] = json.dumps(self.cart_config_overrides)
                    resp = await send_signed_multipart_file_upload(
                        client,
                        target_url,
                        self.config.pairing_token,
                        f"{target_url}/api/update/apply",
                        data=form_data,
                        file_field="package",
                        file_path=zip_path,
                        filename=zip_path.name,
                        content_type="application/zip",
                    )
                    if resp.status_code == 409:
                        # Cart only installs updates confirmed on its own touchscreen.
                        # Once someone taps Update there, sync_with_cart pushes automatically.
                        self.cart_update_state = "available"
                        self.state = "available" if self.pit_update_available else "up_to_date"
                        self.detail = f"Tap Update on the Cart touchscreen to install v{rel.version}"
                        await self._notify()
                        return {"status": "awaiting_cart_confirmation", "version": rel.version}
                    if resp.status_code not in (200, 202):
                        detail_msg = resp.text
                        try:
                            detail_msg = resp.json().get("detail", detail_msg)
                        except Exception:
                            pass
                        raise RuntimeError(f"Cart Hub rejected update (HTTP {resp.status_code}): {detail_msg}")
                    result = resp.json()
                    self.clear_cart_config_overrides()
                finally:
                    if own_client:
                        await client.aclose()

                self.cart_update_state = "restarting"
                self.progress_pct = 85.0
                self.state = "available" if self.pit_update_available else "up_to_date"
                self.detail = f"Cart Hub is installing v{rel.version} and restarting…"
                self._last_notified_cart_key = None
                await self._notify()
                return result
            except Exception as exc:
                self._clear_pit_progress_file()
                self.state = "error"
                self.progress_pct = None
                self.error = str(exc)
                self.detail = f"Cart update failed: {exc}"
                await self._notify()
                raise

    async def apply_pit_update(self) -> dict[str, Any]:
        """Download (or reuse cached) release zip and launch atomic Pit Agent update."""
        async with self._op_lock:
            if self.latest is None:
                await self.check_for_updates()
            if self.latest is None:
                raise RuntimeError("No official release metadata available. Check Pit internet access.")
            if self._deploy_executor is None and not self.pit_install_managed:
                raise RuntimeError(
                    "Pit Agent is not running from a managed C:\\Team118 install. Run install.ps1 first."
                )

            rel = self.latest
            self._clear_pit_progress_file()
            deploy_launched = False
            self.state = "downloading"
            self.progress_pct = 5.0
            self.detail = f"Downloading v{rel.version} for Pit Station…"
            self.error = None
            await self._notify()

            try:
                downloader = self._package_downloader or self._default_download_package
                zip_path, sha256 = await downloader(rel)
                self.progress_pct = 48.0
                require_valid_release_signature(
                    rel.version,
                    sha256,
                    rel.signature,
                    public_key_b64=self.config.release_signing_public_key,
                )

                self.state = "installing"
                self.progress_pct = 50.0
                self.detail = f"Installing v{rel.version} & restarting Pit Station…"
                await self._notify()

                executor = self._deploy_executor or launch_detached_deploy
                log_path = executor(
                    role="Pit",
                    package_path=zip_path,
                    expected_sha256=sha256,
                    install_root=Path(self.config.install_root),
                    data_root=self.config.data_root_dir,
                )
                deploy_launched = True

                self.state = "restarting"
                self.progress_pct = 55.0
                self.detail = f"Applying v{rel.version} — Pit Station will restart shortly…"
                await self._notify()
                return {
                    "status": "installing",
                    "version": rel.version,
                    "sha256": sha256,
                    "log_file": str(log_path),
                }
            except Exception as exc:
                if not deploy_launched:
                    self._clear_pit_progress_file()
                self.state = "error"
                self.progress_pct = None
                self.error = str(exc)
                self.detail = f"Pit update failed: {exc}"
                await self._notify()
                raise

    async def apply_both_updates(
        self,
        *,
        cart_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Update connected Cart Hub first while Pit is online, then self-update Pit Station."""
        cart_result: dict[str, Any] | None = None
        if self.cart_update_available or (cart_url and self.latest):
            cart_result = await self.push_update_to_cart(cart_url=cart_url, http_client=http_client)
        pit_result = await self.apply_pit_update()
        return {"cart": cart_result, "pit": pit_result}

    async def run(self) -> None:
        if not self.config.update_check_enabled:
            return
        # Short initial delay so service startup is instant
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
            return
        except asyncio.TimeoutError:
            pass

        while not self._stop_event.is_set():
            try:
                await self.check_for_updates()
            except Exception as exc:
                logger.debug("Periodic update check error: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=max(60.0, self.config.update_check_interval_seconds),
                )
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        for task in (self._bg_push_task, self._bg_op_task):
            if task is not None and not task.done():
                task.cancel()
