"""Tests for One-Brain Pit-to-Cart OTA release checking, notifications, and verified updates."""

from __future__ import annotations

import base64
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from frc_match_core import (
    compute_file_sha256,
    get_installed_version,
    is_newer_version,
    sign_release_digest,
    verify_release_signature,
)
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig
from pit_agent.updater import ReleaseMetadata


def _make_test_keypair() -> tuple[str, str]:
    priv = Ed25519PrivateKey.generate()
    priv_b64 = base64.b64encode(
        priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    ).decode("ascii")
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    return priv_b64, pub_b64


def _make_fake_release_zip(dest: Path, version: str) -> tuple[Path, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("deploy/deploy.ps1", "Write-Host 'stub deploy'\n")
        zf.writestr(
            "release-manifest.json",
            json.dumps({"version": version, "git_commit": "abc1234"}),
        )
    return dest, compute_file_sha256(dest).lower()


def _seed_installed_version(install_root: Path, version: str) -> None:
    cur = install_root / "current"
    (cur / "deploy").mkdir(parents=True, exist_ok=True)
    (cur / "deploy" / "deploy.ps1").write_text("# stub\n", encoding="utf-8")
    (cur / "release-manifest.json").write_text(
        json.dumps({"version": version, "git_commit": "deadbeef"}),
        encoding="utf-8",
    )


def test_semver_comparison_and_manifest_version_reader(tmp_path: Path) -> None:
    assert is_newer_version("1.1.0", "1.0.0") is True
    assert is_newer_version("v1.0.1", "1.0.0") is True
    assert is_newer_version("1.0.0", "1.0.0-rc.1") is True
    assert is_newer_version("1.0.0", "1.0.0") is False
    assert is_newer_version("0.9.9", "1.0.0") is False

    install_root = tmp_path / "Team118"
    _seed_installed_version(install_root, "1.2.3")
    assert get_installed_version(install_root) == "1.2.3"


@pytest.mark.asyncio
async def test_pit_discovers_release_notifies_cart_and_pushes_update(tmp_path: Path) -> None:
    pit_install = tmp_path / "pit_install"
    cart_install = tmp_path / "cart_install"
    _seed_installed_version(pit_install, "1.0.0")
    _seed_installed_version(cart_install, "1.0.0")

    fake_zip, fake_sha = _make_fake_release_zip(
        tmp_path / "downloads" / "team118-mars-1.1.0.zip", "1.1.0"
    )
    priv_b64, pub_b64 = _make_test_keypair()
    fake_sig = sign_release_digest("1.1.0", fake_sha, priv_b64)
    assert verify_release_signature("1.1.0", fake_sha, fake_sig, public_key_b64=pub_b64)

    cart_deploys: list[dict[str, Any]] = []
    pit_deploys: list[dict[str, Any]] = []

    def fake_cart_deploy(**kwargs: Any) -> Path:
        cart_deploys.append(kwargs)
        return tmp_path / "cart-ota.log"

    def fake_pit_deploy(**kwargs: Any) -> Path:
        pit_deploys.append(kwargs)
        return tmp_path / "pit-ota.log"

    async def fake_fetch() -> ReleaseMetadata:
        return ReleaseMetadata(
            version="1.1.0",
            tag="v1.1.0",
            published_at="2026-12-06T00:00:00Z",
            release_notes="Adds OTA updates",
            asset_name=fake_zip.name,
            asset_size_mb=40.5,
            sha256=fake_sha,
            signature=fake_sig,
        )

    async def fake_download(_rel: ReleaseMetadata) -> tuple[Path, str]:
        return fake_zip, fake_sha

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data" / "cart_hub"),
        install_root=str(cart_install),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        release_signing_public_key=pub_b64,
    )
    cart_ctrl = CartHubController(cart_cfg, deploy_executor=fake_cart_deploy)
    await cart_ctrl.initialize()
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data" / "pit_agent"),
        install_root=str(pit_install),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        update_check_enabled=True,
        release_signing_public_key=pub_b64,
    )
    pit_ctrl = PitAgentController(
        pit_cfg,
        release_fetcher=fake_fetch,
        package_downloader=fake_download,
        deploy_executor=fake_pit_deploy,
    )
    await pit_ctrl.initialize()

    # 1. Pit checks GitHub and discovers v1.1.0
    snap = await pit_ctrl.updater.check_for_updates()
    assert snap.pit_version == "1.0.0"
    assert snap.latest_version == "1.1.0"
    assert snap.pit_update_available is True
    assert snap.cart_update_available is False  # Cart not connected yet

    # 2. Pit connects to Cart over Ethernet -> discovers Cart v1.0.0 and notifies Cart
    transport = httpx.ASGITransport(app=cart_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=api)

        snap2 = pit_ctrl.updater.build_snapshot()
        assert snap2.cart_connected is True
        assert snap2.cart_version == "1.0.0"
        assert snap2.cart_update_available is True

        # Cart live status now shows v1.1.0 ready while connected to Pit
        cart_status = (await api.get("/api/status")).json()
        assert cart_status["pit_connected"] is True
        assert cart_status["app_version"] == "1.0.0"
        assert cart_status["update_state"] == "available"
        assert cart_status["update_available_version"] == "1.1.0"

        # 3. "Update Both" from Pit: the Cart refuses unconfirmed installs (issue #2), Pit updates itself
        res = await pit_ctrl.updater.apply_both_updates(cart_url="http://cart-hub", http_client=api)
        assert res["cart"]["status"] == "awaiting_cart_confirmation"
        assert len(cart_deploys) == 0
        assert res["pit"]["status"] == "installing"
        assert len(pit_deploys) == 1
        assert pit_deploys[0]["role"] == "Pit"

        # 4. Someone taps Update on the Cart touchscreen -> the next Pit poll pushes it
        assert (await api.post("/api/update/request")).status_code == 200
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=api)
        assert len(cart_deploys) == 1
        assert cart_deploys[0]["role"] == "Cart"
        assert cart_deploys[0]["expected_sha256"] == fake_sha


@pytest.mark.asyncio
async def test_cart_touchscreen_request_triggers_pit_push_and_rejects_bad_sha(
    tmp_path: Path,
) -> None:
    pit_install = tmp_path / "pit_install"
    cart_install = tmp_path / "cart_install"
    _seed_installed_version(pit_install, "1.1.0")  # Pit already on 1.1.0
    _seed_installed_version(cart_install, "1.0.0")  # Cart still on 1.0.0

    fake_zip, fake_sha = _make_fake_release_zip(
        tmp_path / "downloads" / "team118-mars-1.1.0.zip", "1.1.0"
    )
    priv_b64, pub_b64 = _make_test_keypair()
    fake_sig = sign_release_digest("1.1.0", fake_sha, priv_b64)
    cart_deploys: list[dict[str, Any]] = []

    def fake_cart_deploy(**kwargs: Any) -> Path:
        cart_deploys.append(kwargs)
        return tmp_path / "cart-ota.log"

    async def fake_fetch() -> ReleaseMetadata:
        return ReleaseMetadata(
            version="1.1.0",
            tag="v1.1.0",
            asset_name=fake_zip.name,
            sha256=fake_sha,
            signature=fake_sig,
        )

    async def fake_download(_rel: ReleaseMetadata) -> tuple[Path, str]:
        return fake_zip, fake_sha

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data" / "cart_hub"),
        install_root=str(cart_install),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        release_signing_public_key=pub_b64,
    )
    cart_ctrl = CartHubController(cart_cfg, deploy_executor=fake_cart_deploy)
    await cart_ctrl.initialize()
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data" / "pit_agent"),
        install_root=str(pit_install),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        release_signing_public_key=pub_b64,
    )
    pit_ctrl = PitAgentController(
        pit_cfg,
        release_fetcher=fake_fetch,
        package_downloader=fake_download,
    )
    await pit_ctrl.initialize()
    await pit_ctrl.updater.check_for_updates()

    transport = httpx.ASGITransport(app=cart_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
        package = {"package": (fake_zip.name, fake_zip.read_bytes(), "application/zip")}

        # Unconfirmed install is refused even with valid SHA-256 + Ed25519 signature (issue #2 C1)
        unconfirmed = await api.post(
            "/api/update/apply",
            data={"version": "1.1.0", "sha256": fake_sha, "signature": fake_sig},
            files=package,
        )
        assert unconfirmed.status_code == 409
        # Missing or forged Ed25519 signature is refused with 400
        no_sig = await api.post("/api/update/apply", data={"version": "1.1.0", "sha256": fake_sha}, files=package)
        assert no_sig.status_code == 400
        bad_sig = await api.post(
            "/api/update/apply",
            data={"version": "1.1.0", "sha256": fake_sha, "signature": base64.b64encode(b"\x00" * 64).decode()},
            files=package,
        )
        assert bad_sig.status_code == 400
        # A missing SHA-256 is refused outright
        no_sha = await api.post("/api/update/apply", data={"version": "1.1.0"}, files=package)
        assert no_sha.status_code == 400
        assert len(cart_deploys) == 0

        # Sync Pit -> Cart so Cart sees v1.1.0 is available, then confirm on the touchscreen
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=api)
        assert (await api.post("/api/update/request")).status_code == 200

        # Bad SHA-256 (even if signed for the wrong hash) must be rejected with 400
        bad_sha_sig = sign_release_digest("1.1.0", "0" * 64, priv_b64)
        bad_resp = await api.post(
            "/api/update/apply",
            data={"version": "1.1.0", "sha256": "0" * 64, "signature": bad_sha_sig},
            files=package,
        )
        assert bad_resp.status_code == 400
        assert len(cart_deploys) == 0

        # User taps "Update Cart Now" on the Cart touchscreen
        req_resp = await api.post("/api/update/request")
        assert req_resp.status_code == 200
        assert cart_ctrl.state.update_state == "requested"

        # On the next regular Pit poll, Pit sees Cart's request and pushes automatically!
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=api)
        assert len(cart_deploys) == 1
        assert cart_deploys[0]["expected_sha256"] == fake_sha
        assert cart_ctrl.state.update_state == "restarting"

        # Verify connected-only behavior: when Pit is disconnected, available offers hide
        cart_ctrl.state.update_state = "available"
        cart_ctrl.state.update_available_version = "1.2.0"
        cart_ctrl.state.pit_last_seen_mono = 0.0
        disconnected_status = (await api.get("/api/status")).json()
        assert disconnected_status["pit_connected"] is False
        assert disconnected_status["update_state"] == "idle"
        assert disconnected_status["update_available_version"] is None


@pytest.mark.asyncio
async def test_public_github_release_fetch_and_download_without_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Public repo OTA fetches release metadata, .sha256, .sig, and .zip with zero GitHub token."""
    import pit_agent.updater as pit_updater_mod

    pit_install = tmp_path / "pit_install"
    _seed_installed_version(pit_install, "1.0.0")
    src_zip, zip_sha = _make_fake_release_zip(tmp_path / "src" / "team118-mars-1.2.0.zip", "1.2.0")
    zip_bytes = src_zip.read_bytes()
    priv_b64, pub_b64 = _make_test_keypair()
    sig_b64 = sign_release_digest("1.2.0", zip_sha, priv_b64)

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    seen_auth_headers: list[str | None] = []
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("authorization"))
        url = str(request.url)
        seen_urls.append(url)
        if url == "https://api.github.com/repos/lukalyc/mars/releases/latest":
            return httpx.Response(
                200,
                json={
                    "tag_name": "v1.2.0",
                    "published_at": "2026-12-06T00:00:00Z",
                    "body": "Public MARS release",
                    "assets": [
                        {
                            "id": 101,
                            "name": "team118-mars-1.2.0.zip",
                            "size": len(zip_bytes),
                            "browser_download_url": "https://github.com/lukalyc/mars/releases/download/v1.2.0/team118-mars-1.2.0.zip",
                        },
                        {
                            "id": 102,
                            "name": "team118-mars-1.2.0.zip.sha256",
                            "browser_download_url": "https://github.com/lukalyc/mars/releases/download/v1.2.0/team118-mars-1.2.0.zip.sha256",
                        },
                        {
                            "id": 103,
                            "name": "team118-mars-1.2.0.zip.sig",
                            "browser_download_url": "https://github.com/lukalyc/mars/releases/download/v1.2.0/team118-mars-1.2.0.zip.sig",
                        },
                    ],
                },
            )
        if url.endswith(".sha256"):
            return httpx.Response(200, text=f"{zip_sha}  team118-mars-1.2.0.zip\n")
        if url.endswith(".sig"):
            return httpx.Response(200, text=f"{sig_b64}\n")
        if url.endswith(".zip"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    mock_transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def _patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = mock_transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(pit_updater_mod.httpx, "AsyncClient", _patched_client)

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data" / "pit_agent"),
        install_root=str(pit_install),
        github_token_file=str(tmp_path / "nonexistent-token"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        release_signing_public_key=pub_b64,
    )
    assert pit_cfg.update_repo == "lukalyc/mars"

    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    snap = await pit_ctrl.updater.check_for_updates()
    assert snap.latest_version == "1.2.0"
    assert snap.pit_update_available is True
    assert snap.has_github_token is False
    assert pit_ctrl.updater.latest is not None
    assert pit_ctrl.updater.latest.sha256 == zip_sha
    assert pit_ctrl.updater.latest.signature == sig_b64

    downloaded_path, downloaded_sha = await pit_ctrl.updater._default_download_package(pit_ctrl.updater.latest)
    assert downloaded_path.is_file()
    assert downloaded_sha == zip_sha
    assert verify_release_signature("1.2.0", downloaded_sha, pit_ctrl.updater.latest.signature, public_key_b64=pub_b64)
    assert all(h is None for h in seen_auth_headers)
    assert any("repos/lukalyc/mars/releases/latest" in u for u in seen_urls)
