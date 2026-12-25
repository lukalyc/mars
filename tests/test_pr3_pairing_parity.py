"""Wave 2 tests for PR 3 pairing auth parity across Cart Hub, Debrief, DS pusher, browser crypto, and PS1 scripts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from cart_hub.app import MAX_OTA_PACKAGE_BYTES
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from debrief_agent.config import DebriefConfig
from debrief_agent.sync import DebriefSyncEngine
from frc_match_core import BundleEditOp, BundleFileEntry
from frc_match_core.http_security import (
    PAIRING_CHALLENGE_HEADER,
    PAIRING_NONCE_HEADER,
    PAIRING_RESPONSE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    compute_cart_challenge_proof,
    compute_pit_request_signature,
    new_pairing_challenge,
    send_signed_cart_request,
)
from frc_match_core.models import utc_now
from starlette.requests import Request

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
    return req, {
        PAIRING_NONCE_HEADER: use_nonce,
        PAIRING_SIGNATURE_HEADER: sig,
        PAIRING_CHALLENGE_HEADER: challenge,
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

    async def _forbid_request_body(self: Request) -> bytes:
        raise AssertionError("DsLogPusher upload must stream without Request.body()")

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

    cart_ps1 = (REPO_ROOT / "deploy/provision-cart-win11.ps1").read_text(encoding="ascii")
    assert "/media/sda1/ctre-logs" in cart_ps1
    assert r"""$PairingToken -replace '\\', '\\' -replace '"', '\"'""" in cart_ps1
    assert "[\r\n\x00]" not in cart_ps1  # literal regex text uses backslash-r
    assert r"[\r\n\x00]" in cart_ps1
    assert (
        "[System.IO.File]::ReadAllText($ConfigOverridesJson, [System.Text.Encoding]::UTF8)"
        in cart_ps1
    )

    for rel in ("deploy/provision-pit-win11.ps1", "deploy/provision-debrief-win11.ps1"):
        text = (REPO_ROOT / rel).read_text(encoding="ascii")
        assert r"[\r\n\x00]" in text, rel
        assert r"""$PairingToken -replace '\\', '\\' -replace '"', '\"'""" in text, rel
        assert (
            "[System.IO.File]::ReadAllText($ConfigOverridesJson, [System.Text.Encoding]::UTF8)"
            in text
        ), rel

    debrief_ps1 = (REPO_ROOT / "deploy/provision-debrief-win11.ps1").read_text(encoding="ascii")
    assert '[string]$PairingToken = ""' in debrief_ps1
    assert "pairing_token: $pairingYamlVal" in debrief_ps1

    field_ps1 = (REPO_ROOT / "deploy/provision-field-recorder-win11.ps1").read_text(encoding="ascii")
    assert '[string]$PairingToken = ""' in field_ps1
    assert "pairingToken" in field_ps1 and "$PairingToken" in field_ps1
