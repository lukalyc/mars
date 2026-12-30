"""Wave 2 tests for PR 3 pairing auth parity across Cart Hub, Debrief, DS pusher, browser crypto, and PS1 scripts."""

from __future__ import annotations

import base64
import builtins
import errno
import hashlib
import hmac
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import cart_hub.app as cart_hub_app
import debrief_agent.sync as debrief_sync_mod
import httpx
import pytest
from cart_hub.app import MAX_DS_LOG_BYTES, MAX_OTA_PACKAGE_BYTES
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from debrief_agent.config import DebriefConfig
from debrief_agent.sync import DebriefSyncEngine
from frc_match_core import BundleEditOp, BundleFileEntry, BundleStore, TransferLedger
from frc_match_core.http_security import (
    PAIRING_BODY_SHA256_HEADER,
    PAIRING_CHALLENGE_HEADER,
    PAIRING_NONCE_HEADER,
    PAIRING_RESPONSE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    compute_cart_challenge_proof,
    compute_pit_request_signature,
    new_pairing_challenge,
    send_signed_cart_request,
    signed_cart_headers,
)
from frc_match_core.models import utc_now
from pit_agent.config import PitConfig
from pit_agent.sync_engine import PitLiveStatus, PitSyncEngine
from starlette.requests import Request

import tools.ds_log_pusher as ds_pusher_mod
from tools.debrief_sync_client import DebriefSyncClient
from tools.ds_log_pusher import DsLogPusher

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "http://10.1.18.250:8080"
PAIR_TOKEN = "team118-pr3-pairing-secret"


def _paired_cart_app(tmp_path: Path, *, token: str = PAIR_TOKEN):
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        enable_mdns=False,
        scan_system_drives=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
        ffmpeg_enabled=False,
        pairing_token=token,
    )
    return create_cart_app(cfg, start_workers=False)


def _client(
    app: Any,
    peer: str = "10.1.18.245",
    base_url: str = BASE_URL,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(peer, 50000)),
        base_url=base_url,
    )


def _seed_match_bundle(ctrl: Any, *, include_pending_field: bool = False) -> tuple[str, str]:
    bdir, manifest = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
        bundle_kind="match",
    )
    vid_rel = "video/ready.mp4"
    vid_bytes = b"fake-sdr-mp4-content-118"
    vid_path = bdir / vid_rel
    vid_path.parent.mkdir(parents=True, exist_ok=True)
    vid_path.write_bytes(vid_bytes)
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path=vid_rel,
            category="field_video",
            source_device="cam-1",
            original_filename="ready.mp4",
            size_bytes=len(vid_bytes),
            sha256=hashlib.sha256(vid_bytes).hexdigest(),
            ingested_at=utc_now(),
        ),
    )
    if include_pending_field:
        pending_rel = "video/pending_hdr.mp4"
        pending_bytes = b"fake-hdr-pending-content"
        pending_path = bdir / pending_rel
        pending_path.write_bytes(pending_bytes)
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=pending_rel,
                category="field_video",
                source_device="cam-2",
                original_filename="pending_hdr.mp4",
                size_bytes=len(pending_bytes),
                sha256=hashlib.sha256(pending_bytes).hexdigest(),
                ingested_at=utc_now(),
            ),
        )
        ctrl.transcode_worker._queued_categories[(manifest.bundle_id, pending_rel)] = "field_video"
    return manifest.bundle_id, vid_rel


async def _fetch_nonce(api: httpx.AsyncClient) -> str:
    resp = await api.get("/api/pairing/nonce")
    resp.raise_for_status()
    return str(resp.json()["nonce"])


async def _build_signed_multipart_headers(
    api: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    nonce: str | None = None,
    token: str = PAIR_TOKEN,
    body_override_for_sig: bytes | None = None,
    **kwargs: Any,
) -> tuple[httpx.Request, dict[str, str]]:
    req = api.build_request(method, url, **kwargs)
    actual_body = req.read()
    use_nonce = nonce if nonce is not None else await _fetch_nonce(api)
    challenge = new_pairing_challenge()
    hashed = hashlib.sha256(
        actual_body if body_override_for_sig is None else body_override_for_sig
    ).hexdigest()
    sig = compute_pit_request_signature(
        token,
        use_nonce,
        method,
        req.url.path,
        req.url.query.decode("latin-1"),
        hashed,
        challenge,
    )
    req.headers[PAIRING_NONCE_HEADER] = use_nonce
    req.headers[PAIRING_SIGNATURE_HEADER] = sig
    req.headers[PAIRING_CHALLENGE_HEADER] = challenge
    req.headers[PAIRING_BODY_SHA256_HEADER] = hashed
    return req, {
        PAIRING_NONCE_HEADER: use_nonce,
        PAIRING_SIGNATURE_HEADER: sig,
        PAIRING_CHALLENGE_HEADER: challenge,
        PAIRING_BODY_SHA256_HEADER: hashed,
    }


def _snapshot_store(ctrl: Any) -> dict[str, list[str]]:
    return {
        b.bundle_id: sorted(f.relative_path for f in b.files)
        for b in ctrl.store.list_bundles()
    }


@pytest.mark.asyncio
async def test_streaming_hmac_preflight_tamper_replay_and_no_request_body_buffering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()

    orig_body = Request.body

    async def _forbid_request_body(self: Request) -> bytes:
        if self.url.path in ("/api/media/push", "/api/ds/upload", "/api/update/apply"):
            raise AssertionError(f"Request.body() must not be called on {self.url.path}")
        return await orig_body(self)

    monkeypatch.setattr(Request, "body", _forbid_request_body)

    media_bytes = b"fake-field-clip-118"
    media_sha = hashlib.sha256(media_bytes).hexdigest()
    ds_bytes = b"fake-dslog-payload-118"
    ota_bytes = b"PK\x05\x06" + b"\x00" * 18

    async with _client(app, peer="10.1.18.66") as api:
        # 1. Unsigned requests fail at preflight (403) without modifying bundle store.
        assert (
            await api.post(
                "/api/media/push",
                files={"file": ("clip.mp4", media_bytes, "video/mp4")},
            )
        ).status_code == 403
        assert (
            await api.post(
                "/api/ds/upload",
                files={"file": ("match.dslog", ds_bytes, "application/octet-stream")},
            )
        ).status_code == 403
        assert (
            await api.post(
                "/api/update/apply",
                data={"version": "9.9.9", "sha256": "a" * 64, "signature": "bad"},
                files={"package": ("rel.zip", ota_bytes, "application/zip")},
            )
        ).status_code == 403
        assert _snapshot_store(ctrl) == {}

        # 2. Replayed (already spent) nonce fails at preflight (403) even with a valid signature.
        spent_nonce = await _fetch_nonce(api)
        spend_sig = compute_pit_request_signature(
            PAIR_TOKEN,
            spent_nonce,
            "GET",
            "/api/bundles",
            "role=pit",
        )
        spent_resp = await api.get(
            "/api/bundles?role=pit",
            headers={
                PAIRING_NONCE_HEADER: spent_nonce,
                PAIRING_SIGNATURE_HEADER: spend_sig,
            },
        )
        assert spent_resp.status_code == 200

        replayed_media_req, _ = await _build_signed_multipart_headers(
            api,
            "POST",
            f"{BASE_URL}/api/media/push",
            nonce=spent_nonce,
            files={"file": ("clip.mp4", media_bytes, "video/mp4")},
        )
        assert (await api.send(replayed_media_req)).status_code == 403

        replayed_ds_req, _ = await _build_signed_multipart_headers(
            api,
            "POST",
            f"{BASE_URL}/api/ds/upload",
            nonce=spent_nonce,
            files={"file": ("match.dslog", ds_bytes, "application/octet-stream")},
        )
        assert (await api.send(replayed_ds_req)).status_code == 403
        assert _snapshot_store(ctrl) == {}

        # 3. Valid live nonce + tampered signature or tampered body -> 403 without writing bundle store.
        bad_sig_media, _ = await _build_signed_multipart_headers(
            api,
            "POST",
            f"{BASE_URL}/api/media/push",
            token="wrong-token",
            files={"file": ("clip.mp4", media_bytes, "video/mp4")},
        )
        assert (await api.send(bad_sig_media)).status_code == 403

        tampered_media, _ = await _build_signed_multipart_headers(
            api,
            "POST",
            f"{BASE_URL}/api/media/push",
            body_override_for_sig=b"different-body-bytes",
            files={"file": ("clip.mp4", media_bytes, "video/mp4")},
        )
        assert (await api.send(tampered_media)).status_code == 403

        bad_sig_ds, _ = await _build_signed_multipart_headers(
            api,
            "POST",
            f"{BASE_URL}/api/ds/upload",
            token="wrong-token",
            files={"file": ("match.dslog", ds_bytes, "application/octet-stream")},
        )
        assert (await api.send(bad_sig_ds)).status_code == 403

        tampered_ds, _ = await _build_signed_multipart_headers(
            api,
            "POST",
            f"{BASE_URL}/api/ds/upload",
            body_override_for_sig=b"different-ds-body",
            files={"file": ("match.dslog", ds_bytes, "application/octet-stream")},
        )
        assert (await api.send(tampered_ds)).status_code == 403
        assert _snapshot_store(ctrl) == {}

        # 4. Properly signed requests succeed (and /api/update/apply reaches Ed25519 check -> 400).
        ok_media = await send_signed_cart_request(
            api,
            BASE_URL,
            PAIR_TOKEN,
            "POST",
            f"{BASE_URL}/api/media/push",
            data={
                "expected_sha256": media_sha,
                "metadata": json.dumps(
                    {
                        "event_code": "TXHOU",
                        "season_year": 2026,
                        "match_label": "Q1",
                    }
                ),
            },
            files={"file": ("clip.mp4", media_bytes, "video/mp4")},
        )
        assert ok_media.status_code == 200, ok_media.text

        ok_ds = await send_signed_cart_request(
            api,
            BASE_URL,
            PAIR_TOKEN,
            "POST",
            f"{BASE_URL}/api/ds/upload",
            files={"file": ("match.dslog", ds_bytes, "application/octet-stream")},
        )
        assert ok_ds.status_code == 200, ok_ds.text

        ota_resp = await send_signed_cart_request(
            api,
            BASE_URL,
            PAIR_TOKEN,
            "POST",
            f"{BASE_URL}/api/update/apply",
            data={"version": "9.9.9", "sha256": "a" * 64, "signature": "not-valid-sig"},
            files={"package": ("rel.zip", ota_bytes, "application/zip")},
        )
        assert ota_resp.status_code == 400 and "signature verification" in ota_resp.text, ota_resp.text


@pytest.mark.asyncio
async def test_update_apply_oversized_content_length_returns_413(tmp_path: Path) -> None:
    app = _paired_cart_app(tmp_path)
    await app.state.controller.initialize()

    messages: list[dict[str, Any]] = []
    oversized = MAX_OTA_PACKAGE_BYTES + 1_048_576 + 1

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/update/apply",
        "raw_path": b"/api/update/apply",
        "query_string": b"",
        "headers": [
            (b"host", b"10.1.18.250:8080"),
            (b"content-type", b"multipart/form-data; boundary=----oversized"),
            (b"content-length", str(oversized).encode("ascii")),
        ],
        "client": ("10.1.18.240", 50000),
        "server": ("10.1.18.250", 8080),
    }

    async def _receive() -> dict[str, Any]:
        raise AssertionError("Body must not be read when Content-Length exceeds limit")

    async def _send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, _receive, _send)
    assert messages[0]["type"] == "http.response.start"
    assert messages[0]["status"] == 413


def test_debrief_config_to_public_dict_redacts_pairing_token() -> None:
    pub_on = DebriefConfig(pairing_token="secret-118").to_public_dict()
    assert "pairing_token" not in pub_on
    assert pub_on["pairing_configured"] is True

    pub_empty = DebriefConfig(pairing_token="").to_public_dict()
    assert "pairing_token" not in pub_empty
    assert pub_empty["pairing_configured"] is False

    pub_ws = DebriefConfig(pairing_token="   \t ").to_public_dict()
    assert "pairing_token" not in pub_ws
    assert pub_ws["pairing_configured"] is False


@pytest.mark.asyncio
async def test_cart_debrief_endpoints_require_pairing_while_ds_downloads_stay_open(
    tmp_path: Path,
) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    bid, rel = _seed_match_bundle(ctrl)
    await ctrl.ledger.record_edit(
        BundleEditOp(
            op_id="op-test-1",
            origin="cart",
            op_type="delete_file",
            src_bundle_id=bid,
            src_relative_path="video/old.mp4",
            created_at=utc_now(),
        )
    )

    async with _client(app, peer="10.1.18.245") as remote:
        for method, path, body in [
            ("GET", "/api/bundles?role=debrief", None),
            ("GET", f"/api/bundles/{bid}/files/{rel}?role=debrief", None),
            ("GET", "/api/edits?role=debrief", None),
            (
                "POST",
                "/api/debrief/heartbeat",
                {"device_id": "debrief-1", "label": "Debrief 1", "status": "idle"},
            ),
            (
                "POST",
                "/api/debrief/ack",
                {"device_id": "debrief-1", "label": "Debrief 1", "bundle_id": bid, "files_synced": 1},
            ),
        ]:
            resp = await remote.request(method, path, json=body)
            assert resp.status_code == 403, (method, path, resp.status_code)

        # /ds browser <a download> routes remain accessible without pairing headers.
        ds_list = await remote.get("/api/bundles", params={"role": "ds"})
        assert ds_list.status_code == 200
        ds_file = await remote.get(f"/api/bundles/{bid}/files/{rel}", params={"role": "ds"})
        assert ds_file.status_code == 200
        assert ds_file.content == b"fake-sdr-mp4-content-118"


@pytest.mark.asyncio
async def test_debrief_sync_engine_pairing_and_pending_files_response_mac(tmp_path: Path) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    bid, ready_rel = _seed_match_bundle(ctrl, include_pending_field=True)

    seen_pending_headers: list[str] = []
    seen_mac_headers: list[str] = []
    inner = httpx.ASGITransport(app=app, client=("10.1.18.245", 50000))

    class RecordingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            resp = await inner.handle_async_request(request)
            if request.url.path == "/api/bundles":
                seen_pending_headers.append(resp.headers.get("X-Cart-Transcode-Pending-Files", ""))
                seen_mac_headers.append(resp.headers.get(PAIRING_RESPONSE_HEADER, ""))
            return resp

    wrong_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_wrong_archive"),
        data_dir=str(tmp_path / "debrief_wrong_data"),
        cart_url=BASE_URL,
        pairing_token="wrong-secret-token",
        auto_open_on_disconnect=False,
        auto_configure_usb_nic=False,
    )
    wrong_engine = DebriefSyncEngine(wrong_cfg, disk_usage_fn=lambda _p: (500 * 1024**3, 0, 500 * 1024**3))
    async with httpx.AsyncClient(transport=RecordingTransport(), base_url=BASE_URL) as hc:
        pulled_bad = await wrong_engine.sync_once(http_client=hc)
    assert pulled_bad == 0
    assert wrong_engine.link_state == "error"
    assert wrong_engine.store.list_bundles() == []

    good_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_good_archive"),
        data_dir=str(tmp_path / "debrief_good_data"),
        cart_url=BASE_URL,
        pairing_token=PAIR_TOKEN,
        device_id="debrief-1",
        label="Debrief 1",
        auto_open_on_disconnect=False,
        auto_configure_usb_nic=False,
    )
    good_engine = DebriefSyncEngine(good_cfg, disk_usage_fn=lambda _p: (500 * 1024**3, 0, 500 * 1024**3))
    async with httpx.AsyncClient(transport=RecordingTransport(), base_url=BASE_URL) as hc:
        pulled_ok = await good_engine.sync_once(http_client=hc)

    assert pulled_ok == 1
    assert good_engine.link_state == "docked_ready"
    assert any(hdr and "pending_hdr.mp4" in hdr for hdr in seen_pending_headers), seen_pending_headers
    assert any(bool(mac) for mac in seen_mac_headers)
    local_bundle = good_engine.store.get_bundle(bid)
    assert local_bundle is not None
    assert [f.relative_path for f in local_bundle[1].files] == [ready_rel]
    assert ctrl.state.debrief_devices["debrief-1"].status == "ready"
    cart_bundle = ctrl.store.get_bundle(bid)
    assert cart_bundle is not None and cart_bundle[1].sync_state.debrief_devices == "complete"


@pytest.mark.asyncio
async def test_debrief_sync_client_pairing(tmp_path: Path) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    bid, ready_rel = _seed_match_bundle(ctrl, include_pending_field=True)

    wrong_client = DebriefSyncClient(
        device_id="debrief-cli-bad",
        label="Debrief Bad",
        cart_url=BASE_URL,
        archive_root=tmp_path / "cli_bad_archive",
        pairing_token="wrong-secret",
    )
    async with _client(app, peer="10.1.18.246") as hc:
        assert await wrong_client.sync_once(http_client=hc) == 0
    assert wrong_client.store.list_bundles() == []
    assert "debrief-cli-bad" not in ctrl.state.debrief_devices

    good_client = DebriefSyncClient(
        device_id="debrief-cli-ok",
        label="Debrief OK",
        cart_url=BASE_URL,
        archive_root=tmp_path / "cli_ok_archive",
        pairing_token=PAIR_TOKEN,
    )
    async with _client(app, peer="10.1.18.246") as hc:
        pulled = await good_client.sync_once(http_client=hc)
    assert pulled == 1
    local_bundle = good_client.store.get_bundle(bid)
    assert local_bundle is not None
    assert [f.relative_path for f in local_bundle[1].files] == [ready_rel]
    assert ctrl.state.debrief_devices["debrief-cli-ok"].status == "ready"
    cart_bundle = ctrl.store.get_bundle(bid)
    assert cart_bundle is not None and cart_bundle[1].sync_state.debrief_devices == "complete"


@pytest.mark.asyncio
async def test_ds_log_pusher_pairing_streaming_upload_and_state_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()

    orig_body = Request.body

    async def _forbid_request_body(self: Request) -> bytes:
        if self.url.path == "/api/ds/upload":
            raise AssertionError("DsLogPusher upload must stream without Request.body()")
        return await orig_body(self)

    monkeypatch.setattr(Request, "body", _forbid_request_body)

    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir(parents=True, exist_ok=True)
    log_name = "2026_03_21 10_15_00 Sat.dslog"
    log_bytes = b"DSLOG-HEADER-" + bytes(range(256)) * 8
    (ds_dir / log_name).write_bytes(log_bytes)

    bad_state = tmp_path / "bad_state.json"
    bad_pusher = DsLogPusher(
        cart_url=BASE_URL,
        log_dir=ds_dir,
        state_path=bad_state,
        pairing_token="wrong-ds-token",
    )
    # Two scans required for file stability before upload is attempted.
    bad_pusher.discover_candidates()
    async with _client(app, peer="10.1.18.5") as hc:
        assert await bad_pusher.sync_once(http_client=hc) == 0
    assert ctrl.store.list_bundles() == []
    assert not bad_state.exists()

    good_state = tmp_path / "good_state.json"
    good_pusher = DsLogPusher(
        cart_url=BASE_URL,
        log_dir=ds_dir,
        state_path=good_state,
        pairing_token=PAIR_TOKEN,
    )
    good_pusher.discover_candidates()
    async with _client(app, peer="10.1.18.5") as hc:
        assert await good_pusher.sync_once(http_client=hc) == 1
        # Already persisted in state; second run skips re-upload.
        assert await good_pusher.sync_once(http_client=hc) == 0

    bundles = ctrl.store.list_bundles()
    assert len(bundles) == 1
    assert any(f.original_filename == log_name for f in bundles[0].files)
    entry = next(f for f in bundles[0].files if f.original_filename == log_name)
    stored_path = ctrl.store.file_path(
        ctrl.store.bundle_path(bundles[0].event_dir, bundles[0].match_dir),
        entry.relative_path,
    )
    assert stored_path.read_bytes() == log_bytes

    persisted = json.loads(good_state.read_text(encoding="utf-8"))
    assert persisted["pushed"] == [[log_name, len(log_bytes)]]


@pytest.mark.asyncio
async def test_browser_pairing_crypto_ts_vectors_and_ds_upload_interop(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    esbuild_bin = REPO_ROOT / "cart-hub" / "frontend" / "node_modules" / ".bin" / "esbuild"
    if not node_bin or not esbuild_bin.is_file():
        pytest.skip("node or cart-hub/frontend esbuild not available")

    bundle_path = tmp_path / "pairingCrypto.cjs"
    ts_entry = REPO_ROOT / "cart-hub" / "frontend" / "src" / "pairingCrypto.ts"
    build = subprocess.run(
        [
            str(esbuild_bin),
            str(ts_entry),
            "--bundle",
            "--format=cjs",
            "--platform=node",
            f"--outfile={bundle_path}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr or build.stdout

    sha_strings = [
        "",
        "abc",
        "a" * 55,
        "a" * 56,
        "b" * 64,
        "c" * 128,
        "Team 118 MARS caf\u00e9 \U0001f916",
    ]
    sha_raw = bytes(range(256))
    hmac_vectors = [
        ("short", ""),
        ("secret-118", "hello\nworld"),
        ("k" * 64, "exact-block-key"),
        ("k" * 80, "long-key-hashed-first"),
        ("utf8-key-\u03c0", "utf8-msg-\u00e9"),
    ]
    proof_vectors = [
        (PAIR_TOKEN, "11" * 16),
        (f"  {PAIR_TOKEN}  ", "ab" * 40),
        (PAIR_TOKEN, "not-hex"),
        ("", "11" * 16),
    ]
    sig_vectors = [
        (PAIR_TOKEN, "22" * 40, "GET", "/api/bundles", "role=ds", hashlib.sha256(b"").hexdigest(), ""),
        (
            PAIR_TOKEN,
            "33" * 40,
            "post",
            "/api/ds/upload",
            "",
            hashlib.sha256(b"body-118").hexdigest(),
            "44" * 16,
        ),
        (
            f"  {PAIR_TOKEN}  ",
            "55" * 40,
            "POST",
            "/api/bundles/Q 1/ack-pit-sync",
            "x=1&y=2",
            hashlib.sha256(b"{}").hexdigest(),
            "",
        ),
        (PAIR_TOKEN, "bad-nonce", "GET", "/api/bundles", "", hashlib.sha256(b"").hexdigest(), ""),
        ("", "66" * 40, "GET", "/api/bundles", "", hashlib.sha256(b"").hexdigest(), ""),
    ]
    mp_file_bytes = bytes(range(256)) * 3 + b"\r\n--tail--\r\n"
    mp_file_name = r"C:\Users\Public\Documents\FRC\Log Files\2026_03_21 12_00_00 Sat.dslog"

    payload = {
        "shaStrings": sha_strings,
        "shaRawB64": base64.b64encode(sha_raw).decode("ascii"),
        "hmacVectors": hmac_vectors,
        "proofVectors": proof_vectors,
        "sigVectors": sig_vectors,
        "mpField": "file",
        "mpFileName": mp_file_name,
        "mpBytesB64": base64.b64encode(mp_file_bytes).decode("ascii"),
        "mpContentType": "application/octet-stream",
    }
    js = r"""
const fs = require("fs");
const mod = require(process.argv[1]);
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const mp = mod.buildSingleFileMultipart(
  input.mpField,
  input.mpFileName,
  new Uint8Array(Buffer.from(input.mpBytesB64, "base64")),
  input.mpContentType
);
const out = {
  shaStrings: input.shaStrings.map((s) => mod.sha256Hex(s)),
  shaRaw: mod.sha256Hex(new Uint8Array(Buffer.from(input.shaRawB64, "base64"))),
  hmacs: input.hmacVectors.map(([k, m]) => mod.hmacSha256Hex(k, m)),
  proofs: input.proofVectors.map(([t, c]) => mod.computeCartChallengeProof(t, c)),
  sigs: input.sigVectors.map((args) => mod.computeRequestSignature(...args)),
  mpBoundary: mp.boundary,
  mpBodyB64: Buffer.from(mp.body).toString("base64"),
  mpBodySha256: mp.bodySha256,
  bodyShaHeader: mod.PAIRING_BODY_SHA256_HEADER,
  eqNonHex: mod.timingSafeEqualHex("zzzz", "zzzz"),
  eqUnicode: mod.timingSafeEqualHex("abc\u00e9", "abc\u00e9"),
  eqCaseInsensitive: mod.timingSafeEqualHex("deadbeef", "DEADBEEF"),
};
process.stdout.write(JSON.stringify(out));
"""
    run = subprocess.run(
        [node_bin, "-e", js, str(bundle_path)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr or run.stdout
    ts_out = json.loads(run.stdout)

    assert ts_out["bodyShaHeader"] == "X-Team118-Pair-Body-Sha256"
    assert ts_out["eqNonHex"] is False
    assert ts_out["eqUnicode"] is False
    assert ts_out["eqCaseInsensitive"] is True
    assert ts_out["shaStrings"] == [hashlib.sha256(s.encode("utf-8")).hexdigest() for s in sha_strings]
    assert ts_out["shaRaw"] == hashlib.sha256(sha_raw).hexdigest()
    assert ts_out["hmacs"] == [
        hmac.new(k.encode("utf-8"), m.encode("utf-8"), hashlib.sha256).hexdigest()
        for k, m in hmac_vectors
    ]
    assert ts_out["proofs"] == [compute_cart_challenge_proof(t, c) for t, c in proof_vectors]
    assert ts_out["sigs"] == [compute_pit_request_signature(*args) for args in sig_vectors]

    mp_body = base64.b64decode(ts_out["mpBodyB64"])
    mp_boundary = ts_out["mpBoundary"]
    mp_body_sha = ts_out["mpBodySha256"]
    assert mp_body_sha == hashlib.sha256(mp_body).hexdigest()
    assert mp_boundary.encode("ascii") in mp_body

    # Interop: sign TS-generated multipart body and POST to a real paired Cart Hub /api/ds/upload.
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    async with _client(app, peer="10.1.18.5") as api:
        nonce = await _fetch_nonce(api)
        challenge = new_pairing_challenge()
        ts_sig_run = subprocess.run(
            [
                node_bin,
                "-e",
                (
                    "const mod = require(process.argv[1]);"
                    "const [tok, nonce, bodySha, chall] = process.argv.slice(2);"
                    "process.stdout.write(mod.computeRequestSignature(tok, nonce, 'POST', '/api/ds/upload', '', bodySha, chall));"
                ),
                str(bundle_path),
                PAIR_TOKEN,
                nonce,
                mp_body_sha,
                challenge,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert ts_sig_run.returncode == 0, ts_sig_run.stderr or ts_sig_run.stdout
        ts_sig = ts_sig_run.stdout
        resp = await api.post(
            "/api/ds/upload",
            content=mp_body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={mp_boundary}",
                PAIRING_NONCE_HEADER: nonce,
                PAIRING_SIGNATURE_HEADER: ts_sig,
                PAIRING_CHALLENGE_HEADER: challenge,
                PAIRING_BODY_SHA256_HEADER: mp_body_sha,
            },
        )
    assert resp.status_code == 200, resp.text
    bundles = ctrl.store.list_bundles()
    assert len(bundles) == 1
    stored_entry = bundles[0].files[0]
    assert stored_entry.original_filename == "2026_03_21 12_00_00 Sat.dslog"
    stored_file = ctrl.store.file_path(
        ctrl.store.bundle_path(bundles[0].event_dir, bundles[0].match_dir),
        stored_entry.relative_path,
    )
    assert stored_file.read_bytes() == mp_file_bytes


@pytest.mark.parametrize(
    "rel_path",
    [
        "install.ps1",
        "deploy/provision-cart-win11.ps1",
        "deploy/provision-pit-win11.ps1",
        "deploy/provision-debrief-win11.ps1",
        "deploy/provision-field-recorder-win11.ps1",
        "deploy/provision-driver-station-win11.ps1",
    ],
)
def test_powershell_scripts_are_pure_ascii_utf8_no_bom(rel_path: str) -> None:
    raw = (REPO_ROOT / rel_path).read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{rel_path} must not have UTF-8 BOM"
    non_ascii = [b for b in raw if b > 127]
    assert not non_ascii, f"{rel_path} contains non-ASCII byte(s): {non_ascii[:5]}"


def test_powershell_pairing_parity_assertions() -> None:
    install_ps1 = (REPO_ROOT / "install.ps1").read_text(encoding="ascii")
    assert '[string]$PairingToken = ""' in install_ps1
    assert '"-PairingToken"' in install_ps1
    assert '$provArgs["PairingToken"] = $PairingToken' in install_ps1
    assert '$ProvisionArgs["PairingToken"] = $PairingToken' in install_ps1
    assert "function Format-Win32Arg" in install_ps1
    assert '("-PairingToken", (Format-Win32Arg $PairingToken))' in install_ps1 or (
        '("-PairingToken", (Format-Win32Arg $PairingToken))' in install_ps1.replace("@(", "(")
    )
    assert '("-GitHubToken", (Format-Win32Arg $GitHubToken))' in install_ps1.replace("@(", "(")
    assert r"[\x00-\x1f\x7f]" in install_ps1

    def _config_else_branch(ps_text: str, rel: str) -> str:
        marker = "if ($ForceConfig -or -not (Test-Path $ConfigPath))"
        idx = ps_text.find(marker)
        assert idx != -1, f"{rel} missing config check"
        else_idx = ps_text.find("\nelse {", idx)
        assert else_idx != -1, f"{rel} missing config else branch"
        end_idx = ps_text.find("\nif ($ConfigOverridesJson", else_idx)
        assert end_idx != -1, f"{rel} missing post-else ConfigOverridesJson block"
        return ps_text[else_idx:end_idx]

    cart_ps1 = (REPO_ROOT / "deploy/provision-cart-win11.ps1").read_text(encoding="ascii")
    assert "/media/sda1/ctre-logs" in cart_ps1
    assert r"""$PairingToken -replace '\\', '\\' -replace '"', '\"'""" in cart_ps1
    assert "[\r\n\x00]" not in cart_ps1  # literal regex text uses backslash escapes
    assert "\x00" not in cart_ps1
    assert r"[\x00-\x1f\x7f]" in cart_ps1
    assert (
        "[System.IO.File]::ReadAllText($ConfigOverridesJson, [System.Text.Encoding]::UTF8)"
        in cart_ps1
    )
    cart_else = _config_else_branch(cart_ps1, "deploy/provision-cart-win11.ps1")
    assert "pairing_token" in cart_else and "if ($PairingToken)" in cart_else

    for rel in (
        "deploy/provision-pit-win11.ps1",
        "deploy/provision-debrief-win11.ps1",
        "deploy/provision-driver-station-win11.ps1",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="ascii")
        assert r"[\x00-\x1f\x7f]" in text, rel
        assert r"""$PairingToken -replace '\\', '\\' -replace '"', '\"'""" in text, rel
        assert (
            "[System.IO.File]::ReadAllText($ConfigOverridesJson, [System.Text.Encoding]::UTF8)"
            in text
        ), rel
        assert "ReadAllText($ConfigPath)" not in text, f"{rel} has bare ReadAllText($ConfigPath)"
        else_block = _config_else_branch(text, rel)
        assert "pairing_token" in else_block and "if ($PairingToken)" in else_block, rel

    debrief_ps1 = (REPO_ROOT / "deploy/provision-debrief-win11.ps1").read_text(encoding="ascii")
    assert '[string]$PairingToken = ""' in debrief_ps1
    assert "pairing_token: $pairingYamlVal" in debrief_ps1

    ds_ps1 = (REPO_ROOT / "deploy/provision-driver-station-win11.ps1").read_text(encoding="ascii")
    assert '[string]$PairingToken = ""' in ds_ps1
    assert "pairing_token: $pairingYamlVal" in ds_ps1

    field_ps1 = (REPO_ROOT / "deploy/provision-field-recorder-win11.ps1").read_text(encoding="ascii")
    assert '[string]$PairingToken = ""' in field_ps1
    assert r"[\x00-\x1f\x7f]" in field_ps1
    assert "pairingToken" in field_ps1 and "$PairingToken" in field_ps1
    field_else = _config_else_branch(field_ps1, "deploy/provision-field-recorder-win11.ps1")
    assert "pairingToken" in field_else and "if ($PairingToken)" in field_else


async def _raw_asgi_post(
    app: Any,
    path: str,
    headers: list[tuple[bytes, bytes]],
    *,
    peer: str = "10.1.18.66",
    query_string: bytes = b"",
    receive: Any = None,
) -> tuple[int, bytes]:
    messages: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query_string,
        "headers": [(b"host", b"10.1.18.250:8080"), *headers],
        "client": (peer, 50000),
        "server": ("10.1.18.250", 8080),
    }

    async def _forbid_receive() -> dict[str, Any]:
        raise AssertionError("Body must not be read")

    async def _send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, receive or _forbid_receive, _send)
    status = messages[0]["status"]
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return status, body


def _make_simple_multipart(field: str, filename: str, content: bytes) -> tuple[bytes, bytes]:
    boundary = b"----Team118RawTestBoundary"
    body = (
        b"--" + boundary + b"\r\n"
        + f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode("ascii")
        + b"Content-Type: application/octet-stream\r\n\r\n"
        + content
        + b"\r\n--" + boundary + b"--\r\n"
    )
    return b"multipart/form-data; boundary=" + boundary, body


def _seed_dated_match_bundle(
    ctrl: Any,
    match_number: int,
    *,
    created_at_iso: str,
    content: bytes,
) -> tuple[str, str]:
    from datetime import datetime

    bdir, manifest = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=match_number,
        display_name=f"Q{match_number}",
        event_dir="2026_TXHOU",
        match_dir=f"Q{match_number}",
        bundle_kind="match",
    )
    manifest.created_at = datetime.fromisoformat(created_at_iso)
    ctrl.store.save_manifest(bdir, manifest)
    rel = f"video/q{match_number}.mp4"
    fp = bdir / rel
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(content)
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path=rel,
            category="field_video",
            source_device="cam-1",
            original_filename=f"q{match_number}.mp4",
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            ingested_at=utc_now(),
        ),
    )
    return manifest.bundle_id, rel


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/media/push", "/api/ds/upload", "/api/update/apply"])
async def test_preflight_zero_body_read_and_nonce_burn(tmp_path: Path, path: str) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()

    content_type, body = _make_simple_multipart(
        "package" if path == "/api/update/apply" else "file",
        "rel.zip" if path == "/api/update/apply" else "match.dslog",
        b"payload-118",
    )
    body_sha = hashlib.sha256(body).hexdigest()

    async with _client(app, peer="10.1.18.66") as api:
        # (a) Wrong signature / wrong token -> 403 without reading body.
        nonce_bad_tok = await _fetch_nonce(api)
        bad_sig = compute_pit_request_signature("wrong-token", nonce_bad_tok, "POST", path, "", body_sha)
        status, _ = await _raw_asgi_post(
            app,
            path,
            [
                (b"content-type", content_type),
                (b"content-length", str(len(body)).encode("ascii")),
                (PAIRING_NONCE_HEADER.lower().encode("ascii"), nonce_bad_tok.encode("ascii")),
                (PAIRING_SIGNATURE_HEADER.lower().encode("ascii"), bad_sig.encode("ascii")),
                (PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), body_sha.encode("ascii")),
            ],
        )
        assert status == 403

        # (b) Missing or malformed X-Team118-Pair-Body-Sha256 -> 403 without reading body.
        for bad_sha_hdrs in (
            [],
            [(PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), b"not-a-sha")],
            [(PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), b"a" * 63)],
            [(PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), b"g" * 64)],
        ):
            nonce_sha = await _fetch_nonce(api)
            sig = compute_pit_request_signature(PAIR_TOKEN, nonce_sha, "POST", path, "", body_sha)
            status, _ = await _raw_asgi_post(
                app,
                path,
                [
                    (b"content-type", content_type),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (PAIRING_NONCE_HEADER.lower().encode("ascii"), nonce_sha.encode("ascii")),
                    (PAIRING_SIGNATURE_HEADER.lower().encode("ascii"), sig.encode("ascii")),
                    *bad_sha_hdrs,
                ],
            )
            assert status == 403

        # (c) Replayed (already spent) nonce -> 403 without reading body.
        spent_nonce = await _fetch_nonce(api)
        spend_sig = compute_pit_request_signature(PAIR_TOKEN, spent_nonce, "GET", "/api/bundles", "role=pit")
        spend_resp = await api.get(
            "/api/bundles?role=pit",
            headers={PAIRING_NONCE_HEADER: spent_nonce, PAIRING_SIGNATURE_HEADER: spend_sig},
        )
        assert spend_resp.status_code == 200
        replay_sig = compute_pit_request_signature(PAIR_TOKEN, spent_nonce, "POST", path, "", body_sha)
        status, _ = await _raw_asgi_post(
            app,
            path,
            [
                (b"content-type", content_type),
                (b"content-length", str(len(body)).encode("ascii")),
                (PAIRING_NONCE_HEADER.lower().encode("ascii"), spent_nonce.encode("ascii")),
                (PAIRING_SIGNATURE_HEADER.lower().encode("ascii"), replay_sig.encode("ascii")),
                (PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), body_sha.encode("ascii")),
            ],
        )
        assert status == 403

        # (d) Valid preflight burns nonce immediately even if streamed body digest mismatches.
        burn_nonce = await _fetch_nonce(api)
        declared_sha = hashlib.sha256(b"declared-but-not-sent").hexdigest()
        burn_sig = compute_pit_request_signature(PAIR_TOKEN, burn_nonce, "POST", path, "", declared_sha)
        sent = False

        async def _send_mismatched_body() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        status, _ = await _raw_asgi_post(
            app,
            path,
            [
                (b"content-type", content_type),
                (b"content-length", str(len(body)).encode("ascii")),
                (PAIRING_NONCE_HEADER.lower().encode("ascii"), burn_nonce.encode("ascii")),
                (PAIRING_SIGNATURE_HEADER.lower().encode("ascii"), burn_sig.encode("ascii")),
                (PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), declared_sha.encode("ascii")),
            ],
            receive=_send_mismatched_body,
        )
        assert status == 403
        # Reusing the burned nonce is rejected at preflight with zero body reads.
        reuse_sig = compute_pit_request_signature(PAIR_TOKEN, burn_nonce, "POST", path, "", body_sha)
        status_reuse, _ = await _raw_asgi_post(
            app,
            path,
            [
                (b"content-type", content_type),
                (b"content-length", str(len(body)).encode("ascii")),
                (PAIRING_NONCE_HEADER.lower().encode("ascii"), burn_nonce.encode("ascii")),
                (PAIRING_SIGNATURE_HEADER.lower().encode("ascii"), reuse_sig.encode("ascii")),
                (PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), body_sha.encode("ascii")),
            ],
        )
        assert status_reuse == 403


@pytest.mark.asyncio
async def test_ds_upload_size_limit_middleware_headers_and_chunked_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _paired_cart_app(tmp_path)
    await app.state.controller.initialize()
    oversized = MAX_DS_LOG_BYTES + 100_000
    ct = b"multipart/form-data; boundary=----ds118"

    # (a) Conflicting duplicate Content-Length headers -> 400 without reading body.
    status, _ = await _raw_asgi_post(
        app,
        "/api/ds/upload",
        [(b"content-type", ct), (b"content-length", b"100"), (b"content-length", b"200")],
    )
    assert status == 400

    # (b) Second Content-Length oversized (conflicting) -> 400 without reading body;
    #     matching duplicate oversized Content-Length -> 413 without reading body.
    status, _ = await _raw_asgi_post(
        app,
        "/api/ds/upload",
        [
            (b"content-type", ct),
            (b"content-length", b"100"),
            (b"content-length", str(oversized).encode("ascii")),
        ],
    )
    assert status == 400
    status, _ = await _raw_asgi_post(
        app,
        "/api/ds/upload",
        [
            (b"content-type", ct),
            (b"content-length", str(oversized).encode("ascii")),
            (b"content-length", str(oversized).encode("ascii")),
        ],
    )
    assert status == 413

    # (c) Invalid / negative / empty Content-Length -> 400 without reading body.
    for bad_cl in (b"abc", b"-5", b""):
        status, _ = await _raw_asgi_post(
            app,
            "/api/ds/upload",
            [(b"content-type", ct), (b"content-length", bad_cl)],
        )
        assert status == 400, bad_cl

    # (d) Chunked upload (no Content-Length) exceeding limit -> 413 mid-stream.
    monkeypatch.setattr(cart_hub_app, "MAX_DS_LOG_BYTES", 1024)
    content_type, payload = _make_simple_multipart("file", "big.dslog", b"X" * 70_000)
    payload_sha = hashlib.sha256(payload).hexdigest()
    async with _client(app, peer="10.1.18.5") as api:
        nonce = await _fetch_nonce(api)
    sig = compute_pit_request_signature(PAIR_TOKEN, nonce, "POST", "/api/ds/upload", "", payload_sha)

    chunk_size = 16_384
    offset = 0

    async def _chunked_receive() -> dict[str, Any]:
        nonlocal offset
        if offset >= len(payload):
            return {"type": "http.disconnect"}
        chunk = payload[offset : offset + chunk_size]
        offset += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": offset < len(payload)}

    status, _ = await _raw_asgi_post(
        app,
        "/api/ds/upload",
        [
            (b"content-type", content_type),
            (PAIRING_NONCE_HEADER.lower().encode("ascii"), nonce.encode("ascii")),
            (PAIRING_SIGNATURE_HEADER.lower().encode("ascii"), sig.encode("ascii")),
            (PAIRING_BODY_SHA256_HEADER.lower().encode("ascii"), payload_sha.encode("ascii")),
        ],
        peer="10.1.18.5",
        receive=_chunked_receive,
    )
    assert status == 413


@pytest.mark.asyncio
async def test_response_mac_tampering_active_event_and_edits(tmp_path: Path) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXHOU", season_year=2026, source="cart")
    bid, _rel = _seed_match_bundle(ctrl)

    inner = httpx.ASGITransport(app=app, client=("10.1.18.245", 50000))

    class TamperActiveEventTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            resp = await inner.handle_async_request(request)
            if request.url.path == "/api/bundles":
                await resp.aread()
                hdrs = dict(resp.headers)
                hdrs["X-Cart-Active-Event"] = "2026_ROGUE"
                return httpx.Response(resp.status_code, headers=hdrs, content=resp.content)
            return resp

    async with httpx.AsyncClient(transport=TamperActiveEventTransport(), base_url=BASE_URL) as hc:
        for role in ("debrief", "pit"):
            with pytest.raises(PermissionError):
                await send_signed_cart_request(
                    hc,
                    BASE_URL,
                    PAIR_TOKEN,
                    "GET",
                    f"{BASE_URL}/api/bundles",
                    params={"role": role},
                    verify_response=True,
                )

    forged_op = BundleEditOp(
        op_id="forged-delete-118",
        origin="cart",
        op_type="delete_bundle",
        src_bundle_id=bid,
        created_at=utc_now(),
    ).model_dump(mode="json")
    forged_body = json.dumps([forged_op]).encode("utf-8")

    class TamperEditsTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            resp = await inner.handle_async_request(request)
            if request.url.path == "/api/edits":
                hdrs = dict(resp.headers)
                hdrs["content-length"] = str(len(forged_body))
                return httpx.Response(resp.status_code, headers=hdrs, content=forged_body)
            return resp

    # Debrief catches PermissionError, enters link_state="error", and preserves the local bundle.
    d_cfg = DebriefConfig(
        archive_root=str(tmp_path / "debrief_tamper_archive"),
        data_dir=str(tmp_path / "debrief_tamper_data"),
        cart_url=BASE_URL,
        pairing_token=PAIR_TOKEN,
        device_id="debrief-tamper",
        auto_open_on_disconnect=False,
        auto_configure_usb_nic=False,
    )
    d_engine = DebriefSyncEngine(d_cfg, disk_usage_fn=lambda _p: (500 * 1024**3, 0, 500 * 1024**3))
    d_engine.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
        bundle_id=bid,
    )
    async with httpx.AsyncClient(transport=TamperEditsTransport(), base_url=BASE_URL) as hc:
        await d_engine.sync_once(http_client=hc)
    assert d_engine.link_state == "error"
    assert d_engine.store.get_bundle(bid) is not None
    assert "forged-delete-118" not in d_engine._applied_edit_ids

    # Pit propagates PermissionError and never invokes on_edit_op or deletes local bundle.
    pit_store = BundleStore(tmp_path / "pit_tamper_archive")
    pit_store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
        bundle_id=bid,
    )
    pit_ledger = TransferLedger(tmp_path / "pit_tamper.db")
    await pit_ledger.init()
    seen_ops: list[BundleEditOp] = []

    async def _record_op(op: BundleEditOp) -> bool:
        seen_ops.append(op)
        return True

    pit_engine = PitSyncEngine(
        PitConfig(
            archive_root=str(tmp_path / "pit_tamper_archive"),
            data_dir=str(tmp_path / "pit_tamper_data"),
            pairing_token=PAIR_TOKEN,
            allowed_cart_hosts=["10.1.18.250"],
        ),
        pit_store,
        pit_ledger,
        PitLiveStatus(),
        on_edit_op=_record_op,
    )
    async with httpx.AsyncClient(transport=TamperEditsTransport(), base_url=BASE_URL) as hc:
        with pytest.raises(PermissionError):
            await pit_engine.sync_from_cart_http(BASE_URL, http_client=hc)
    assert seen_ops == []
    assert pit_store.get_bundle(bid) is not None


@pytest.mark.asyncio
async def test_download_role_edge_cases_and_precedence(tmp_path: Path) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    match_bid, match_rel = _seed_match_bundle(ctrl)

    def _seed_special(event_dir: str, match_dir: str, kind: str, rel: str) -> tuple[str, str]:
        bdir, manifest = ctrl.store.ensure_bundle(
            event_code=event_dir,
            season_year=2026,
            match_type=None,
            match_number=None,
            display_name=kind.title(),
            event_dir=event_dir,
            match_dir=match_dir,
            bundle_kind=kind,  # type: ignore[arg-type]
        )
        data = f"{kind}-secret-bytes".encode("ascii")
        fp = bdir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data)
        ctrl.store.record_file(
            bdir,
            BundleFileEntry(
                relative_path=rel,
                category="field_video",
                source_device="cam-1",
                original_filename=Path(rel).name,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                ingested_at=utc_now(),
            ),
        )
        return manifest.bundle_id, rel

    staged_bid, staged_rel = _seed_special("_STAGING", "Inbox", "staged", "video/staged.mp4")
    unsorted_bid, unsorted_rel = _seed_special("_UNSORTED", "Run_1", "unsorted", "video/unsorted.mp4")

    async with _client(app, peer="10.1.18.245") as remote:
        dl_url = f"{BASE_URL}/api/bundles/{match_bid}/files/{match_rel}"
        # Empty device_id + Range: unsigned -> 403, signed -> 206 exact 4-byte slice.
        unsigned_range = await remote.get(
            dl_url,
            params={"role": "debrief", "device_id": ""},
            headers={"Range": "bytes=0-3"},
        )
        assert unsigned_range.status_code == 403

        signed_range = await send_signed_cart_request(
            remote,
            BASE_URL,
            PAIR_TOKEN,
            "GET",
            dl_url,
            params={"role": "debrief", "device_id": ""},
            headers={"Range": "bytes=0-3"},
        )
        assert signed_range.status_code == 206
        assert signed_range.content == b"fake"
        assert signed_range.headers.get("content-range", "").startswith("bytes 0-3/")

        # role=ds on staged and unsorted bundles must be rejected (403) for non-loopback peer.
        assert (
            await remote.get(f"/api/bundles/{staged_bid}/files/{staged_rel}", params={"role": "ds"})
        ).status_code == 403
        assert (
            await remote.get(f"/api/bundles/{unsorted_bid}/files/{unsorted_rel}", params={"role": "ds"})
        ).status_code == 403

        # Query ?role=debrief takes precedence over X-Client-Role: ds header.
        assert (
            await remote.get(
                dl_url,
                params={"role": "debrief"},
                headers={"X-Client-Role": "ds"},
            )
        ).status_code == 403
        assert (
            await remote.get(
                "/api/bundles",
                params={"role": "debrief"},
                headers={"X-Client-Role": "ds"},
            )
        ).status_code == 403


@pytest.mark.asyncio
async def test_debrief_permission_error_vs_disk_error_and_blank_token_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()
    older_bid, _ = _seed_dated_match_bundle(
        ctrl, 1, created_at_iso="2026-03-21T10:00:00+00:00", content=b"older-q1-bytes"
    )
    latest_bid, _ = _seed_dated_match_bundle(
        ctrl, 2, created_at_iso="2026-03-21T11:00:00+00:00", content=b"latest-q2-bytes"
    )

    def _make_engine(tag: str, *, token: str = PAIR_TOKEN) -> tuple[DebriefSyncEngine, list[str]]:
        opened: list[str] = []
        cfg = DebriefConfig(
            archive_root=str(tmp_path / f"d_{tag}_archive"),
            data_dir=str(tmp_path / f"d_{tag}_data"),
            cart_url=BASE_URL,
            pairing_token=token,
            device_id=f"debrief-{tag}",
            auto_open_on_disconnect=True,
            min_dock_seconds_for_auto_open=0.0,
            disconnect_probe_threshold=1,
            auto_configure_usb_nic=False,
        )
        engine = DebriefSyncEngine(
            cfg,
            disk_usage_fn=lambda _p: (500 * 1024**3, 0, 500 * 1024**3),
            open_browser_fn=lambda url: opened.append(url) or True,
            monotonic_fn=lambda: 100.0,
        )
        engine._docked_since_mono = 0.0
        return engine, opened

    orig_signed_headers = debrief_sync_mod.signed_cart_headers

    # (a) Latest-phase signing PermissionError -> error state, NOT "Disk write error", no auto-open.
    async def _fail_latest_signing(*args: Any, **kwargs: Any) -> tuple[dict[str, str], str]:
        url = str(args[4]) if len(args) > 4 else str(kwargs.get("url", ""))
        if latest_bid in url:
            raise PermissionError("simulated latest signing failure")
        return await orig_signed_headers(*args, **kwargs)

    monkeypatch.setattr(debrief_sync_mod, "signed_cart_headers", _fail_latest_signing)
    eng_latest, opened_latest = _make_engine("latest")
    async with _client(app, peer="10.1.18.245") as hc:
        await eng_latest.sync_once(http_client=hc)
    assert eng_latest.link_state == "error"
    assert eng_latest.last_error is not None
    assert "Disk write error" not in eng_latest.last_error
    assert "simulated latest signing failure" in eng_latest.last_error
    assert opened_latest == []

    # (b) Backfill-phase signing PermissionError -> error state, NOT "Disk write error", no auto-open.
    async def _fail_backfill_signing(*args: Any, **kwargs: Any) -> tuple[dict[str, str], str]:
        url = str(args[4]) if len(args) > 4 else str(kwargs.get("url", ""))
        if older_bid in url:
            raise PermissionError("simulated backfill signing failure")
        return await orig_signed_headers(*args, **kwargs)

    monkeypatch.setattr(debrief_sync_mod, "signed_cart_headers", _fail_backfill_signing)
    eng_backfill, opened_backfill = _make_engine("backfill")
    async with _client(app, peer="10.1.18.245") as hc:
        await eng_backfill.sync_once(http_client=hc)
    assert eng_backfill.link_state == "error"
    assert eng_backfill.last_error is not None
    assert "Disk write error" not in eng_backfill.last_error
    assert "simulated backfill signing failure" in eng_backfill.last_error
    assert opened_backfill == []

    # (c) Local filesystem PermissionError from writer.open -> still reported as "Disk write error".
    monkeypatch.setattr(debrief_sync_mod, "signed_cart_headers", orig_signed_headers)

    def _fail_disk_open(self: Any) -> None:
        raise PermissionError(errno.EACCES, "Access denied")

    monkeypatch.setattr(debrief_sync_mod.StreamingAtomicWriter, "open", _fail_disk_open)
    eng_disk, _ = _make_engine("disk")
    async with _client(app, peer="10.1.18.245") as hc:
        await eng_disk.sync_once(http_client=hc)
    assert eng_disk.link_state == "error"
    assert eng_disk.last_error is not None and "Disk write error" in eng_disk.last_error

    # (d) Blank pairing_token against paired Cart surfaces actionable debrief-config.yaml message.
    eng_blank, opened_blank = _make_engine("blank", token="")
    async with _client(app, peer="10.1.18.245") as hc:
        await eng_blank.sync_once(http_client=hc)
    assert eng_blank.link_state == "error"
    assert eng_blank.last_error is not None
    assert "pairing_token" in eng_blank.last_error
    assert "debrief-config.yaml" in eng_blank.last_error
    assert opened_blank == []


@pytest.mark.asyncio
async def test_ds_log_pusher_edge_cases_and_debrief_client_ack_403(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _paired_cart_app(tmp_path)
    ctrl = app.state.controller
    await ctrl.initialize()

    def _write_ds_pair(subdir: str, first: tuple[str, bytes], second: tuple[str, bytes]) -> Path:
        ds_dir = tmp_path / subdir
        ds_dir.mkdir(parents=True, exist_ok=True)
        p1 = ds_dir / first[0]
        p2 = ds_dir / second[0]
        p1.write_bytes(first[1])
        p2.write_bytes(second[1])
        os.utime(p2, (1_700_000_100, 1_700_000_100))
        os.utime(p1, (1_700_000_200, 1_700_000_200))
        return ds_dir

    # (a) Local file PermissionError skips just that file and continues pushing remaining files.
    ds_a = _write_ds_pair("ds_a", ("locked.dslog", b"LOCKED-118"), ("open.dslog", b"OPEN-118"))
    pusher_a = DsLogPusher(
        cart_url=BASE_URL,
        log_dir=ds_a,
        max_age_hours=0,
        state_path=tmp_path / "state_a.json",
        pairing_token=PAIR_TOKEN,
    )
    pusher_a.discover_candidates()
    real_open = builtins.open

    def _open_guard(file: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(str(file)).name == "locked.dslog":
            raise PermissionError("locked by DS")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _open_guard)
    async with _client(app, peer="10.1.18.5") as hc:
        assert await pusher_a.sync_once(http_client=hc) == 1
    monkeypatch.setattr(builtins, "open", real_open)
    assert ("open.dslog", len(b"OPEN-118")) in pusher_a._pushed_keys
    assert ("locked.dslog", len(b"LOCKED-118")) not in pusher_a._pushed_keys

    # (b) signed_cart_headers PermissionError aborts the entire batch immediately.
    ds_b = _write_ds_pair("ds_b", ("b1.dslog", b"B1-118"), ("b2.dslog", b"B2-118"))
    pusher_b = DsLogPusher(
        cart_url=BASE_URL,
        log_dir=ds_b,
        max_age_hours=0,
        state_path=tmp_path / "state_b.json",
        pairing_token=PAIR_TOKEN,
    )
    pusher_b.discover_candidates()
    sign_calls = 0

    async def _fail_sign(*args: Any, **kwargs: Any) -> tuple[dict[str, str], str]:
        nonlocal sign_calls
        sign_calls += 1
        raise PermissionError("bad nonce")

    monkeypatch.setattr(ds_pusher_mod, "signed_cart_headers", _fail_sign)
    async with _client(app, peer="10.1.18.5") as hc:
        assert await pusher_b.sync_once(http_client=hc) == 0
    monkeypatch.setattr(ds_pusher_mod, "signed_cart_headers", signed_cart_headers)
    assert sign_calls == 1
    assert pusher_b._pushed_keys == set()

    # (c) File truncated between Pass 1 and Pass 2 is caught cleanly without corrupting _pushed_keys.
    ds_c = tmp_path / "ds_c"
    ds_c.mkdir(parents=True, exist_ok=True)
    trunc_path = ds_c / "trunc.dslog"
    trunc_path.write_bytes(b"T" * 4096)
    pusher_c = DsLogPusher(
        cart_url=BASE_URL,
        log_dir=ds_c,
        max_age_hours=0,
        state_path=tmp_path / "state_c.json",
        pairing_token=PAIR_TOKEN,
    )
    pusher_c.discover_candidates()
    orig_hash_fn = ds_pusher_mod._hash_multipart_file

    def _hash_then_truncate(path: Path, header: bytes, footer: bytes) -> tuple[str, int, int]:
        result = orig_hash_fn(path, header, footer)
        path.write_bytes(b"T" * 10)
        return result

    monkeypatch.setattr(ds_pusher_mod, "_hash_multipart_file", _hash_then_truncate)
    async with _client(app, peer="10.1.18.5") as hc:
        assert await pusher_c.sync_once(http_client=hc) == 0
    monkeypatch.setattr(ds_pusher_mod, "_hash_multipart_file", orig_hash_fn)
    assert pusher_c._pushed_keys == set()

    # (d) File modified mid-flight causing HTTP 403 does NOT abort batch as bad pairing token.
    ds_d = _write_ds_pair("ds_d", ("mod1.dslog", b"MOD1-INIT"), ("ok2.dslog", b"OK2-DATA"))
    pusher_d = DsLogPusher(
        cart_url=BASE_URL,
        log_dir=ds_d,
        max_age_hours=0,
        state_path=tmp_path / "state_d.json",
        pairing_token=PAIR_TOKEN,
    )
    pusher_d.discover_candidates()
    inner = httpx.ASGITransport(app=app, client=("10.1.18.5", 50000))
    upload_attempt = 0

    class MidFlightModifyTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal upload_attempt
            if request.url.path == "/api/ds/upload":
                upload_attempt += 1
                if upload_attempt == 1:
                    (ds_d / "mod1.dslog").write_bytes(b"MOD1-CHANGED-LONGER")
                    return httpx.Response(403, json={"detail": "Pairing signature required"})
            return await inner.handle_async_request(request)

    async with httpx.AsyncClient(transport=MidFlightModifyTransport(), base_url=BASE_URL) as hc:
        assert await pusher_d.sync_once(http_client=hc) == 1
    assert ("ok2.dslog", len(b"OK2-DATA")) in pusher_d._pushed_keys
    assert not any(name == "mod1.dslog" for name, _ in pusher_d._pushed_keys)

    # (e) DsLogPusher catches httpx.WriteError and httpx.RemoteProtocolError cleanly.
    for exc_cls, msg in (
        (httpx.WriteError, "broken pipe"),
        (httpx.RemoteProtocolError, "connection reset"),
    ):
        ds_e = tmp_path / f"ds_e_{exc_cls.__name__}"
        ds_e.mkdir(parents=True, exist_ok=True)
        (ds_e / "net.dslog").write_bytes(b"NET-118")
        pusher_e = DsLogPusher(
            cart_url=BASE_URL,
            log_dir=ds_e,
            max_age_hours=0,
            state_path=tmp_path / f"state_e_{exc_cls.__name__}.json",
            pairing_token=PAIR_TOKEN,
        )
        pusher_e.discover_candidates()

        class FailingUploadTransport(httpx.AsyncBaseTransport):
            def __init__(self, exc: Exception) -> None:
                self._exc = exc

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/api/ds/upload":
                    raise self._exc
                return await inner.handle_async_request(request)

        async with httpx.AsyncClient(
            transport=FailingUploadTransport(exc_cls(msg)), base_url=BASE_URL
        ) as hc:
            assert await pusher_e.sync_once(http_client=hc) == 0
        assert pusher_e._pushed_keys == set()

    # (f) DebriefSyncClient leaves _last_acked_signature as None when /api/debrief/ack returns 403.
    _seed_match_bundle(ctrl)

    class Ack403Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/debrief/ack":
                return httpx.Response(403, json={"detail": "Pairing signature required"})
            return await inner.handle_async_request(request)

    cli = DebriefSyncClient(
        device_id="debrief-ack-403",
        label="Debrief Ack 403",
        cart_url=BASE_URL,
        archive_root=tmp_path / "cli_ack_403",
        pairing_token=PAIR_TOKEN,
    )
    async with httpx.AsyncClient(transport=Ack403Transport(), base_url=BASE_URL) as hc:
        await cli.sync_once(http_client=hc)
    assert cli._last_acked_signature is None
