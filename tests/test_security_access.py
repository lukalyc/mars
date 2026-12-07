"""Regression tests for Cart Hub / Pit Agent access control (issue #2: C1, H2, H4)."""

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
from frc_match_core import updater as updater_mod
from frc_match_core.http_security import (
    PairingNonceStore,
    compute_pit_request_signature,
    host_header_allowed,
    is_loopback_host,
    origin_allowed,
)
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
    """Background services must not fall back to `gh auth token` unless explicitly opted in (issue #2 Low #6)."""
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
