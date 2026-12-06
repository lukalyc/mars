"""Regression tests for Cart Hub / Pit Agent access control (issue #2: C1, H2, H4)."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import updater as updater_mod
from frc_match_core.http_security import host_header_allowed, origin_allowed
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig


def _cart_app(tmp_path: Path):
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
    )
    return create_cart_app(cfg, start_workers=False)


def _client(app, peer: str = "127.0.0.1", base_url: str = "http://10.1.18.250:8080") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(peer, 50000)), base_url=base_url)


@pytest.mark.asyncio
async def test_cart_control_actions_are_touchscreen_only(tmp_path: Path) -> None:
    app = _cart_app(tmp_path)
    await app.state.controller.initialize()
    async with _client(app, peer="10.1.18.50") as remote:
        for method, path, body in [
            ("POST", "/api/session/new", None),
            ("POST", "/api/session/match", {"match_label": "Q1"}),
            ("PUT", "/api/config", {"roborio_host": "10.1.18.66"}),
            ("POST", "/api/shuttle/eject", None),
            ("POST", "/api/update/request", None),
            ("GET", "/api/diagnostics/bundle", None),
        ]:
            resp = await remote.request(method, path, json=body)
            assert resp.status_code == 403, (path, resp.status_code)
        # Driver Station page and Pit sync stay available over the network
        assert (await remote.get("/api/bundles", params={"role": "ds"})).status_code == 200
        assert (await remote.get("/api/version", params={"role": "pit"})).status_code == 200
        upload = await remote.post("/api/ds/upload", files={"file": ("x.dslog", b"ds", "application/octet-stream")})
        assert upload.status_code == 200
    assert app.state.controller.config.roborio_host == "10.1.18.2"

    async with _client(app, peer="127.0.0.1") as kiosk:
        assert (await kiosk.post("/api/session/match", json={"match_label": "Q1"})).status_code == 200


@pytest.mark.asyncio
async def test_cart_blocks_cross_site_requests_and_dns_rebinding(tmp_path: Path) -> None:
    app = _cart_app(tmp_path)
    await app.state.controller.initialize()
    async with _client(app, peer="127.0.0.1") as kiosk:
        # A web page on another origin (form post or fetch) can't act on the Cart
        evil = await kiosk.post("/api/session/new", headers={"Origin": "http://evil.example"})
        assert evil.status_code == 403
        upload = await kiosk.post(
            "/api/update/apply",
            headers={"Origin": "http://evil.example"},
            data={"version": "9.9.9", "sha256": "a" * 64},
            files={"package": ("x.zip", b"PK", "application/zip")},
        )
        assert upload.status_code == 403
        # Same-origin touchscreen requests are fine
        ok = await kiosk.post("/api/session/new", headers={"Origin": "http://10.1.18.250:8080"})
        assert ok.status_code == 200
    # DNS rebinding: attacker domain resolving to the Cart
    async with _client(app, base_url="http://rebind.attacker.example:8080") as rebind:
        assert (await rebind.get("/api/config")).status_code == 403


@pytest.mark.asyncio
async def test_cart_never_installs_unconfirmed_or_unhashed_packages(tmp_path: Path) -> None:
    app = _cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    pkg = {"package": ("../../evil'; calc;'.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")}
    async with _client(app, peer="10.1.18.66") as attacker:
        resp = await attacker.post("/api/update/apply", data={"version": "9.9.9", "sha256": "a" * 64}, files=pkg)
        assert resp.status_code == 409
        resp = await attacker.post("/api/update/apply", data={"version": "../../x", "sha256": "a" * 64}, files=pkg)
        assert resp.status_code == 400
    assert not (ctrl.config.data_root_dir / "updates").exists()


@pytest.mark.asyncio
async def test_pit_agent_blocks_cross_site_and_rebinding(tmp_path: Path) -> None:
    cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    app = create_pit_app(cfg, start_workers=False)
    await app.state.controller.initialize()
    async with _client(app, base_url="http://127.0.0.1:8090") as local:
        for path, body in [
            ("/api/updates/apply-all", None),
            ("/api/sync/cart", {"cart_url": "http://10.9.9.9:8080"}),
            ("/api/upload/retry", None),
        ]:
            resp = await local.post(path, json=body, headers={"Origin": "https://evil.example"})
            assert resp.status_code == 403, path
        # The dashboard itself (same origin, or the Vite dev server on localhost) still works
        ok = await local.post("/api/upload/retry", headers={"Origin": "http://127.0.0.1:8090"})
        assert ok.status_code == 200
        dev = await local.post("/api/upload/retry", headers={"Origin": "http://localhost:5174"})
        assert dev.status_code == 200
        assert "access-control-allow-origin" not in ok.headers
    async with _client(app, base_url="http://rebind.attacker.example:8090") as rebind:
        assert (await rebind.get("/api/status")).status_code == 403


def test_host_and_origin_rules() -> None:
    assert host_header_allowed("10.1.18.250")
    assert host_header_allowed("localhost")
    assert host_header_allowed("team118-cart.local")
    assert host_header_allowed("cart-hub")
    assert not host_header_allowed("evil.example.com")
    assert host_header_allowed("logs.robonauts.example", ["logs.robonauts.example"])
    assert origin_allowed("http://10.1.18.250:8080", "10.1.18.250:8080")
    assert not origin_allowed("null", "10.1.18.250:8080")
    assert not origin_allowed("http://10.1.18.250:8081", "10.1.18.250:8080")


def test_ota_runner_escapes_quotes_in_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ' in any path must not break out of the generated PowerShell string literals."""
    evil_dir = tmp_path / "x'; Start-Process calc; '"
    evil_dir.mkdir()
    pkg = evil_dir / "team118-pit-advantagescope-1.2.0.zip"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("deploy/deploy.ps1", "Write-Host deploy\n")

    launched: list[Any] = []
    monkeypatch.setattr(updater_mod.platform, "system", lambda: "Windows")
    monkeypatch.setattr(updater_mod.subprocess, "Popen", lambda *a, **k: launched.append(a))
    updater_mod.launch_detached_deploy(
        role="Cart", package_path=pkg, expected_sha256=None, install_root=tmp_path / "inst", data_root=tmp_path
    )
    runner = (tmp_path / "updates" / "staging" / "run-ota-cart.ps1").read_text(encoding="utf-8")
    assert "x''; Start-Process calc; ''" in runner
    assert "x'; Start-Process calc; '" not in runner.replace("''", "")
    assert len(launched) == 1


@pytest.mark.asyncio
async def test_cart_update_only_accepted_from_the_confirmed_pit(tmp_path: Path) -> None:
    """Another LAN host can't deliver the package after the operator confirms the Pit's offer."""
    app = _cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    offer = {"latest_version": "9.9.9"}
    async with _client(app, peer="10.1.18.20") as pit, _client(app, peer="127.0.0.1") as kiosk:
        assert (await pit.post("/api/update/notify", json=offer)).status_code == 200
        assert (await kiosk.post("/api/update/request")).status_code == 200
    assert ctrl.state.update_confirmed_ip == "10.1.18.20"
    pkg = {"package": ("x.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")}
    async with _client(app, peer="10.1.18.66") as attacker:
        resp = await attacker.post("/api/update/apply", data={"version": "9.9.9", "sha256": "a" * 64}, files=pkg)
        assert resp.status_code == 409
    assert ctrl.state.update_state == "requested"
