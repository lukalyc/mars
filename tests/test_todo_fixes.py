"""Regression tests for todo.md fixes: Active Event inheritance, AdvantageScope, Pit config, and OTA."""

from __future__ import annotations

import json
import platform
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import (
    ActiveEventState,
    launch_detached_deploy,
    read_ota_log_tail,
    read_ota_progress,
    sign_release_digest,
)
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig
from pit_agent.launcher import find_advantagescope_executable
from pit_agent.updater import ReleaseMetadata


@pytest.mark.asyncio
async def test_cart_always_inherits_active_event_from_pit(tmp_path: Path) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data" / "cart_hub"),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    # Simulate an operator previously picking an event on Cart with a newer timestamp
    await ctrl.state.set_active_event("OLD_CART", source="cart")
    assert ctrl.state.active_event.event_code == "OLD_CART"
    assert ctrl.state.active_event.source == "cart"

    # Even with an older timestamp, Pit's Active Event MUST override Cart unconditionally
    from datetime import datetime, timedelta, timezone

    older_ts = datetime.now(timezone.utc) - timedelta(hours=2)
    changed = await ctrl.state.apply_pit_active_event(
        ActiveEventState(event_code="Manor", season_year=2026, updated_at=older_ts, source="pit")
    )
    assert changed is True
    assert ctrl.state.active_event.event_code == "Manor"
    assert ctrl.state.active_event.source == "pit"
    assert ctrl.state.session.event_code == "Manor"


@pytest.mark.asyncio
async def test_pit_open_advantagescope_picks_largest_hoot_or_explicit_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Create a fake AdvantageScope.exe inside a custom directory
    ascope_dir = tmp_path / "AdvantageScopeDir"
    ascope_dir.mkdir()
    ascope_exe = ascope_dir / "AdvantageScope.exe"
    ascope_exe.write_bytes(b"MZ")

    resolved = find_advantagescope_executable(str(ascope_dir))
    assert resolved == ascope_exe

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data" / "pit_agent"),
        advantagescope_exe=str(ascope_dir),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    bdir, _ = pit_ctrl.store.ensure_bundle(
        event_code="Manor",
        season_year=2026,
        match_type="Q",
        match_number=42,
        display_name="Q42",
    )
    # Seed 6 .hoot files of varying sizes (reproduces 6-hoot bundle bug)
    for idx in range(6):
        hoot_path = bdir / "robot" / f"ctre_{idx}.hoot"
        hoot_path.parent.mkdir(parents=True, exist_ok=True)
        size = 50_000 if idx == 3 else 5_000 + idx * 100
        hoot_path.write_bytes(b"HOOT" + b"\x00" * (size - 4))
        from frc_match_core import BundleFileEntry, compute_file_sha256

        pit_ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=f"robot/ctre_{idx}.hoot",
                category="hoot_log",
                original_filename=f"ctre_{idx}.hoot",
                size_bytes=size,
                source_device="roborio",
                sha256=compute_file_sha256(hoot_path),
            ),
        )

    launched_args: list[tuple[Path, str | None]] = []

    def fake_launch(wpilog_path: Path, configured_exe: str | None = None) -> bool:
        launched_args.append((wpilog_path, configured_exe))
        return True

    monkeypatch.setattr("pit_agent.app.open_wpilog_in_advantagescope", fake_launch)

    app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        res = await api.post("/api/matches/2026_Manor_Q42/open-advantagescope")
        assert res.status_code == 200
        assert res.json()["filename"] == "ctre_3.hoot"
        assert launched_args[-1][0].name == "ctre_3.hoot"

        # Explicit file selection also works
        res2 = await api.post(
            "/api/matches/2026_Manor_Q42/open-advantagescope",
            json={"relative_path": "robot/ctre_1.hoot"},
        )
        assert res2.status_code == 200
        assert res2.json()["filename"] == "ctre_1.hoot"

        # PUT /api/config persists and clears advantagescope_exe
        put_res = await api.put(
            "/api/config",
            json={
                "advantagescope_exe": str(ascope_dir),
                "cart_hub_url": "http://10.1.18.250:8080/",
                "rclone_remote": "team118-gdrive:",
            },
        )
        assert put_res.status_code == 200
        assert put_res.json()["advantagescope_exe"] == str(ascope_exe)
        assert put_res.json()["cart_hub_url"] == "http://10.1.18.250:8080"

        # Status reflects advantagescope_available=False when missing, True when present
        monkeypatch.setattr(
            "pit_agent.app.find_advantagescope_executable",
            lambda cfg=None: ascope_exe if cfg else None,
        )
        pit_ctrl.config.advantagescope_exe = None
        st_missing = await api.get("/api/status")
        assert st_missing.status_code == 200
        assert st_missing.json()["advantagescope_available"] is False

        await api.put("/api/config", json={"advantagescope_exe": str(ascope_dir)})
        st_ready = await api.get("/api/status")
        assert st_ready.status_code == 200
        assert st_ready.json()["advantagescope_available"] is True


@pytest.mark.asyncio
async def test_ota_cart_config_overrides_and_progress_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv = Ed25519PrivateKey.generate()
    import base64

    priv_b64 = base64.b64encode(
        priv.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    ).decode("ascii")
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")

    pit_install = tmp_path / "pit_install"
    cart_install = tmp_path / "cart_install"
    for root, ver in ((pit_install, "1.2.0"), (cart_install, "1.1.8")):
        cur = root / "current"
        (cur / "deploy").mkdir(parents=True, exist_ok=True)
        (cur / "deploy" / "deploy.ps1").write_text("# stub\n", encoding="utf-8")
        (cur / "release-manifest.json").write_text(
            json.dumps({"version": ver, "git_commit": "abc1234"}), encoding="utf-8"
        )

    zip_path = tmp_path / "team118-mars-1.3.0.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("deploy/deploy.ps1", "# stub deploy\n")
        zf.writestr("deploy/install.ps1", "# stub install\n")
        zf.writestr("release-manifest.json", json.dumps({"version": "1.3.0"}))
    from frc_match_core import compute_file_sha256

    zip_sha = compute_file_sha256(zip_path).lower()
    zip_sig = sign_release_digest("1.3.0", zip_sha, priv_b64)

    # Test launch_detached_deploy writes config-overrides-cart.json and prefers install.ps1
    spawned_scripts: list[Path] = []
    monkeypatch.setattr(
        "frc_match_core.updater._spawn_detached_powershell",
        lambda script_path, cwd: spawned_scripts.append(script_path) or "mock",
    )
    if platform.system() == "Windows":
        launch_detached_deploy(
            role="Cart",
            package_path=zip_path,
            expected_sha256=zip_sha,
            install_root=cart_install,
            data_root=tmp_path / "cart_data_root",
            config_overrides={"auto_pull_non_fms_logs": True},
        )
        runner_text = spawned_scripts[-1].read_text(encoding="utf-8")
        assert "install.ps1" in runner_text
        assert "-UpdateOnly -NonInteractive" in runner_text
        assert "-ConfigOverridesJson" in runner_text
        prog = read_ota_progress(tmp_path / "cart_data_root", "Cart")
        assert prog is not None and prog.progress_pct == 50.0
        assert read_ota_log_tail(tmp_path / "cart_data_root", "Cart") == []

    # Test Pit -> Cart config override handoff + security allowlist enforcement
    cart_deploys: list[dict[str, Any]] = []

    def fake_cart_deploy(**kwargs: Any) -> Path:
        cart_deploys.append(kwargs)
        return tmp_path / "cart-ota.log"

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

    async def fake_fetch() -> ReleaseMetadata:
        return ReleaseMetadata(
            version="1.3.0",
            tag="v1.3.0",
            asset_name=zip_path.name,
            sha256=zip_sha,
            signature=zip_sig,
        )

    async def fake_download(_rel: ReleaseMetadata) -> tuple[Path, str]:
        return zip_path, zip_sha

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
    pit_app = create_pit_app(pit_cfg, start_workers=False, controller=pit_ctrl)

    pit_transport = httpx.ASGITransport(app=pit_app)
    cart_transport = httpx.ASGITransport(app=cart_app)
    async with (
        httpx.AsyncClient(transport=pit_transport, base_url="http://pit") as pit_api,
        httpx.AsyncClient(transport=cart_transport, base_url="http://cart") as cart_api,
    ):
        # Disallowed security key must be rejected with 400
        bad_ovr = await pit_api.post(
            "/api/updates/cart-config-overrides",
            json={"overrides": {"pairing_token": "evil"}},
        )
        assert bad_ovr.status_code == 400

        # Valid Cart override saved on Pit
        good_ovr = await pit_api.post(
            "/api/updates/cart-config-overrides",
            json={"overrides": {"auto_pull_non_fms_logs": False}},
        )
        assert good_ovr.status_code == 200
        assert good_ovr.json()["cart_config_overrides"] == {"auto_pull_non_fms_logs": False}

        # Sync Pit -> Cart, confirm on Cart touchscreen, and push update with overrides
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart", http_client=cart_api)
        assert (await cart_api.post("/api/update/request")).status_code == 200
        await pit_ctrl.sync_engine.sync_from_cart_http("http://cart", http_client=cart_api)
        assert len(cart_deploys) == 1
        assert cart_deploys[0]["config_overrides"] == {"auto_pull_non_fms_logs": False}
