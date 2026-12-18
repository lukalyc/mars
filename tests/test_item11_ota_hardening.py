"""Regression tests for Item 11 (YAML injection, OTA handoff, streaming upload, and runner scripts)."""

from __future__ import annotations

import asyncio
import base64
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cart_hub.app as cart_app_mod
import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from frc_match_core import (
    compute_file_sha256,
    sign_release_digest,
    validate_cart_config_overrides,
)
from frc_match_core import updater as updater_mod
from frc_match_core.storage import UnsafePathError
from frc_match_core.updater import ota_progress_file_path
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig
from pit_agent.updater import ReleaseMetadata


def _make_keypair() -> tuple[str, str]:
    priv = Ed25519PrivateKey.generate()
    priv_b64 = base64.b64encode(
        priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    ).decode("ascii")
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    return priv_b64, pub_b64


def _make_zip(
    dest: Path,
    version: str,
    *,
    migrations: list[dict[str, Any]] | None = None,
) -> tuple[Path, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("deploy/deploy.ps1", "Write-Host 'deploy'\n")
        zf.writestr("release-manifest.json", json.dumps({"version": version, "git_commit": "abc"}))
        if migrations is not None:
            zf.writestr("deploy/cart-config-migrations.json", json.dumps(migrations))
    return dest, compute_file_sha256(dest).lower()


def _seed_managed_install(install_root: Path, version: str) -> None:
    cur = install_root / "current"
    (cur / "deploy").mkdir(parents=True, exist_ok=True)
    (cur / "deploy" / "deploy.ps1").write_text("# stub\n", encoding="utf-8")
    (cur / "release-manifest.json").write_text(json.dumps({"version": version}), encoding="utf-8")


def test_validate_cart_config_overrides_strict_types_bounds_and_newlines() -> None:
    ok = validate_cart_config_overrides({
        "default_event_code": "txman",
        "roborio_host": "roborio-118-frc.local",
        "ffmpeg_enabled": True,
        "fms_log_max_age_days": 7,
        "media_recency_minutes": 120,
        "auto_pull_media": None,
    })
    assert ok == {
        "default_event_code": "TXMAN",
        "roborio_host": "roborio-118-frc.local",
        "ffmpeg_enabled": True,
        "fms_log_max_age_days": 7,
        "media_recency_minutes": 120,
    }

    for bad in [
        {"pairing_token": "secret"},
        {"default_event_code": "TXMAN\nevil: true"},
        {"default_event_code": "TXMAN\revil: true"},
        {"default_event_code": "TX\x00MAN"},
        {"default_event_code": "../escape"},
        {"roborio_host": "10.1.18.2\nfoo: bar"},
        {"roborio_host": "10.1.18.2; reboot"},
        {"roborio_host": "bad host"},
        {"ffmpeg_enabled": "true"},
        {"ffmpeg_enabled": 1},
        {"fms_log_max_age_days": True},
        {"fms_log_max_age_days": "3"},
        {"fms_log_max_age_days": 0},
        {"fms_log_max_age_days": 999},
        {"media_recency_minutes": 0},
        {"media_recency_minutes": 5000},
    ]:
        with pytest.raises(ValueError):
            validate_cart_config_overrides(bad)


@pytest.mark.asyncio
async def test_cart_apply_update_validates_overrides_first_and_enforces_size_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    priv_b64, pub_b64 = _make_keypair()
    cart_install = tmp_path / "cart_install"
    _seed_managed_install(cart_install, "1.0.0")
    zip_path, zip_sha = _make_zip(tmp_path / "team118-mars-1.1.0.zip", "1.1.0")
    zip_sig = sign_release_digest("1.1.0", zip_sha, priv_b64)

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        install_root=str(cart_install),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        release_signing_public_key=pub_b64,
    )
    deploys: list[dict[str, Any]] = []
    ctrl = CartHubController(cart_cfg, deploy_executor=lambda **kw: deploys.append(kw) or tmp_path / "log")
    await ctrl.initialize()
    app = create_cart_app(cart_cfg, start_workers=False, controller=ctrl)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:8080",
    ) as kiosk, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("10.1.18.240", 50000)),
        base_url="http://10.1.18.250:8080",
    ) as pit:
        assert (await pit.post("/api/update/notify", json={"latest_version": "1.1.0"})).status_code == 200
        assert (await kiosk.post("/api/update/request")).status_code == 200
        assert ctrl.state.update_state == "requested"

        bad = await pit.post(
            "/api/update/apply",
            data={
                "version": "1.1.0",
                "sha256": zip_sha,
                "signature": zip_sig,
                "config_overrides": json.dumps({"roborio_host": "10.1.18.2\nadmin: true"}),
            },
            files={"package": (zip_path.name, zip_path.read_bytes(), "application/zip")},
        )
        assert bad.status_code == 400
        # update_state must NOT get stuck at "transferring" and no zip must be written
        assert ctrl.state.update_state == "requested"
        assert not (ctrl.config.data_root_dir / "updates" / "incoming" / "team118-mars-1.1.0.zip").exists()

        monkeypatch.setattr(cart_app_mod, "MAX_OTA_PACKAGE_BYTES", 32)
        too_big = await pit.post(
            "/api/update/apply",
            data={"version": "1.1.0", "sha256": zip_sha, "signature": zip_sig},
            files={"package": (zip_path.name, zip_path.read_bytes(), "application/zip")},
        )
        assert too_big.status_code == 413
        assert ctrl.state.update_state == "error"
        assert not deploys


@pytest.mark.asyncio
async def test_pit_override_persistence_target_migrations_streaming_push_and_apply_all(
    tmp_path: Path,
) -> None:
    priv_b64, pub_b64 = _make_keypair()
    pit_install = tmp_path / "pit_install"
    cart_install = tmp_path / "cart_install"
    _seed_managed_install(pit_install, "1.0.0")
    _seed_managed_install(cart_install, "1.0.0")

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        install_root=str(pit_install),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        pairing_token="paired-ota-secret",
        release_signing_public_key=pub_b64,
    )
    rel_zip, rel_sha = _make_zip(
        pit_cfg.data_root_dir / "updates" / "cache" / "team118-mars-1.2.0.zip",
        "1.2.0",
        migrations=[
            {
                "key": "audio_chimes",
                "label": "Audio Chimes",
                "type": "boolean",
                "default": True,
                "required_if_missing": True,
            }
        ],
    )
    rel_sig = sign_release_digest("1.2.0", rel_sha, priv_b64)

    async def fake_fetch() -> ReleaseMetadata:
        return ReleaseMetadata(
            version="1.2.0",
            tag="v1.2.0",
            asset_name=rel_zip.name,
            sha256=rel_sha,
            signature=rel_sig,
        )

    async def fake_dl(_rel: ReleaseMetadata) -> tuple[Path, str]:
        return rel_zip, rel_sha

    pit_deploys: list[dict[str, Any]] = []
    pit_ctrl1 = PitAgentController(
        pit_cfg,
        release_fetcher=fake_fetch,
        package_downloader=fake_dl,
        deploy_executor=lambda **kw: pit_deploys.append(kw) or tmp_path / "pit.log",
    )
    await pit_ctrl1.initialize()
    pit_ctrl1.updater.set_cart_config_overrides({"audio_chimes": True})
    assert pit_ctrl1.updater.cart_overrides_path.is_file()

    # Restarted Pit Agent restores persisted overrides and reads migrations from cached target zip
    pit_ctrl2 = PitAgentController(
        pit_cfg,
        release_fetcher=fake_fetch,
        package_downloader=fake_dl,
        deploy_executor=lambda **kw: pit_deploys.append(kw) or tmp_path / "pit.log",
    )
    await pit_ctrl2.initialize()
    assert pit_ctrl2.updater.cart_config_overrides == {"audio_chimes": True}
    await pit_ctrl2.updater.check_for_updates()
    pit_ctrl2.updater.cart_config = {"default_event_code": "TXHOU"}
    pit_ctrl2.status.cart_connected = True
    schema, _missing = pit_ctrl2.updater._compute_cart_schema_and_missing()
    assert any(item.get("key") == "audio_chimes" for item in schema)

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        install_root=str(cart_install),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        pairing_token="paired-ota-secret",
        release_signing_public_key=pub_b64,
    )
    cart_deploys: list[dict[str, Any]] = []
    cart_ctrl = CartHubController(cart_cfg, deploy_executor=lambda **kw: cart_deploys.append(kw) or tmp_path / "cart.log")
    await cart_ctrl.initialize()
    cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl2)

    lock_states_in_callback: list[bool] = []
    orig_cb = pit_ctrl2.sync_engine._on_cart_connected

    async def spy_cb(url: str, client: Any) -> None:
        lock_states_in_callback.append(pit_ctrl2.sync_engine._cart_sync_lock.locked())
        if orig_cb is not None:
            await orig_cb(url, client)

    pit_ctrl2.sync_engine._on_cart_connected = spy_cb

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app, client=("10.1.18.240", 50000)),
            base_url="http://10.1.18.250:8080",
        ) as cart_api,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8080",
        ) as cart_kiosk,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pit_app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8090",
        ) as pit_api,
    ):
        await pit_ctrl2.sync_engine.sync_from_cart_http("http://10.1.18.250:8080", http_client=cart_api)
        assert lock_states_in_callback == [False]

        # /api/updates/apply-all surfaces cart awaiting_cart_confirmation when Cart isn't confirmed
        apply_all_resp = await pit_api.post("/api/updates/apply-all")
        assert apply_all_resp.status_code == 202
        body = apply_all_resp.json()
        assert body["cart"] == {"status": "awaiting_cart_confirmation", "version": "1.2.0"}
        # Second immediate call hits atomic background operation guard
        dup_resp = await pit_api.post("/api/updates/apply-all")
        assert dup_resp.status_code == 202
        assert dup_resp.json()["status"] in ("already_running", "started")
        if pit_ctrl2.updater._bg_op_task is not None:
            await pit_ctrl2.updater._bg_op_task

        # Confirm on Cart kiosk -> Pit streams signed multipart package -> overrides cleared on success
        assert (await cart_kiosk.post("/api/update/request")).status_code == 200
        await pit_ctrl2.sync_engine.sync_from_cart_http("http://10.1.18.250:8080", http_client=cart_api)
        assert len(cart_deploys) == 1
        assert cart_deploys[0]["config_overrides"] == {"audio_chimes": True}
        assert pit_ctrl2.updater.cart_config_overrides == {}
        assert not pit_ctrl2.updater.cart_overrides_path.is_file()

        # Cart progress polling updates Pit progress_pct while cart_update_state == "restarting"
        cart_prog_path = ota_progress_file_path(cart_ctrl.config.data_root_dir, "Cart")
        cart_prog_path.parent.mkdir(parents=True, exist_ok=True)
        cart_prog_path.write_text(
            json.dumps({"stage": "restarting", "progress_pct": 93.0, "detail": "Restarting Cart"}),
            encoding="utf-8",
        )
        await pit_ctrl2.updater.sync_with_cart("http://10.1.18.250:8080", http_client=cart_api)
        assert pit_ctrl2.updater.progress_pct == 93.0


@pytest.mark.asyncio
async def test_pit_updater_clears_stale_progress_on_predeploy_error_and_sanitizes_asset_name(
    tmp_path: Path,
) -> None:
    pit_install = tmp_path / "pit_install"
    _seed_managed_install(pit_install, "1.0.0")
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        install_root=str(pit_install),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    zip_path, zip_sha = _make_zip(tmp_path / "pkg.zip", "1.2.0")

    async def fake_dl(_rel: ReleaseMetadata) -> tuple[Path, str]:
        return zip_path, zip_sha

    ctrl = PitAgentController(
        pit_cfg,
        package_downloader=fake_dl,
        deploy_executor=lambda **_kw: tmp_path / "log",
    )
    await ctrl.initialize()
    ctrl.updater.latest = ReleaseMetadata(
        version="1.2.0",
        tag="v1.2.0",
        asset_name="pkg.zip",
        sha256=zip_sha,
        signature="invalid-sig",
    )

    prog_path = ota_progress_file_path(pit_cfg.data_root_dir, "Pit")
    prog_path.parent.mkdir(parents=True, exist_ok=True)
    prog_path.write_text(
        json.dumps({"stage": "error", "progress_pct": 77.0, "error": "STALE_OLD_ERROR"}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="signature"):
        await ctrl.updater.apply_pit_update()
    snap = ctrl.updater.build_snapshot()
    assert not prog_path.is_file()
    assert snap.state == "error"
    assert snap.error and "signature" in snap.error.lower()

    # Unsafe filename like CON.zip is rejected cleanly before writing outside cache_dir
    with pytest.raises(UnsafePathError):
        await ctrl.updater._default_download_package(
            ReleaseMetadata(version="1.2.0", tag="v1.2.0", asset_name="../../CON.zip")
        )

    # Atomic background operation guard handles parallel requests synchronously
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_op() -> None:
        started.set()
        await release.wait()

    assert ctrl.updater.start_background_operation(slow_op) is True
    assert ctrl.updater.start_background_operation(slow_op) is False
    await started.wait()
    release.set()
    assert ctrl.updater._bg_op_task is not None
    await ctrl.updater._bg_op_task


def test_shared_updater_deploy_cleanup_nobom_runner_restart_dir_and_dpapi_quote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_root = tmp_path / "Team118"
    data_root = tmp_path / "ProgramData"
    staging_deploy = data_root / "updates" / "staging" / "deploy"
    staging_deploy.mkdir(parents=True)
    (staging_deploy / "stale_old.ps1").write_text("# stale", encoding="utf-8")

    zip_path, zip_sha = _make_zip(tmp_path / "team118-mars-1.3.0.zip", "1.3.0")
    spawned: list[Path] = []
    monkeypatch.setattr(updater_mod.platform, "system", lambda: "Windows")
    with monkeypatch.context() as mp:
        mp.setattr(
            updater_mod,
            "_spawn_detached_powershell",
            lambda script_path, _cwd: spawned.append(script_path) or "mock",
        )
        updater_mod.launch_detached_deploy(
            role="Cart",
            package_path=zip_path,
            expected_sha256=zip_sha,
            install_root=install_root,
            data_root=data_root,
        )
    assert not (staging_deploy / "stale_old.ps1").exists()
    runner_body = spawned[-1].read_text(encoding="utf-8")
    assert "Encoding($false)" in runner_body
    assert "Out-File -FilePath $logFile -Encoding utf8" not in runner_body

    # _spawn_detached_powershell schtasks fallback includes self-delete /Delete /TN
    recorded_runs: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: Any) -> Any:
        recorded_runs.append(cmd)
        if cmd[0] == "powershell.exe":
            return SimpleNamespace(returncode=1, stdout="", stderr="wmi disabled")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(updater_mod.subprocess, "run", fake_run)
    method = updater_mod._spawn_detached_powershell(spawned[-1], spawned[-1].parent)
    assert method == "schtasks"
    create_cmd = next(c for c in recorded_runs if c[0] == "schtasks.exe" and "/Create" in c)
    tr_val = create_cmd[create_cmd.index("/TR") + 1]
    assert "schtasks.exe /Delete /TN Team118-OTA-" in tr_val

    # launch_detached_service_restart writes into data_root/updates/staging
    spawned.clear()
    monkeypatch.setattr(
        updater_mod,
        "_spawn_detached_powershell",
        lambda script_path, _cwd: spawned.append(script_path) or "mock",
    )
    monkeypatch.setattr(
        updater_mod.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="service\n"),
    )
    updater_mod.launch_detached_service_restart("Pit", str(install_root), data_root=data_root)
    assert spawned[-1].parent == data_root / "updates" / "staging"

    # read_local_github_token quotes single quotes safely inside LOCALAPPDATA path
    quoted_root = tmp_path / "O'Connor"
    dat_file = quoted_root / "Team118" / "github-token.dat"
    dat_file.parent.mkdir(parents=True)
    dat_file.write_text("encrypted", encoding="utf-8")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(quoted_root))
    captured_cmds: list[list[str]] = []

    def fake_dpapi(cmd: list[str], **_kw: Any) -> Any:
        captured_cmds.append(cmd)
        return SimpleNamespace(returncode=0, stdout="tok_123\n")

    monkeypatch.setattr(updater_mod.subprocess, "run", fake_dpapi)
    assert updater_mod.read_local_github_token(tmp_path / "nonexistent.txt") == "tok_123"
    assert "O''Connor" in captured_cmds[-1][-1]
