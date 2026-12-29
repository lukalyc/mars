"""Tests for lean dock-gated 2027 Driver Station log pusher (`tools/ds_log_pusher.py`)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import struct
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import httpx
import pytest
from cart_hub.app import create_app
from cart_hub.config import CartConfig
from frc_match_core.wpilog_inspector import inspect_wpilog

import tools.ds_log_pusher as ds_pusher_mod
from tools.ds_log_pusher import (
    DEFAULT_DS_LOG_DIR,
    DEFAULT_DS_LOG_DIR_2027,
    DEFAULT_DS_LOG_DIRS,
    MAX_HEARTBEAT_PENDING_FILES,
    MIN_POLL_INTERVAL_SECONDS,
    DsLogPusher,
    _run_with_signals,
    build_pusher_from_args,
    compute_wpilog_complete_prefix,
    default_ds_state_path,
)

PAIR_TOKEN = "team118-test-ds-2027-secret"
CART_URL = "http://cart-hub"


def _pack_record(entry_id: int, ts_us: int, payload: bytes) -> bytes:
    hdr = 3 | (3 << 2) | (7 << 4)
    return (
        bytes([hdr])
        + entry_id.to_bytes(4, "little")
        + len(payload).to_bytes(4, "little")
        + ts_us.to_bytes(8, "little")
        + payload
    )


def _pack_var_record(
    entry_id: int,
    entry_len: int,
    ts_us: int,
    ts_len: int,
    payload: bytes,
    size_len: int,
) -> bytes:
    hdr = (entry_len - 1) | ((size_len - 1) << 2) | ((ts_len - 1) << 4)
    return (
        bytes([hdr])
        + entry_id.to_bytes(entry_len, "little")
        + len(payload).to_bytes(size_len, "little")
        + ts_us.to_bytes(ts_len, "little")
        + payload
    )


def _pack_start(target_id: int, name: str, type_str: str) -> bytes:
    name_b = name.encode("utf-8")
    type_b = type_str.encode("utf-8")
    payload = (
        b"\x00"
        + struct.pack("<I", target_id)
        + struct.pack("<I", len(name_b))
        + name_b
        + struct.pack("<I", len(type_b))
        + type_b
        + struct.pack("<I", 0)
    )
    return _pack_record(0, 0, payload)


def _build_wpilog_prefix(
    *,
    fms_attached: bool = True,
    enabled: bool = True,
    extra_header: bytes = b"",
    extra_payload_bytes: int = 0,
) -> bytes:
    chunks = [
        b"WPILOG" + struct.pack("<HI", 0x0100, len(extra_header)) + extra_header,
        _pack_start(1, "DS:enabled", "boolean"),
        _pack_start(2, "DS:autonomous", "boolean"),
        _pack_start(3, "DS:fms", "boolean"),
        _pack_start(4, "Robot/Data", "raw"),
        _pack_record(3, 0, b"\x01" if fms_attached else b"\x00"),
        _pack_record(2, 0, b"\x00"),
        _pack_record(1, 0, b"\x01" if enabled else b"\x00"),
    ]
    if extra_payload_bytes > 0:
        chunks.append(_pack_record(4, 100_000, b"D" * extra_payload_bytes))
    return b"".join(chunks)


@pytest.mark.asyncio
async def test_dock_gated_dormancy_skips_ds_web_scan_and_hashing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir()
    (ds_dir / "2027_03_29 14_30_00.dslog").write_bytes(b"DSLOG" * 100)

    seen_urls: list[str] = []
    scan_calls = 0
    hash_calls = 0

    def _fail_scan(self: DsLogPusher) -> Any:
        nonlocal scan_calls
        scan_calls += 1
        raise AssertionError("_scan_for_sync must not run when Cart is unreachable")

    def _fail_hash(*args: Any, **kwargs: Any) -> Any:
        nonlocal hash_calls
        hash_calls += 1
        raise AssertionError("_hash_multipart_file must not run when Cart is unreachable")

    monkeypatch.setattr(DsLogPusher, "_scan_for_sync", _fail_scan)
    monkeypatch.setattr(ds_pusher_mod, "_hash_multipart_file", _fail_hash)

    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=ds_dir,
        state_path=tmp_path / "state.json",
        pairing_token=PAIR_TOKEN,
    )

    for mode in ("connect_error", "http_503", "captive_html"):
        seen_urls.clear()

        def _handler(request: httpx.Request, _mode: str = mode) -> httpx.Response:
            seen_urls.append(str(request.url))
            if _mode == "connect_error":
                raise httpx.ConnectError("Cart unreachable")
            if _mode == "http_503":
                return httpx.Response(503, json={"status": "starting"})
            return httpx.Response(200, text="<html>captive portal</html>")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_handler), base_url=CART_URL
        ) as hc:
            assert await pusher.sync_once(http_client=hc) == 0

        assert seen_urls == [f"{CART_URL}/api/health"]
        assert scan_calls == 0
        assert hash_calls == 0


@pytest.mark.asyncio
async def test_fms_controlled_deferral_and_fail_open(tmp_path: Path) -> None:
    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir()
    (ds_dir / "2027_03_29 14_30_00.dslog").write_bytes(b"DSLOG-118")

    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=ds_dir,
        state_path=tmp_path / "state.json",
        ds_web_url="http://127.0.0.1:6768",
    )
    pusher.discover_candidates()

    # fmsControlled=true defers uploads and heartbeats completely.
    seen_deferred: list[str] = []

    def _fms_true(request: httpx.Request) -> httpx.Response:
        seen_deferred.append(f"{request.method} {request.url}")
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if str(request.url) == "http://127.0.0.1:6768/ip":
            return httpx.Response(200, json={"fmsControlled": True})
        raise AssertionError(f"Unexpected request while FMS controlled: {request.url}")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_fms_true), base_url=CART_URL
    ) as hc:
        assert await pusher.sync_once(http_client=hc) == 0
    assert seen_deferred == [
        f"GET {CART_URL}/api/health",
        "GET http://127.0.0.1:6768/ip",
    ]

    # Fail-open when :6768/ip is unreachable, 500, or invalid JSON.
    for ip_mode in ("error", "http_500", "bad_json", "fms_false"):
        sub_dir = tmp_path / f"ds_{ip_mode}"
        sub_dir.mkdir()
        (sub_dir / "match.dslog").write_bytes(b"OK-118")
        p = DsLogPusher(
            cart_url=CART_URL,
            log_dir=sub_dir,
            state_path=tmp_path / f"state_{ip_mode}.json",
            ds_web_url="http://127.0.0.1:6768",
        )
        p.discover_candidates()
        uploads = 0

        def _handler(request: httpx.Request, _ip_mode: str = ip_mode) -> httpx.Response:
            nonlocal uploads
            if request.url.path == "/api/health":
                return httpx.Response(200, json={"status": "ok"})
            if str(request.url) == "http://127.0.0.1:6768/ip":
                if _ip_mode == "error":
                    raise httpx.ConnectError("DS web server offline")
                if _ip_mode == "http_500":
                    return httpx.Response(500)
                if _ip_mode == "bad_json":
                    return httpx.Response(200, text="not-json")
                return httpx.Response(200, json={"fmsControlled": False})
            if request.url.path == "/api/ds/heartbeat":
                return httpx.Response(200, json={"ok": True})
            if request.url.path == "/api/ds/upload":
                uploads += 1
                return httpx.Response(200, json={"status": "ok"})
            return httpx.Response(404)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_handler), base_url=CART_URL
        ) as hc:
            assert await p.sync_once(http_client=hc) == 1
        assert uploads == 1


@pytest.mark.asyncio
async def test_dual_dir_watching_and_wpilogxz_waits_for_stability(tmp_path: Path) -> None:
    assert DEFAULT_DS_LOG_DIRS == (DEFAULT_DS_LOG_DIR_2027, DEFAULT_DS_LOG_DIR)

    dir_2027 = tmp_path / "FIRSTDriverStation" / "Logs"
    dir_2026 = tmp_path / "FRC" / "Log Files"
    dir_2027.mkdir(parents=True)
    dir_2026.mkdir(parents=True)

    f_xz = dir_2027 / "FIRST_DS_20270329_143000_FMS_TXMAN_Q_10.wpilogxz"
    f_xz.write_bytes(b"\xfd7zXZ\x00" + b"A" * 200)
    f_legacy = dir_2026 / "2026_03_29 14_30_00 Sun.dslog"
    f_legacy.write_bytes(b"LEGACY-DSLOG")
    f_dup_old = dir_2026 / "shared.dslog"
    f_dup_new = dir_2027 / "shared.dslog"
    f_dup_old.write_bytes(b"OLD")
    f_dup_new.write_bytes(b"NEWER-BYTES")
    now = time.time()
    os.utime(f_dup_old, (now - 10, now - 10))
    os.utime(f_dup_new, (now - 2, now - 2))

    uploaded: list[str] = []
    heartbeats: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/ds/heartbeat":
            heartbeats.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/api/ds/upload":
            body = request.content.decode("latin-1")
            for name in (f_xz.name, f_legacy.name, "shared.dslog"):
                if f'filename="{name}"' in body:
                    uploaded.append(name)
                    if name == "shared.dslog":
                        assert "NEWER-BYTES" in body
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dirs=[dir_2027, dir_2026],
        state_path=tmp_path / "state.json",
        ds_web_url=None,
        open_file_grace_seconds=0.0,
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_handler), base_url=CART_URL
    ) as hc:
        # Poll 1: records initial snapshots; emits idle (not ready) with 3 unsettled files.
        assert await pusher.sync_once(http_client=hc) == 0
        assert heartbeats[-1]["status"] == "idle"
        assert heartbeats[-1]["pending_files"] == 3

        # Grow .wpilogxz before Poll 2 -> must NOT upload as Track B snapshot.
        f_xz.write_bytes(b"\xfd7zXZ\x00" + b"A" * 1000)
        st = f_xz.stat()
        os.utime(f_xz, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))

        # Poll 2: stable legacy + deduped shared upload; growing .wpilogxz stays unsettled -> idle(1).
        heartbeats.clear()
        assert await pusher.sync_once(http_client=hc) == 2
        assert set(uploaded) == {f_legacy.name, "shared.dslog"}
        assert heartbeats[-1]["status"] == "idle"
        assert heartbeats[-1]["pending_files"] == 1

        # Poll 3: .wpilogxz now stable across Poll 2->3 -> uploads full file and reports ready(0).
        heartbeats.clear()
        assert await pusher.sync_once(http_client=hc) == 1
        assert f_xz.name in uploaded
        assert heartbeats[-1]["status"] == "ready"
        assert heartbeats[-1]["pending_files"] == 0


def test_yaml_config_loading_cli_override_env_fallback_and_missing_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "ds-pusher.yaml"
    d1 = tmp_path / "logs1"
    d2 = tmp_path / "logs2"
    state = tmp_path / "state.json"
    cfg_path.write_text(
        "\n".join(
            [
                "cart_url: http://10.1.18.250:8080",
                "log_dirs:",
                f"  - {d1}",
                f"  - {d2}",
                f"state_file: {state}",
                "pairing_token: yaml-secret",
                "poll_interval_seconds: 5.5",
                "max_age_hours: 12",
                "ds_web_url: http://127.0.0.1:6768",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MARS_PAIRING_TOKEN", "env-secret")

    from_yaml = build_pusher_from_args(["--config", str(cfg_path)])
    assert from_yaml.cart_url == "http://10.1.18.250:8080"
    assert from_yaml.log_dirs == (d1, d2)
    assert from_yaml.state_path == state
    assert from_yaml.pairing_token == "yaml-secret"
    assert from_yaml.poll_interval == 5.5
    assert from_yaml.max_age_hours == 12.0
    assert from_yaml.ds_web_url == "http://127.0.0.1:6768"

    # CLI overrides YAML values including empty --pairing-token and empty --ds-web-url.
    override_dir = tmp_path / "override_logs"
    override_state = tmp_path / "override_state.json"
    overridden = build_pusher_from_args(
        [
            "--config",
            str(cfg_path),
            "--cart-url",
            "http://127.0.0.1:9999/",
            "--log-dir",
            str(override_dir),
            "--state-file",
            str(override_state),
            "--pairing-token",
            "",
            "--poll-interval",
            "1.25",
            "--max-age-hours",
            "6",
            "--ds-web-url",
            "",
        ]
    )
    assert overridden.cart_url == "http://127.0.0.1:9999"
    assert overridden.log_dirs == (override_dir,)
    assert overridden.state_path == override_state
    assert overridden.pairing_token == ""
    assert overridden.poll_interval == 1.25
    assert overridden.max_age_hours == 6.0
    assert overridden.ds_web_url is None

    # Fallback to MARS_PAIRING_TOKEN env var + legacy poll_interval / log_dir keys.
    cfg_no_tok = tmp_path / "ds-no-tok.yaml"
    cfg_no_tok.write_text(
        "\n".join(
            [
                f"log_dir: {d1}",
                "poll_interval: 7.0",
            ]
        ),
        encoding="utf-8",
    )
    from_env = build_pusher_from_args(["--config", str(cfg_no_tok)])
    assert from_env.log_dirs == (d1,)
    assert from_env.poll_interval == 7.0
    assert from_env.pairing_token == "env-secret"

    # Explicit --config pointing to a missing file must fail fast (exit code 2).
    with pytest.raises(SystemExit) as exc_info:
        build_pusher_from_args(["--config", str(tmp_path / "does-not-exist.yaml")])
    assert exc_info.value.code == 2


def test_default_state_path_outside_first_log_dirs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as mp:
        mp.setattr(ds_pusher_mod.os, "name", "nt")
        mp.setattr(ds_pusher_mod, "Path", PureWindowsPath)
        mp.setenv("ProgramData", r"D:\ProgramData")
        assert default_ds_state_path() == PureWindowsPath(
            r"D:\ProgramData\Team118\ds_companion\ds-pusher-state.json"
        )
        # Empty ProgramData env var falls back cleanly to C:\ProgramData.
        mp.setenv("ProgramData", "")
        assert default_ds_state_path() == PureWindowsPath(
            r"C:\ProgramData\Team118\ds_companion\ds-pusher-state.json"
        )

    class _FakePosixPath(PurePosixPath):
        @classmethod
        def home(cls) -> PurePosixPath:
            return cls("/home/team118")

    with monkeypatch.context() as mp:
        mp.setattr(ds_pusher_mod.os, "name", "posix")
        mp.setattr(ds_pusher_mod, "Path", _FakePosixPath)
        assert default_ds_state_path() == PurePosixPath(
            "/home/team118/.local/state/team118-mars/ds-pusher-state.json"
        )


def test_compute_wpilog_complete_prefix_cases(tmp_path: Path) -> None:
    # 1. Valid header + records
    valid = _build_wpilog_prefix(extra_header=b"meta118", extra_payload_bytes=128)
    p_valid = tmp_path / "valid.wpilog"
    p_valid.write_bytes(valid)
    assert compute_wpilog_complete_prefix(p_valid) == len(valid)
    assert compute_wpilog_complete_prefix(p_valid, max_bytes=len(valid) - 5) < len(valid)

    # 2. Trailing truncated record trimmed cleanly to exact prior complete record offset
    p_trunc = tmp_path / "trunc.wpilog"
    partial_tail = _pack_record(4, 200_000, b"X" * 50)[:25]
    p_trunc.write_bytes(valid + partial_tail)
    assert compute_wpilog_complete_prefix(p_trunc) == len(valid)

    # 3. Variable 1B/2B/3B entry_len/size_len/ts_len + 0-byte payload records
    var_header = b"WPILOG" + struct.pack("<HI", 0x0100, 0)
    r_1b = _pack_var_record(entry_id=1, entry_len=1, ts_us=10, ts_len=1, payload=b"A", size_len=1)
    r_2b = _pack_var_record(
        entry_id=0x0123, entry_len=2, ts_us=0x0234, ts_len=2, payload=b"B" * 300, size_len=2
    )
    r_3b_empty = _pack_var_record(
        entry_id=0x010203, entry_len=3, ts_us=0x040506, ts_len=3, payload=b"", size_len=3
    )
    var_blob = var_header + r_1b + r_2b + r_3b_empty
    p_var = tmp_path / "var.wpilog"
    p_var.write_bytes(var_blob + r_2b[:5])
    assert compute_wpilog_complete_prefix(p_var) == len(var_blob)

    # 4. Incremental start_offset resumes cleanly and returns 0 if first resumed record is corrupt
    resume_off = len(var_header + r_1b)
    assert compute_wpilog_complete_prefix(p_var, start_offset=resume_off) == len(var_blob)
    p_bad_resume = tmp_path / "bad_resume.wpilog"
    p_bad_resume.write_bytes(var_header + r_1b + b"\x80\x01\x02\x03")
    assert compute_wpilog_complete_prefix(p_bad_resume, start_offset=resume_off) == 0

    # 5. Invalid magic -> 0
    p_bad_magic = tmp_path / "bad_magic.wpilog"
    p_bad_magic.write_bytes(b"NOTLOG" + struct.pack("<HI", 0x0100, 0) + b"\x00" * 64)
    assert compute_wpilog_complete_prefix(p_bad_magic) == 0

    # 6. Wrong version -> 0
    p_bad_ver = tmp_path / "bad_ver.wpilog"
    p_bad_ver.write_bytes(b"WPILOG" + struct.pack("<HI", 0x0200, 0))
    assert compute_wpilog_complete_prefix(p_bad_ver) == 0

    # 7. Incomplete header -> 0
    p_short = tmp_path / "short.wpilog"
    p_short.write_bytes(b"WPILOG\x00")
    assert compute_wpilog_complete_prefix(p_short) == 0
    p_short_extra = tmp_path / "short_extra.wpilog"
    p_short_extra.write_bytes(b"WPILOG" + struct.pack("<HI", 0x0100, 100) + b"tiny")
    assert compute_wpilog_complete_prefix(p_short_extra) == 0

    # 8. Header only (0 records) -> 0
    p_empty = tmp_path / "empty.wpilog"
    p_empty.write_bytes(b"WPILOG" + struct.pack("<HI", 0x0100, 0))
    assert compute_wpilog_complete_prefix(p_empty) == 0

    # 9. Huge malformed payload_len stops safely at previous complete record
    huge_rec = (
        bytes([3 | (3 << 2) | (7 << 4)])
        + (4).to_bytes(4, "little")
        + (100 * 1024 * 1024).to_bytes(4, "little")
        + (300_000).to_bytes(8, "little")
        + b"abc"
    )
    p_huge = tmp_path / "huge.wpilog"
    p_huge.write_bytes(valid + huge_rec)
    assert compute_wpilog_complete_prefix(p_huge) == len(valid)

    # 10. Reserved high bit (0x80) stops safely at previous complete record
    p_resv = tmp_path / "resv.wpilog"
    p_resv.write_bytes(valid + b"\x80\x01\x02\x03\x04")
    assert compute_wpilog_complete_prefix(p_resv) == len(valid)


@pytest.mark.asyncio
async def test_growing_wpilog_snapshot_sha256_growth_threshold_and_final_upload(
    tmp_path: Path,
) -> None:
    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir()
    name = "FIRST_DS_20270329_143000_FMS_TXMAN_Q_7.wpilog"
    log_path = ds_dir / name

    part1_complete = _build_wpilog_prefix(extra_payload_bytes=4096)
    partial_tail = _pack_record(4, 200_000, b"T" * 128)[:40]
    log_path.write_bytes(part1_complete)

    uploaded_bodies: list[tuple[bytes, str | None, str | None]] = []
    heartbeats: list[dict[str, Any]] = []
    from frc_match_core.http_security import PairingNonceStore

    nonces = PairingNonceStore()

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/health":
            from frc_match_core.http_security import compute_cart_challenge_proof

            challenge = request.url.params.get("challenge", "")
            payload: dict[str, Any] = {"status": "ok"}
            proof = compute_cart_challenge_proof(PAIR_TOKEN, challenge)
            if proof:
                payload["pairing_proof"] = proof
            return httpx.Response(200, json=payload)
        if request.url.path == "/api/pairing/nonce":
            return httpx.Response(200, json={"nonce": nonces.issue()})
        if request.url.path == "/api/ds/heartbeat":
            heartbeats.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/api/ds/upload":
            raw = request.content
            claimed_sha = request.headers.get("X-Team118-Pair-Body-Sha256")
            actual_sha = hashlib.sha256(raw).hexdigest()
            assert claimed_sha == actual_sha
            uploaded_bodies.append(
                (raw, claimed_sha, request.headers.get("X-Team118-Batch-Remaining"))
            )
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    state_path = tmp_path / "state.json"
    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=ds_dir,
        state_path=state_path,
        pairing_token=PAIR_TOKEN,
        ds_web_url=None,
        open_file_grace_seconds=0.0,
        snapshot_growth_threshold_bytes=65_536,
    )

    def _extract_file_bytes(multipart_raw: bytes) -> bytes:
        _, _, rest = multipart_raw.partition(b"\r\n\r\n")
        idx = rest.rfind(b"\r\n--")
        assert idx >= 0
        return rest[:idx]

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_handler), base_url=CART_URL
    ) as hc:
        # Poll 1: initial discovery emits idle (not ready).
        assert await pusher.sync_once(http_client=hc) == 0
        assert heartbeats[-1]["status"] == "idle"
        assert heartbeats[-1]["pending_files"] == 1

        # Poll 2: grew with trailing truncated record -> uploads exact complete prefix.
        part2_complete = part1_complete + _pack_record(4, 150_000, b"B" * 2048)
        log_path.write_bytes(part2_complete + partial_tail)
        st = log_path.stat()
        os.utime(log_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
        assert await pusher.sync_once(http_client=hc) == 1
        assert len(uploaded_bodies) == 1
        assert _extract_file_bytes(uploaded_bodies[0][0]) == part2_complete
        assert uploaded_bodies[0][2] == "0"
        assert pusher._pushed_snapshots[name] == len(part2_complete)

        # Poll 3: grew by < 64 KB while active -> skips snapshot re-upload; status stays ready.
        part3_complete = part2_complete + _pack_record(4, 250_000, b"C" * 10_000)
        log_path.write_bytes(part3_complete)
        st = log_path.stat()
        os.utime(log_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
        heartbeats.clear()
        assert await pusher.sync_once(http_client=hc) == 0
        assert len(uploaded_bodies) == 1
        assert heartbeats[-1]["status"] == "ready"
        assert heartbeats[-1]["pending_files"] == 0

        # Poll 4: grew by >= 64 KB while active -> re-uploads new record-aligned snapshot.
        part4_complete = part3_complete + _pack_record(4, 350_000, b"D" * 70_000)
        log_path.write_bytes(part4_complete + partial_tail)
        st = log_path.stat()
        os.utime(log_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
        assert await pusher.sync_once(http_client=hc) == 1
        assert len(uploaded_bodies) == 2
        assert _extract_file_bytes(uploaded_bodies[1][0]) == part4_complete
        assert pusher._pushed_snapshots[name] == len(part4_complete)

        # Poll 5: file closes with tiny (< 64 KB) final record -> registers new size.
        final_bytes = part4_complete + _pack_record(1, 500_000, b"\x00")
        log_path.write_bytes(final_bytes)
        st = log_path.stat()
        os.utime(log_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
        assert await pusher.sync_once(http_client=hc) == 0

        # Poll 6: unchanged across 2 polls -> Track A ALWAYS uploads final full file.
        assert await pusher.sync_once(http_client=hc) == 1
        assert len(uploaded_bodies) == 3
        assert _extract_file_bytes(uploaded_bodies[2][0]) == final_bytes
        assert (name, len(final_bytes)) in pusher._pushed_keys
        assert name not in pusher._pushed_snapshots

    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted == {"version": 1, "pushed": [[name, len(final_bytes)]]}


def test_file_shrink_and_unreadable_dir_snapshot_hygiene(tmp_path: Path) -> None:
    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir()
    name = "FIRST_DS_20270329_143000_FMS_TXMAN_Q_9.wpilog"
    log_path = ds_dir / name
    log_path.write_bytes(_build_wpilog_prefix(extra_payload_bytes=512))
    initial_size = log_path.stat().st_size

    state_path = tmp_path / "state.json"
    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=ds_dir,
        state_path=state_path,
        ds_web_url=None,
    )
    pusher.discover_candidates()
    # Simulate snapshot uploaded at size smaller than shrunk size (prev_snap <= new_size < prev_size).
    pusher._pushed_snapshots[name] = 100
    log_path.write_bytes(_build_wpilog_prefix(extra_payload_bytes=128))
    new_size = log_path.stat().st_size
    assert 100 <= new_size < initial_size
    st = log_path.stat()
    os.utime(log_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))

    pusher.discover_candidates()
    assert name not in pusher._pushed_snapshots
    assert pusher._state_dirty is True

    # Unreadable/missing sibling directory must NOT prune existing _pushed_snapshots.
    missing_dir = tmp_path / "missing_drive"
    pusher_two = DsLogPusher(
        cart_url=CART_URL,
        log_dirs=[ds_dir, missing_dir],
        state_path=tmp_path / "state2.json",
        ds_web_url=None,
    )
    pusher_two._pushed_snapshots["other_on_missing.wpilog"] = 2048
    pusher_two.discover_candidates()
    assert pusher_two._pushed_snapshots["other_on_missing.wpilog"] == 2048


@pytest.mark.asyncio
async def test_heartbeat_sequence_batch_remaining_and_latest_fms_match(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_logs"
    empty_dir.mkdir()
    empty_events: list[dict[str, Any]] = []

    def _empty_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/ds/heartbeat":
            empty_events.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    empty_pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=empty_dir,
        state_path=tmp_path / "empty_state.json",
        ds_web_url=None,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_empty_handler), base_url=CART_URL
    ) as hc:
        assert await empty_pusher.sync_once(http_client=hc) == 0
    assert empty_events == [
        {
            "status": "ready",
            "pending_files": 0,
            "latest_fms_match": None,
            "batch_in_progress": False,
        }
    ]

    ds_dir = tmp_path / "ds_logs"
    ds_dir.mkdir()
    now = time.time()

    f_q12 = ds_dir / "FIRST_DS_20270329_143000_FMS_TXMAN_Q_12.wpilog"
    f_q14 = ds_dir / "FIRST_DS_20270329_144000_FMS_TXMAN_Q_14.wpilogxz"
    f_timed = ds_dir / "FIRST_DS_20270329_150000_TIMED_TXMAN_Q_99.wpilog"
    f_plain = ds_dir / "FIRST_DS_20270329_151000.wpilog"
    f_q12.write_bytes(_build_wpilog_prefix())
    f_q14.write_bytes(b"\xfd7zXZ\x00" + b"X" * 64)
    f_timed.write_bytes(_build_wpilog_prefix(fms_attached=False))
    f_plain.write_bytes(_build_wpilog_prefix(fms_attached=False))
    os.utime(f_q12, (now - 10, now - 10))
    os.utime(f_q14, (now - 5, now - 5))
    os.utime(f_timed, (now - 2, now - 2))
    os.utime(f_plain, (now - 1, now - 1))

    events: list[tuple[str, Any]] = []
    fail_upload = [False]

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/ds/heartbeat":
            body = json.loads(request.content.decode("utf-8"))
            events.append(("heartbeat", body))
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/api/ds/upload":
            rem = request.headers.get("X-Team118-Batch-Remaining")
            events.append(("upload", rem))
            if fail_upload[0]:
                return httpx.Response(500, json={"detail": "disk hiccup"})
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=ds_dir,
        state_path=tmp_path / "state.json",
        ds_web_url=None,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_handler), base_url=CART_URL
    ) as hc:
        # Poll 1: unsettled files emit idle (NOT ready) with latest_fms_match == Q14.
        assert await pusher.sync_once(http_client=hc) == 0
        assert events == [
            (
                "heartbeat",
                {
                    "status": "idle",
                    "pending_files": 4,
                    "latest_fms_match": "Q14",
                    "batch_in_progress": False,
                },
            )
        ]

        # Poll 2: syncing -> 4 uploads with remaining 3, 2, 1, 0 -> ready.
        events.clear()
        assert await pusher.sync_once(http_client=hc) == 4
        assert events[0] == (
            "heartbeat",
            {
                "status": "syncing",
                "pending_files": 4,
                "latest_fms_match": "Q14",
                "batch_in_progress": True,
            },
        )
        assert list(events[1:-1]) == [
            ("upload", "3"),
            ("upload", "2"),
            ("upload", "1"),
            ("upload", "0"),
        ]
        assert events[-1] == (
            "heartbeat",
            {
                "status": "ready",
                "pending_files": 0,
                "latest_fms_match": "Q14",
                "batch_in_progress": False,
            },
        )

        # Upload failure emits status="error" with remaining count.
        f_err = ds_dir / "FIRST_DS_20270329_152000_FMS_TXMAN_Q_15.wpilog"
        f_err.write_bytes(_build_wpilog_prefix())
        fail_upload[0] = True
        events.clear()
        assert await pusher.sync_once(http_client=hc) == 0
        assert events == [
            (
                "heartbeat",
                {
                    "status": "idle",
                    "pending_files": 1,
                    "latest_fms_match": "Q15",
                    "batch_in_progress": False,
                },
            )
        ]
        events.clear()
        assert await pusher.sync_once(http_client=hc) == 0
        assert events[-1] == (
            "heartbeat",
            {
                "status": "error",
                "pending_files": 1,
                "latest_fms_match": "Q15",
                "batch_in_progress": False,
            },
        )

    # Heartbeat HTTP 403 stops sync cleanly without uploading.
    sub_dir = tmp_path / "ds_hb_403"
    sub_dir.mkdir()
    (sub_dir / "FIRST_DS_20270329_152500_FMS_TXMAN_Q_16.wpilog").write_bytes(_build_wpilog_prefix())
    p_403 = DsLogPusher(
        cart_url=CART_URL,
        log_dir=sub_dir,
        state_path=tmp_path / "state_403.json",
        ds_web_url=None,
    )
    p_403.discover_candidates()
    upload_attempts = 0

    def _hb_403(request: httpx.Request) -> httpx.Response:
        nonlocal upload_attempts
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/ds/heartbeat":
            return httpx.Response(403, json={"detail": "Pairing signature required"})
        if request.url.path == "/api/ds/upload":
            upload_attempts += 1
        return httpx.Response(403)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_hb_403), base_url=CART_URL
    ) as hc:
        assert await p_403.sync_once(http_client=hc) == 0
    assert upload_attempts == 0


@pytest.mark.asyncio
async def test_hardening_poll_clamp_pending_cap_and_save_state_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for bad in (0.0, -5.0, 0.01):
        p = DsLogPusher(cart_url=CART_URL, log_dir=tmp_path, state_path=tmp_path / "s.json", poll_interval=bad)
        assert p.poll_interval == MIN_POLL_INTERVAL_SECONDS
    p_nan = DsLogPusher(
        cart_url=CART_URL, log_dir=tmp_path, state_path=tmp_path / "s.json", poll_interval=float("nan")
    )
    assert p_nan.poll_interval == 3.0

    # pending_files is capped at MAX_HEARTBEAT_PENDING_FILES.
    sent_pending: list[int] = []

    def _hb_handler(request: httpx.Request) -> httpx.Response:
        sent_pending.append(json.loads(request.content.decode("utf-8"))["pending_files"])
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_hb_handler), base_url=CART_URL
    ) as hc:
        assert await p_nan._send_heartbeat(
            hc,
            paired=False,
            status="idle",
            pending_files=99_999,
            latest_fms_match=None,
            batch_in_progress=False,
        )
    assert sent_pending == [MAX_HEARTBEAT_PENDING_FILES]

    # _save_state returning False keeps _state_dirty set.
    def _fail_write(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ds_pusher_mod, "atomic_write_json", _fail_write)
    p_dirty = DsLogPusher(
        cart_url=CART_URL, log_dir=tmp_path, state_path=tmp_path / "dirty.json", ds_web_url=None
    )
    p_dirty._state_dirty = True
    assert p_dirty._save_state() is False
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"status": "ok"})),
        base_url=CART_URL,
    ) as hc:
        await p_dirty.sync_once(http_client=hc)
    assert p_dirty._state_dirty is True

    # ReadError and CloseError during upload return cleanly without crashing.
    for exc_cls in (httpx.ReadError, httpx.CloseError):
        sub = tmp_path / f"disc_{exc_cls.__name__}"
        sub.mkdir()
        (sub / "match.dslog").write_bytes(b"DATA-118")
        p_disc = DsLogPusher(
            cart_url=CART_URL,
            log_dir=sub,
            state_path=tmp_path / f"state_{exc_cls.__name__}.json",
            ds_web_url=None,
            enable_heartbeat=False,
        )
        p_disc.discover_candidates()

        def _disc_handler(request: httpx.Request, _exc: type[httpx.RequestError] = exc_cls) -> httpx.Response:
            if request.url.path == "/api/health":
                return httpx.Response(200, json={"status": "ok"})
            raise _exc("cable pulled")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_disc_handler), base_url=CART_URL
        ) as hc:
            assert await p_disc.sync_once(http_client=hc) == 0


@pytest.mark.asyncio
async def test_end_to_end_real_cart_app_heartbeat_snapshot_and_final_replace(
    tmp_path: Path,
) -> None:
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        pairing_token=PAIR_TOKEN,
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
    )
    app = create_app(cfg, start_workers=False)
    ctrl = app.state.controller
    await ctrl.initialize()

    try:
        ds_dir = tmp_path / "FIRSTDriverStation" / "Logs"
        ds_dir.mkdir(parents=True)
        now_utc = datetime.now(timezone.utc)
        ts = now_utc.strftime("%Y%m%d_%H%M%S")
        name = f"FIRST_DS_{ts}_FMS_TXMAN_Q_21.wpilog"
        log_path = ds_dir / name

        snap_bytes = _build_wpilog_prefix(fms_attached=True, enabled=True, extra_payload_bytes=4096)
        partial_tail = _pack_record(4, 250_000, b"Z" * 200)[:35]
        log_path.write_bytes(snap_bytes[:64])

        pusher = DsLogPusher(
            cart_url=CART_URL,
            log_dirs=[ds_dir],
            state_path=tmp_path / "state.json",
            pairing_token=PAIR_TOKEN,
            ds_web_url=None,
            open_file_grace_seconds=0.0,
            snapshot_growth_threshold_bytes=65_536,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("10.1.18.5", 50000)),
            base_url=CART_URL,
        ) as hc:
            # Poll 1: initial discovery emits idle (NOT ready) with latest_fms_match == Q21.
            assert await pusher.sync_once(http_client=hc) == 0
            assert ctrl.state.ds_status == "idle"
            assert ctrl.state.ds_pending_files == 1
            assert ctrl.state.ds_latest_fms_match == "Q21"
            assert ctrl.state.ds_batch_in_progress is False

            # Poll 2: active growing file with trailing truncated record -> valid snapshot ingested.
            log_path.write_bytes(snap_bytes + partial_tail)
            st = log_path.stat()
            os.utime(log_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
            assert await pusher.sync_once(http_client=hc) == 1

            bundles = ctrl.store.list_bundles()
            assert len(bundles) == 1
            bdir = ctrl.store.bundle_path(bundles[0].event_dir, bundles[0].match_dir)
            ds_entries = [f for f in bundles[0].files if f.original_filename == name]
            assert len(ds_entries) == 1
            stored = ctrl.store.file_path(bdir, ds_entries[0].relative_path)
            assert stored.read_bytes() == snap_bytes
            assert inspect_wpilog(stored).valid_wpilog is True
            assert ctrl.state.ds_status == "ready"
            assert ctrl.state.ds_pending_files == 0

            # Poll 3 & 4: file completes with final record -> replaced in-place with final bytes.
            final_bytes = snap_bytes + _pack_record(4, 300_000, b"F" * 1024)
            log_path.write_bytes(final_bytes)
            st = log_path.stat()
            os.utime(log_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
            assert await pusher.sync_once(http_client=hc) == 0
            assert await pusher.sync_once(http_client=hc) == 1

            bundles_after = ctrl.store.list_bundles()
            assert len(bundles_after) == 1
            ds_entries_after = [f for f in bundles_after[0].files if f.original_filename == name]
            assert len(ds_entries_after) == 1
            assert ds_entries_after[0].size_bytes == len(final_bytes)
            assert ds_entries_after[0].sha256 == hashlib.sha256(final_bytes).hexdigest()
            assert stored.read_bytes() == final_bytes
            assert ctrl.state.ds_logs_ingested == 2
    finally:
        await ctrl.ledger.close()


@pytest.mark.asyncio
async def test_stop_cancels_inflight_sync_within_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _slow_sync(self: DsLogPusher, *, http_client: httpx.AsyncClient | None = None) -> int:
        started.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return 0

    monkeypatch.setattr(DsLogPusher, "sync_once", _slow_sync)
    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=tmp_path,
        state_path=tmp_path / "state.json",
        poll_interval=30.0,
    )
    task = asyncio.create_task(pusher.run())
    await asyncio.wait_for(started.wait(), timeout=2.0)
    pusher.stop()
    await asyncio.wait_for(task, timeout=2.0)
    assert cancelled.is_set()


@pytest.mark.skipif(os.name == "nt", reason="os.kill(SIGTERM) terminates pytest worker on Windows")
@pytest.mark.asyncio
async def test_signal_handler_stops_pusher_quickly(tmp_path: Path) -> None:
    pusher = DsLogPusher(
        cart_url=CART_URL,
        log_dir=tmp_path,
        state_path=tmp_path / "state.json",
        poll_interval=30.0,
        enable_dock_probe=False,
        enable_heartbeat=False,
    )
    task = asyncio.create_task(_run_with_signals(pusher))
    await asyncio.sleep(0.05)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(task, timeout=2.0)
