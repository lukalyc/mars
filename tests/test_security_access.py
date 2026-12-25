"""Regression tests for Cart Hub / Pit Agent access control."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import (
    ActiveEventState,
    BundleEditOp,
    BundleFileEntry,
    EventScheduleSnapshot,
    compute_file_sha256,
)
from frc_match_core import updater as updater_mod
from frc_match_core.http_security import (
    PairingNonceStore,
    compute_pit_request_signature,
    host_header_allowed,
    is_loopback_host,
    origin_allowed,
)
from frc_match_core.models import utc_now
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig
from pit_agent.sync_engine import send_signed_cart_request

PAIR_TOKEN = "team118-super-secret-pair"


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
            ("GET", "/api/config", None),
            ("GET", "/api/diagnostics", None),
            ("GET", "/api/diagnostics/bundle", None),
            ("GET", "/api/robot/logs", None),
            ("GET", "/api/media/clips", None),
        ]:
            resp = await remote.request(method, path, json=body)
            assert resp.status_code == 403, (path, resp.status_code)
        media_up = await remote.post(
            "/api/media/upload",
            files={"file": ("clip.mp4", b"fake", "video/mp4")},
        )
        assert media_up.status_code == 403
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
        assert resp.status_code == 400  # rejected for missing Ed25519 signature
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
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("::1")
    assert is_loopback_host("::ffff:127.0.0.1")
    assert not is_loopback_host("::ffff:10.1.18.50")


def test_ota_runner_escapes_quotes_in_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ' in any path must not break out of the generated PowerShell string literals."""
    evil_dir = tmp_path / "x'; Start-Process calc; '"
    evil_dir.mkdir()
    pkg = evil_dir / "team118-mars-1.2.0.zip"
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
    """Another LAN host can't cancel confirmation or deliver the package after the operator confirms."""
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv = Ed25519PrivateKey.generate()
    priv_b64 = base64.b64encode(
        priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    ).decode("ascii")
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")

    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        release_signing_public_key=pub_b64,
    )
    app = create_cart_app(cfg, start_workers=False)
    ctrl = app.state.controller
    await ctrl.initialize()
    offer = {"latest_version": "9.9.9"}
    async with _client(app, peer="10.1.18.20") as pit, _client(app, peer="127.0.0.1") as kiosk:
        assert (await pit.post("/api/update/notify", json=offer)).status_code == 200
        assert (await kiosk.post("/api/update/request")).status_code == 200
    assert ctrl.state.update_confirmed_ip == "10.1.18.20"
    pkg_bytes = b"PK\x05\x06" + b"\x00" * 18
    pkg = {"package": ("x.zip", pkg_bytes, "application/zip")}
    sig = updater_mod.sign_release_digest("9.9.9", "a" * 64, priv_b64)
    async with _client(app, peer="10.1.18.66") as attacker:
        # Attacker cannot cancel the confirmed request via /api/update/notify with an old version
        cancel = await attacker.post("/api/update/notify", json={"latest_version": "0.0.1"})
        assert cancel.status_code == 409
        # Even with a valid signature, a non-confirmed IP is rejected with 409
        resp = await attacker.post(
            "/api/update/apply",
            data={"version": "9.9.9", "sha256": "a" * 64, "signature": sig},
            files=pkg,
        )
        assert resp.status_code == 409
    assert ctrl.state.update_state == "requested"


@pytest.mark.asyncio
async def test_pit_cart_pairing_token_and_allowed_hosts(tmp_path: Path) -> None:
    """When pairing_token and allowed_cart_hosts are configured, Pit rejects rogue Carts and Cart rejects unpaired Pits."""
    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        pairing_token=PAIR_TOKEN,
    )
    cart_app = create_cart_app(cart_cfg, start_workers=False)
    await cart_app.state.controller.initialize()

    # Unpaired Pit cannot access pit-role endpoints on Cart
    async with _client(cart_app, peer="10.1.18.240") as unpaired:
        assert (await unpaired.get("/api/bundles", params={"role": "pit"})).status_code == 403
        assert (await unpaired.post("/api/update/notify", json={"latest_version": "9.9.9"})).status_code == 403
        # The raw token is no longer a credential (the old X-Team118-Pair-Token header)
        raw = await unpaired.get("/api/bundles", params={"role": "pit"}, headers={"X-Team118-Pair-Token": PAIR_TOKEN})
        assert raw.status_code == 403
    # Paired Pit signs each request over a fresh Cart nonce
    async with _client(cart_app, peer="10.1.18.240") as paired:
        base = "http://10.1.18.250:8080"
        ok = await send_signed_cart_request(
            paired, base, PAIR_TOKEN, "GET", f"{base}/api/bundles", params={"role": "pit"}, verify_response=True
        )
        assert ok.status_code == 200

    # Pit with allowed_cart_hosts refuses rogue hosts and Pit with wrong pairing_token refuses mismatched Cart
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        allowed_cart_hosts=["10.1.18.250"],
        pairing_token="wrong-secret",
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    assert not pit_ctrl.sync_engine.is_cart_url_allowed("http://10.1.18.66:8080")
    assert pit_ctrl.sync_engine.is_cart_url_allowed("http://10.1.18.250:8080")

    async with _client(cart_app, peer="10.1.18.240", base_url="http://10.1.18.250:8080") as api:
        with pytest.raises(PermissionError, match="pairing verification"):
            await pit_ctrl.sync_engine.sync_from_cart_http("http://10.1.18.250:8080", http_client=api)

    # Matching pairing token succeeds cleanly
    pit_ctrl.config.pairing_token = PAIR_TOKEN
    async with _client(cart_app, peer="10.1.18.240", base_url="http://10.1.18.250:8080") as api:
        pulled = await pit_ctrl.sync_engine.sync_from_cart_http("http://10.1.18.250:8080", http_client=api)
        assert pulled == 0


def _paired_cart_app(tmp_path: Path):
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        pairing_token=PAIR_TOKEN,
    )
    return create_cart_app(cfg, start_workers=False)


@pytest.mark.asyncio
async def test_pit_never_sends_the_pairing_token_to_a_rogue_cart(tmp_path: Path) -> None:
    """A device announcing itself as a Cart must not learn the token, and can't pass the challenge."""
    seen: list[str] = []

    def rogue(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url) + repr(dict(request.headers)) + request.content.decode("latin-1"))
        if request.url.path == "/api/health":
            # Replays a proof it captured earlier: useless against a fresh challenge
            return httpx.Response(200, json={"status": "ok", "pairing_proof": "ab" * 32})
        if request.url.path == "/api/pairing/nonce":
            return httpx.Response(200, json={"nonce": "cd" * 16})
        return httpx.Response(200, json=[])

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        pairing_token=PAIR_TOKEN,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()
    async with httpx.AsyncClient(transport=httpx.MockTransport(rogue)) as client:
        with pytest.raises(PermissionError, match="pairing verification"):
            await pit_ctrl.sync_engine.sync_from_cart_http("http://10.1.18.66:8080", http_client=client)
        assert seen, "Pit should have probed the rogue Cart"
        before = len(seen)
        # The updater logs and stops after the failed challenge: no version query, no offer
        await pit_ctrl.updater.sync_with_cart("http://10.1.18.66:8080", http_client=client)
        assert len(seen) == before + 1 and "/api/health" in seen[-1]
    assert all(PAIR_TOKEN not in s for s in seen)


@pytest.mark.asyncio
async def test_cart_pairing_proof_is_challenge_bound(tmp_path: Path) -> None:
    app = _paired_cart_app(tmp_path)
    await app.state.controller.initialize()
    async with _client(app, peer="10.1.18.240") as api:
        bare = (await api.get("/api/health")).json()
        assert bare["pairing_required"] is True and "pairing_proof" not in bare
        p1 = (await api.get("/api/health", params={"challenge": "11" * 16})).json()["pairing_proof"]
        p2 = (await api.get("/api/health", params={"challenge": "22" * 16})).json()["pairing_proof"]
        assert p1 and p2 and p1 != p2
        assert "pairing_proof" not in (await api.get("/api/health", params={"challenge": "not-hex"})).json()


async def _sign(
    api: httpx.AsyncClient, method: str, path: str, query: str = "", body: bytes = b"", token: str = PAIR_TOKEN
) -> dict[str, str]:
    nonce = (await api.get("/api/pairing/nonce")).json()["nonce"]
    sig = compute_pit_request_signature(token, nonce, method, path, query, hashlib.sha256(body).hexdigest())
    return {"X-Team118-Pair-Nonce": nonce, "X-Team118-Pair-Signature": sig}


@pytest.mark.asyncio
async def test_cart_rejects_replayed_or_redirected_pit_signatures(tmp_path: Path) -> None:
    app = _paired_cart_app(tmp_path)
    await app.state.controller.initialize()
    offer = json.dumps({"latest_version": "9.9.9"}).encode()
    jtype = {"Content-Type": "application/json"}
    async with _client(app, peer="10.1.18.240") as api:
        headers = await _sign(api, "GET", "/api/bundles", "role=pit")
        assert (await api.get("/api/bundles?role=pit", headers=headers)).status_code == 200
        # Same nonce + signature again: spent
        assert (await api.get("/api/bundles?role=pit", headers=headers)).status_code == 403
        # A signature for one endpoint can't be used on another
        headers = await _sign(api, "GET", "/api/bundles", "role=pit")
        resp = await api.post("/api/update/notify", content=offer, headers={**headers, **jtype})
        assert resp.status_code == 403
        # The body is signed: a swapped body is refused
        headers = await _sign(api, "POST", "/api/update/notify", body=offer)
        swapped = json.dumps({"latest_version": "6.6.6"}).encode()
        assert (await api.post("/api/update/notify", content=swapped, headers={**headers, **jtype})).status_code == 403
        # The query is signed too
        headers = await _sign(api, "GET", "/api/bundles", "role=pit")
        assert (await api.get("/api/bundles?role=pit&x=1", headers=headers)).status_code == 403
        # Wrong token
        headers = await _sign(api, "POST", "/api/update/notify", body=offer, token="wrong-secret")
        assert (await api.post("/api/update/notify", content=offer, headers={**headers, **jtype})).status_code == 403
        # A nonce the Cart never issued (right shape, wrong MAC)
        forged_nonce = "ef" * 40
        forged = {
            "X-Team118-Pair-Nonce": forged_nonce,
            "X-Team118-Pair-Signature": compute_pit_request_signature(
                PAIR_TOKEN, forged_nonce, "POST", "/api/update/notify", "", hashlib.sha256(offer).hexdigest()
            ),
        }
        assert (await api.post("/api/update/notify", content=offer, headers={**forged, **jtype})).status_code == 403
        # Percent-encoded paths sign the same way on both ends (passes auth, then 404 for the unknown bundle)
        headers = await _sign(api, "POST", "/api/bundles/Q 1/ack-pit-sync")
        assert (await api.post("/api/bundles/Q%201/ack-pit-sync", headers=headers)).status_code == 404
        headers = await _sign(api, "POST", "/api/update/notify", body=offer)
        assert (await api.post("/api/update/notify", content=offer, headers={**headers, **jtype})).status_code == 200
        # A signed multipart upload passes pairing and reaches the endpoint (then fails the release signature)
        base = "http://10.1.18.250:8080"
        resp = await send_signed_cart_request(
            api,
            base,
            PAIR_TOKEN,
            "POST",
            f"{base}/api/update/apply",
            data={"version": "9.9.9", "sha256": "a" * 64, "signature": "x"},
            files={"package": ("x.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")},
        )
        assert resp.status_code == 400 and "signature verification" in resp.text, resp.text


@pytest.mark.asyncio
async def test_pit_rejects_a_tampered_bundle_list(tmp_path: Path) -> None:
    """A device relaying Pit<->Cart traffic can't rewrite the manifests the Pit syncs from."""
    app = _paired_cart_app(tmp_path)
    await app.state.controller.initialize()
    inner = httpx.ASGITransport(app=app, client=("10.1.18.240", 50000))

    class Relay(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            resp = await inner.handle_async_request(request)
            if request.url.path == "/api/bundles":
                await resp.aread()
                return httpx.Response(resp.status_code, headers=resp.headers, content=b'[{"evil": true}]')
            return resp

    base = "http://10.1.18.250:8080"
    async with httpx.AsyncClient(transport=Relay(), base_url=base) as relayed:
        with pytest.raises(PermissionError, match="failed pairing verification"):
            await send_signed_cart_request(
                relayed, base, PAIR_TOKEN, "GET", f"{base}/api/bundles", params={"role": "pit"}, verify_response=True
            )


@pytest.mark.asyncio
async def test_pit_rejects_a_replayed_bundle_list(tmp_path: Path) -> None:
    """A relay that recorded a genuine signed bundle list (and its nonce) can't serve it again later."""
    app = _paired_cart_app(tmp_path)
    await app.state.controller.initialize()
    inner = httpx.ASGITransport(app=app, client=("10.1.18.240", 50000))
    recorded: dict[str, tuple[int, httpx.Headers, bytes]] = {}

    class ReplayingRelay(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path in recorded:
                status, headers, body = recorded[path]
                return httpx.Response(status, headers=headers, content=body)
            resp = await inner.handle_async_request(request)
            body = await resp.aread()
            if path in ("/api/pairing/nonce", "/api/bundles"):
                recorded[path] = (resp.status_code, resp.headers, body)
            return httpx.Response(resp.status_code, headers=resp.headers, content=body)

    base = "http://10.1.18.250:8080"
    async with httpx.AsyncClient(transport=ReplayingRelay(), base_url=base) as relayed:
        first = await send_signed_cart_request(
            relayed, base, PAIR_TOKEN, "GET", f"{base}/api/bundles", params={"role": "pit"}, verify_response=True
        )
        assert first.status_code == 200
        # Second sync: the relay hands back the old nonce and the old signed list
        with pytest.raises(PermissionError, match="failed pairing verification"):
            await send_signed_cart_request(
                relayed, base, PAIR_TOKEN, "GET", f"{base}/api/bundles", params={"role": "pit"}, verify_response=True
            )


def test_pairing_nonces_are_stateless_single_use_and_expire() -> None:
    now = [1000.0]
    store = PairingNonceStore(ttl_seconds=60, clock=lambda: now[0])
    sign = lambda n: compute_pit_request_signature(PAIR_TOKEN, n, "POST", "/x")  # noqa: E731
    old = store.issue()
    now[0] += 61
    assert not store.verify_request(PAIR_TOKEN, old, sign(old), "POST", "/x")  # expired
    # Issuing thousands of nonces can't push out a live one
    live = store.issue()
    for _ in range(5000):
        store.issue()
    assert store.verify_request(PAIR_TOKEN, live, sign(live), "POST", "/x")
    assert not store.verify_request(PAIR_TOKEN, live, sign(live), "POST", "/x")  # spent
    other = store.issue()
    assert not store.verify_request(PAIR_TOKEN, other, "zz" * 32, "POST", "/x")
    assert not store.verify_request(PAIR_TOKEN, other, "\u00e9" * 64, "POST", "/x")
    # Another Cart process (different secret) didn't issue it
    assert not PairingNonceStore(clock=lambda: now[0]).verify_request(PAIR_TOKEN, other, sign(other), "POST", "/x")
    assert store.verify_request("", None, None, "POST", "/x")  # pairing off


def test_read_local_github_token_does_not_call_gh_cli_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Background services must not fall back to `gh auth token` unless explicitly opted in."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(updater_mod.platform, "system", lambda: "Linux")

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> Any:
        calls.append(cmd)

        class _R:
            returncode = 0
            stdout = "gho_should_not_be_used\n"

        return _R()

    monkeypatch.setattr(updater_mod.subprocess, "run", fake_run)
    assert updater_mod.read_local_github_token(tmp_path / "missing.txt") == ""
    assert calls == []
    assert updater_mod.read_local_github_token(tmp_path / "missing.txt", allow_gh_cli=True) == "gho_should_not_be_used"
    assert calls == [["gh", "auth", "token"]]


@pytest.mark.asyncio
async def test_cart_requires_signed_requests_on_all_post_pr5_pit_routes(tmp_path: Path) -> None:
    """Every Pit->Cart endpoint (including post-PR #5 routes) must accept signed Pit requests and block unsigned ones."""
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()

    bdir, _ = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
    )
    udir, _ = ctrl.store.ensure_bundle(
        event_code="_UNSORTED",
        season_year=2026,
        match_type=None,
        match_number=None,
        display_name="Unsorted",
        event_dir="_UNSORTED",
        match_dir="UNSORTED_1",
        bundle_kind="unsorted",
    )
    (udir / "robot").mkdir(parents=True, exist_ok=True)
    unsorted_bytes = b"unsorted-log"
    (udir / "robot" / "u.wpilog").write_bytes(unsorted_bytes)
    ctrl.store.record_file(
        udir,
        BundleFileEntry(
            relative_path="robot/u.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename="u.wpilog",
            size_bytes=len(unsorted_bytes),
            sha256=compute_file_sha256(udir / "robot" / "u.wpilog"),
            ingested_at=utc_now(),
        ),
    )

    q1_id = next(b.bundle_id for b in ctrl.store.list_bundles() if b.match_dir == "Q1")
    u_id = next(b.bundle_id for b in ctrl.store.list_bundles() if b.bundle_kind == "unsorted")
    base = "http://10.1.18.250:8080"
    ev_payload = ActiveEventState(event_code="TXHOU", season_year=2026, source="pit").model_dump(mode="json")
    sched_payload = EventScheduleSnapshot(team_number=118, active_event_code="TXHOU").model_dump(mode="json")
    edit_payload = [
        BundleEditOp(
            op_id="op-sec-1",
            origin="pit",
            op_type="set_drive_approval",
            src_bundle_id=q1_id,
            drive_approval="approved",
        ).model_dump(mode="json")
    ]

    async with _client(app, peer="10.1.18.240", base_url=base) as api:
        # Unsigned Pit requests must all be rejected with 403
        assert (await api.post("/api/event", json=ev_payload)).status_code == 403
        assert (await api.post("/api/schedule", json=sched_payload)).status_code == 403
        assert (await api.get("/api/edits", params={"role": "pit"})).status_code == 403
        assert (await api.post("/api/edits", json=edit_payload)).status_code == 403
        assert (await api.get("/api/config", params={"role": "pit"})).status_code == 403
        assert (await api.get("/api/version", params={"role": "pit"})).status_code == 403
        assert (await api.get(f"/api/bundles/{u_id}/files/robot/u.wpilog", params={"role": "pit"})).status_code == 403
        assert (await api.post(f"/api/bundles/{q1_id}/ack-pit-sync")).status_code == 403
        assert (await api.post("/api/update/notify", json={"latest_version": "9.9.9"})).status_code == 403
        assert (
            await api.post(
                "/api/update/apply",
                data={"version": "9.9.9", "sha256": "a" * 64, "signature": "x"},
                files={"package": ("x.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")},
            )
        ).status_code == 403

        # Properly signed requests succeed (and /api/update/apply reaches signature validation -> 400)
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "POST", f"{base}/api/event", json=ev_payload)).status_code == 200
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "POST", f"{base}/api/schedule", json=sched_payload)).status_code == 200
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "GET", f"{base}/api/edits", params={"role": "pit"})).status_code == 200
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "POST", f"{base}/api/edits", json=edit_payload)).status_code == 200
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "GET", f"{base}/api/config", params={"role": "pit"})).status_code == 200
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "GET", f"{base}/api/version", params={"role": "pit"})).status_code == 200
        u_dl = await send_signed_cart_request(
            api, base, PAIR_TOKEN, "GET", f"{base}/api/bundles/{u_id}/files/robot/u.wpilog", params={"role": "pit"}
        )
        assert u_dl.status_code == 200 and u_dl.content == unsorted_bytes
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "POST", f"{base}/api/bundles/{q1_id}/ack-pit-sync")).status_code == 200
        assert (await send_signed_cart_request(api, base, PAIR_TOKEN, "POST", f"{base}/api/update/notify", json={"latest_version": "9.9.9"})).status_code == 200
        apply_res = await send_signed_cart_request(
            api,
            base,
            PAIR_TOKEN,
            "POST",
            f"{base}/api/update/apply",
            data={"version": "9.9.9", "sha256": "a" * 64, "signature": "x"},
            files={"package": ("x.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")},
        )
        assert apply_res.status_code == 400


@pytest.mark.asyncio
async def test_cart_closes_unpaired_role_pit_vault_and_log_bypasses(tmp_path: Path) -> None:
    """When pairing_token is empty, ?role=pit must not bypass kiosk auth, leak vaults, or expose OTA logs."""
    app = _cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()

    # Seed normal, unsorted, and staged bundles + an active OTA log
    for kind, ev_dir, m_dir in [
        ("match", "2026_TXHOU", "Q1"),
        ("unsorted", "_UNSORTED", "UNSORTED_1"),
        ("staged", "_STAGING", "INBOX"),
    ]:
        bdir, _ = ctrl.store.ensure_bundle(
            event_code="TXHOU" if kind == "match" else ev_dir,
            season_year=2026,
            match_type="Q" if kind == "match" else None,
            match_number=1 if kind == "match" else None,
            display_name=m_dir,
            event_dir=ev_dir,
            match_dir=m_dir,
            bundle_kind=kind,  # type: ignore[arg-type]
        )
        (bdir / "robot").mkdir(parents=True, exist_ok=True)
        payload = f"{kind}-payload".encode()
        (bdir / "robot" / "a.wpilog").write_bytes(payload)
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path="robot/a.wpilog",
                category="robot_log",
                source_device="roborio",
                original_filename="a.wpilog",
                size_bytes=len(payload),
                sha256=compute_file_sha256(bdir / "robot" / "a.wpilog"),
                ingested_at=utc_now(),
            ),
        )

    ctrl.state.update_state = "installing"
    log_dir = ctrl.config.data_root_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "ota-update-cart.log").write_text("SECRET_OTA_STEP\n", encoding="utf-8")

    match_id = next(b.bundle_id for b in ctrl.store.list_bundles() if b.bundle_kind == "match")
    unsorted_id = next(b.bundle_id for b in ctrl.store.list_bundles() if b.bundle_kind == "unsorted")
    staged_id = next(b.bundle_id for b in ctrl.store.list_bundles() if b.bundle_kind == "staged")

    async with _client(app, peer="10.1.18.66") as remote, _client(app, peer="127.0.0.1") as kiosk:
        assert (await remote.get("/api/config", params={"role": "pit"})).status_code == 403
        assert (await remote.get("/api/edits", params={"role": "pit"})).status_code == 403
        assert (await remote.get("/api/bundles", params={"include_unsorted": "true"})).status_code == 403

        for vid in (unsorted_id, staged_id):
            assert (await remote.get(f"/api/bundles/{vid}")).status_code == 403
            assert (await remote.get(f"/api/bundles/{vid}", params={"role": "pit"})).status_code == 403
            assert (await remote.get(f"/api/bundles/{vid}/files/robot/a.wpilog")).status_code == 403
            assert (await remote.get(f"/api/bundles/{vid}/files/robot/a.wpilog", params={"role": "pit"})).status_code == 403

        listed = await remote.get("/api/bundles", params={"role": "pit"})
        assert listed.status_code == 200
        assert [b["bundle_id"] for b in listed.json()] == [match_id]

        ver_remote = await remote.get("/api/version", params={"role": "pit"})
        assert ver_remote.status_code == 200 and ver_remote.json()["update_log_tail"] == []

        ver_kiosk = await kiosk.get("/api/version")
        assert ver_kiosk.status_code == 200 and ver_kiosk.json()["update_log_tail"] == ["SECRET_OTA_STEP"]

    # When pairing IS enabled, only a cryptographically signed Pit request receives update_log_tail remotely
    paired_app = _paired_cart_app(tmp_path / "paired")
    paired_ctrl = paired_app.state.controller
    await paired_ctrl.initialize()
    paired_ctrl.state.update_state = "installing"
    plog = paired_ctrl.config.data_root_dir / "logs"
    plog.mkdir(parents=True, exist_ok=True)
    (plog / "ota-update-cart.log").write_text("PAIRED_LOG_LINE\n", encoding="utf-8")
    base = "http://10.1.18.250:8080"
    async with _client(paired_app, peer="10.1.18.240", base_url=base) as api:
        assert (await api.get("/api/version", params={"role": "pit"})).status_code == 403
        assert (await api.get("/api/version")).json()["update_log_tail"] == []
        signed_ver = await send_signed_cart_request(
            api, base, PAIR_TOKEN, "GET", f"{base}/api/version", params={"role": "pit"}
        )
        assert signed_ver.status_code == 200
        assert signed_ver.json()["update_log_tail"] == ["PAIRED_LOG_LINE"]


@pytest.mark.asyncio
async def test_pit_require_local_pit_blocks_remote_mutating_and_privileged_routes(tmp_path: Path) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    app = create_pit_app(pit_cfg, start_workers=False)
    await app.state.controller.initialize()

    async with _client(app, peer="10.1.18.66", base_url="http://127.0.0.1:8081") as remote:
        assert (await remote.get("/api/health")).status_code == 200
        for method, path, body in [
            ("GET", "/api/config", None),
            ("PUT", "/api/config", {"tba_enabled": False}),
            ("POST", "/api/event", {"event_code": "TXHOU", "season_year": 2026}),
            ("POST", "/api/system/restart", None),
            ("GET", "/api/diagnostics", None),
            ("GET", "/api/diagnostics/bundle", None),
            ("POST", "/api/diagnostics/recheck", None),
            ("GET", "/api/updates/log", None),
            ("POST", "/api/updates/check", None),
            ("POST", "/api/sync/cart", None),
            ("POST", "/api/sync/shuttle", None),
            ("POST", "/api/upload/retry", None),
            ("DELETE", "/api/matches/nonexistent", None),
        ]:
            resp = await remote.request(method, path, json=body)
            assert resp.status_code == 403, f"Expected 403 on {method} {path}, got {resp.status_code}"

    async with _client(app, peer="127.0.0.1", base_url="http://127.0.0.1:8081") as local:
        assert (await local.get("/api/config")).status_code == 200
        assert (await local.get("/api/diagnostics")).status_code == 200
        assert (await local.get("/api/diagnostics/bundle")).status_code == 200
        assert (await local.get("/api/updates/log")).status_code == 200


@pytest.mark.asyncio
async def test_pit_config_validation_and_allowed_cart_hosts_non_bypass(tmp_path: Path) -> None:
    # PitConfig constructor still allows local: for tests; only HTTP PUT /api/config rejects it
    assert PitConfig(rclone_remote="local:/tmp/drive").rclone_remote == "local:/tmp/drive"

    real_dir = tmp_path / "ascope"
    real_dir.mkdir()
    real_exe = real_dir / "AdvantageScope.exe"
    real_exe.write_text("exe", encoding="utf-8")
    other_exe = tmp_path / "powershell.exe"
    other_exe.write_text("ps", encoding="utf-8")
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    sym_exe = tmp_path / "symlink_dir" / "AdvantageScope.exe"
    sym_exe.parent.mkdir()
    sym_exe.symlink_to(other_exe)

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
        allowed_cart_hosts=["10.1.18.250"],
        cart_hub_url="http://10.1.18.66:8080",
        rclone_remote="team118init:",
    )
    app = create_pit_app(pit_cfg, start_workers=False)
    ctrl = app.state.controller
    await ctrl.initialize()

    # allowed_cart_hosts must NOT be bypassed by cart_hub_url
    assert ctrl.sync_engine.is_cart_url_allowed("http://10.1.18.66:8080") is False
    async with httpx.AsyncClient() as dummy_client:
        with pytest.raises(PermissionError, match="allowed_cart_hosts"):
            await ctrl.updater._verify_cart_trust("http://10.1.18.66:8080", dummy_client)

    async with _client(app, peer="127.0.0.1", base_url="http://127.0.0.1:8081") as local:
        for bad_payload in [
            {"advantagescope_exe": str(other_exe)},
            {"advantagescope_exe": str(tmp_path / "missing" / "AdvantageScope.exe")},
            {"advantagescope_exe": str(sym_exe)},
            {"advantagescope_exe": str(empty_dir)},
            {"advantagescope_exe": r"\\server\share\AdvantageScope.exe"},
            {"advantagescope_exe": "//server/share/AdvantageScope.exe"},
            {"advantagescope_exe": f"{real_exe}\x00"},
            {"cart_hub_url": "ftp://10.1.18.250:8080"},
            {"cart_hub_url": "http://10.1.18.250:8080/sub"},
            {"cart_hub_url": "http://10.1.18.250:8080?x=1"},
            {"cart_hub_url": "http://10.1.18.250:8080#frag"},
            {"cart_hub_url": "http://user:pass@10.1.18.250:8080"},
            {"cart_hub_url": "http://10.1.18.66:8080"},
            {"rclone_remote": "team118"},
            {"rclone_remote": "-flag:"},
            {"rclone_remote": "local:"},
            {"rclone_remote": "LOCAL:"},
            {"rclone_remote": "team118:sub"},
            {"rclone_root_folder": "../evil"},
            {"rclone_root_folder": "a/../b"},
            {"rclone_root_folder": "a\\b"},
            {"rclone_root_folder": "-dash"},
            {"rclone_root_folder": "   "},
            {"rclone_root_folder": "/"},
            {"rclone_root_folder": "CON"},
            {"rclone_remote": "validremote:", "rclone_root_folder": "../evil"},
        ]:
            res = await local.put("/api/config", json=bad_payload)
            assert res.status_code == 400, f"Expected 400 for {bad_payload}, got {res.status_code}: {res.text}"
        # Partial multi-field failure must NOT mutate earlier keys
        assert ctrl.config.rclone_remote == "team118init:"

        ok_res = await local.put(
            "/api/config",
            json={
                "advantagescope_exe": str(real_dir),
                "cart_hub_url": "http://10.1.18.250:8080/",
                "rclone_remote": "team118drive:",
                "rclone_root_folder": "FRC_MatchData/2026",
            },
        )
        assert ok_res.status_code == 200
        data = ok_res.json()
        assert data["advantagescope_exe"] == str(real_exe)
        assert data["cart_hub_url"] == "http://10.1.18.250:8080"
        assert data["rclone_remote"] == "team118drive:"
        assert data["rclone_root_folder"] == "FRC_MatchData/2026"
        assert (await local.put("/api/config", json={"advantagescope_exe": "", "cart_hub_url": ""})).status_code == 200


@pytest.mark.asyncio
async def test_cloud_uploader_passes_end_of_options_marker_to_rclone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=True,
        rclone_remote="team118drive:",
        scan_system_drives=False,
    )
    ctrl = PitAgentController(pit_cfg)
    recorded_cmds: list[tuple[Any, ...]] = []

    class _EmptyStream:
        async def readline(self) -> bytes:
            return b""

    class _FakeProc:
        returncode = 0
        stderr = _EmptyStream()

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

        async def wait(self) -> int:
            return 0

    async def fake_exec(*args: Any, **_kwargs: Any) -> _FakeProc:
        recorded_cmds.append(args)
        return _FakeProc()

    monkeypatch.setattr("pit_agent.cloud_uploader.shutil.which", lambda _exe: "/usr/bin/rclone")
    monkeypatch.setattr("pit_agent.cloud_uploader.asyncio.create_subprocess_exec", fake_exec)

    local_file = tmp_path / "sample.wpilog"
    local_file.write_bytes(b"data")
    remote_file = "team118drive:FRC_MatchData/2026_TXHOU/Q1/robot/-weird.wpilog"
    await ctrl.cloud_uploader._run_rclone_copyto(local_file, remote_file)
    await ctrl.cloud_uploader._run_rclone_delete(remote_file, is_dir=False)

    assert len(recorded_cmds) == 2
    copy_cmd = list(recorded_cmds[0])
    del_cmd = list(recorded_cmds[1])
    assert "--" in copy_cmd
    copy_sep = copy_cmd.index("--")
    assert copy_cmd[copy_sep + 1 :] == [str(local_file), remote_file]
    assert "--" in del_cmd
    del_sep = del_cmd.index("--")
    assert del_cmd[del_sep + 1 :] == [remote_file]


@pytest.mark.asyncio
async def test_pit_unsorted_event_staging_and_open_advantagescope_security(tmp_path: Path) -> None:
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    app = create_pit_app(pit_cfg, start_workers=False)
    ctrl = app.state.controller
    await ctrl.initialize()

    bdir, _ = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
        bundle_kind="match",
    )
    vid_dir = bdir / "video"
    vid_dir.mkdir(parents=True, exist_ok=True)
    vid_bytes = b"not-a-log"
    (vid_dir / "clip.mp4").write_bytes(vid_bytes)
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="video/clip.mp4",
            category="field_video",
            source_device="cam",
            original_filename="clip.mp4",
            size_bytes=len(vid_bytes),
            sha256=hashlib.sha256(vid_bytes).hexdigest(),
            ingested_at=utc_now(),
        ),
    )
    bid = "2026_TXHOU_Q1"

    async with _client(app, peer="10.1.18.66", base_url="http://127.0.0.1:8090") as remote:
        for method, path, body in [
            ("GET", "/api/unsorted", None),
            ("GET", "/api/matches?include_unsorted=true", None),
            ("POST", "/api/event", {"event_code": "TXHOU", "season_year": 2026}),
            ("POST", "/api/updates/cart-config-overrides", {"overrides": {"ffmpeg_enabled": True}}),
            ("POST", f"/api/matches/{bid}/open-advantagescope", {"relative_path": "video/clip.mp4"}),
            ("POST", f"/api/matches/{bid}/reassign", {"match_label": "Q2"}),
            ("POST", f"/api/matches/{bid}/move-file", {"relative_path": "video/clip.mp4", "match_label": "Q2"}),
            ("POST", f"/api/matches/{bid}/move-files", {"relative_paths": ["video/clip.mp4"], "match_label": "Q2"}),
        ]:
            resp = await remote.request(method, path, json=body)
            assert resp.status_code == 403, (method, path, resp.status_code)

    async with _client(app, peer="127.0.0.1", base_url="http://127.0.0.1:8090") as local:
        assert (await local.get("/api/unsorted")).status_code == 200
        assert (await local.get("/api/matches?include_unsorted=true")).status_code == 200
        # Non-log file in bundle cannot be passed to AdvantageScope launcher
        bad_open = await local.post(
            f"/api/matches/{bid}/open-advantagescope", json={"relative_path": "video/clip.mp4"}
        )
        assert bad_open.status_code == 400
        # Traversal path cannot be opened
        trav_open = await local.post(
            f"/api/matches/{bid}/open-advantagescope", json={"relative_path": "../../evil.wpilog"}
        )
        assert trav_open.status_code == 404


@pytest.mark.asyncio
async def test_cart_staging_unsorted_event_and_media_push_security(tmp_path: Path) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        pairing_token=PAIR_TOKEN,
    )
    app = create_cart_app(cfg, start_workers=False)
    await app.state.controller.initialize()

    async with _client(app, peer="10.1.18.66") as attacker:
        for method, path, body in [
            ("GET", "/api/staging", None),
            ("POST", "/api/staging/assign", {"relative_paths": ["x.mp4"], "target_mode": "match", "match_label": "Q1"}),
            ("POST", "/api/staging/park-remaining", None),
            ("GET", "/api/unsorted", None),
            ("POST", "/api/event", {"event_code": "EVIL", "season_year": 2026}),
        ]:
            resp = await attacker.request(method, path, json=body)
            assert resp.status_code == 403, (method, path, resp.status_code)

        # Unsigned media/push is rejected by pairing preflight before body validation
        unsigned_cases = [
            {"files": {"file": ("payload.ps1", b"Write-Host x", "application/octet-stream")}},
            {
                "data": {"metadata": "{not-json"},
                "files": {"file": ("clip.mp4", b"fake-mp4", "video/mp4")},
            },
            {
                "data": {"expected_sha256": "xyz"},
                "files": {"file": ("clip.mp4", b"fake-mp4", "video/mp4")},
            },
            {
                "data": {"expected_sha256": "0" * 64},
                "files": {"file": ("clip.mp4", b"fake-mp4", "video/mp4")},
            },
        ]
        for case in unsigned_cases:
            resp = await attacker.post("/api/media/push", **case)
            assert resp.status_code == 403, (case, resp.status_code)

        # Properly signed media/push reaches validation and rejects bad extension, metadata, and sha256
        base = "http://10.1.18.250:8080"
        bad_ext = await send_signed_cart_request(
            attacker,
            base,
            PAIR_TOKEN,
            "POST",
            f"{base}/api/media/push",
            files={"file": ("payload.ps1", b"Write-Host x", "application/octet-stream")},
        )
        assert bad_ext.status_code == 400
        bad_meta = await send_signed_cart_request(
            attacker,
            base,
            PAIR_TOKEN,
            "POST",
            f"{base}/api/media/push",
            data={"metadata": "{not-json"},
            files={"file": ("clip.mp4", b"fake-mp4", "video/mp4")},
        )
        assert bad_meta.status_code == 400
        bad_sha_fmt = await send_signed_cart_request(
            attacker,
            base,
            PAIR_TOKEN,
            "POST",
            f"{base}/api/media/push",
            data={"expected_sha256": "xyz"},
            files={"file": ("clip.mp4", b"fake-mp4", "video/mp4")},
        )
        assert bad_sha_fmt.status_code == 400
        bad_sha_val = await send_signed_cart_request(
            attacker,
            base,
            PAIR_TOKEN,
            "POST",
            f"{base}/api/media/push",
            data={"expected_sha256": "0" * 64},
            files={"file": ("clip.mp4", b"fake-mp4", "video/mp4")},
        )
        assert bad_sha_val.status_code == 400


@pytest.mark.asyncio
async def test_debrief_agent_blocks_remote_cross_site_and_rebinding(tmp_path: Path) -> None:
    from debrief_agent.app import create_app as create_debrief_app
    from debrief_agent.config import DebriefConfig

    app = create_debrief_app(
        DebriefConfig(
            archive_root=str(tmp_path / "debrief_archive"),
            data_dir=str(tmp_path / "debrief_data"),
            auto_open_on_disconnect=False,
            auto_configure_usb_nic=False,
        ),
        start_workers=False,
    )
    async with _client(app, peer="10.1.18.66", base_url="http://127.0.0.1:8095") as remote:
        assert (await remote.get("/api/health")).status_code == 403
        assert (await remote.get("/api/events")).status_code == 403
        assert (await remote.post("/api/sync")).status_code == 403
    async with _client(app, peer="127.0.0.1", base_url="http://127.0.0.1:8095") as local:
        assert (
            await local.post("/api/sync", headers={"Origin": "https://evil.example"})
        ).status_code == 403
    async with _client(app, peer="127.0.0.1", base_url="http://rebind.attacker.example:8095") as rebind:
        assert (await rebind.get("/api/health")).status_code == 403


