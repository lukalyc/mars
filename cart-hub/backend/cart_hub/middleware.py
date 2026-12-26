"""ASGI middlewares, WebSocket broadcast hub, and streaming helpers for Cart Hub."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Callable
from typing import Any

from fastapi import WebSocket
from frc_match_core.http_security import (
    PAIRING_BODY_SHA256_HEADER,
    PAIRING_CHALLENGE_HEADER,
    PAIRING_NONCE_HEADER,
    PAIRING_SIGNATURE_HEADER,
    PairingNonceStore,
    is_valid_sha256_hex,
)

DEFAULT_MAX_OTA_PACKAGE_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_DS_LOG_BYTES = 128 * 1024 * 1024
DEFAULT_MAX_MEDIA_PUSH_BYTES = 8 * 1024 * 1024 * 1024

PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY = "team118.pairing_preflight_body_sha256"
_STREAMING_UPLOAD_PATHS = frozenset({"/api/ds/upload", "/api/media/push", "/api/update/apply"})


def _app_attr(name: str, default: Any) -> Any:
    """Resolve attributes via `cart_hub.app` so runtime monkeypatches remain effective."""
    mod = sys.modules.get("cart_hub.app")
    return getattr(mod, name, default) if mod is not None else default


class _UploadBodyTooLarge(Exception):
    pass


async def _send_json_error(send: Any, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class DsUploadSizeLimitMiddleware:
    """Enforce upload size limits for POST /api/ds/upload, /api/media/push, and /api/update/apply."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("method", "").upper() == "POST":
            path = scope.get("path")
            limit: int | None = None
            label = "Upload"
            if path == "/api/ds/upload":
                max_ds_bytes = _app_attr("MAX_DS_LOG_BYTES", DEFAULT_MAX_DS_LOG_BYTES)
                limit = max_ds_bytes + 65_536
                label = f"DS log exceeds maximum allowed size ({max_ds_bytes // (1024 * 1024)} MB)."
            elif path == "/api/media/push":
                max_media_bytes = _app_attr("MAX_MEDIA_PUSH_BYTES", DEFAULT_MAX_MEDIA_PUSH_BYTES)
                limit = max_media_bytes + 1_048_576
                label = (
                    f"Field video exceeds maximum allowed size "
                    f"({max_media_bytes // (1024 * 1024 * 1024)} GB)."
                )
            elif path == "/api/update/apply":
                max_ota_bytes = _app_attr("MAX_OTA_PACKAGE_BYTES", DEFAULT_MAX_OTA_PACKAGE_BYTES)
                limit = max_ota_bytes + 1_048_576
                label = (
                    f"Release package exceeds maximum allowed size "
                    f"({max_ota_bytes // (1024 * 1024)} MB)."
                )
            if limit is not None:
                parsed_lengths: list[int] = []
                for key, val in scope.get("headers", []):
                    if key.lower() == b"content-length":
                        raw_text = val.decode("latin-1").strip()
                        if not raw_text or not raw_text.isascii() or not raw_text.isdigit():
                            await _send_json_error(send, 400, "Invalid Content-Length header.")
                            return
                        content_length = int(raw_text)
                        if content_length < 0:
                            await _send_json_error(send, 400, "Invalid Content-Length header.")
                            return
                        parsed_lengths.append(content_length)
                if len(set(parsed_lengths)) > 1:
                    await _send_json_error(send, 400, "Conflicting Content-Length headers.")
                    return
                if any(length > limit for length in parsed_lengths):
                    await _send_json_error(send, 413, label)
                    return

                received_bytes = 0
                body_too_large_msg: str | None = None
                response_started = False
                sent_too_large = False

                async def limited_receive() -> Any:
                    nonlocal received_bytes, body_too_large_msg
                    message = await receive()
                    if message.get("type") == "http.request":
                        received_bytes += len(message.get("body", b""))
                        if received_bytes > limit:
                            body_too_large_msg = label
                            raise _UploadBodyTooLarge(label)
                    return message

                async def tracked_send(message: Any) -> None:
                    nonlocal response_started, sent_too_large
                    if body_too_large_msg is not None:
                        if not response_started and not sent_too_large:
                            sent_too_large = True
                            response_started = True
                            await _send_json_error(send, 413, body_too_large_msg)
                        return
                    if message.get("type") == "http.response.start":
                        response_started = True
                    await send(message)

                try:
                    await self.app(scope, limited_receive, tracked_send)
                except _UploadBodyTooLarge as exc:
                    if not response_started and not sent_too_large:
                        sent_too_large = True
                        response_started = True
                        await _send_json_error(send, 413, str(exc))
                        return
                    if not sent_too_large:
                        raise
                return
        await self.app(scope, receive, send)


class StreamingPairingPreflightMiddleware:
    """Verify pairing signature and burn the nonce before streaming upload bodies are read."""

    def __init__(
        self,
        app: Any,
        *,
        get_pairing_token: Callable[[], str],
        pairing_nonces: PairingNonceStore,
    ) -> None:
        self.app = app
        self._get_pairing_token = get_pairing_token
        self._pairing_nonces = pairing_nonces

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            scope.get("type") != "http"
            or scope.get("method", "").upper() != "POST"
            or scope.get("path") not in _STREAMING_UPLOAD_PATHS
        ):
            await self.app(scope, receive, send)
            return
        token = (self._get_pairing_token() or "").strip()
        if not token:
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        nonce = headers.get(PAIRING_NONCE_HEADER.lower())
        signature = headers.get(PAIRING_SIGNATURE_HEADER.lower())
        challenge = headers.get(PAIRING_CHALLENGE_HEADER.lower(), "")
        declared_sha = (headers.get(PAIRING_BODY_SHA256_HEADER.lower()) or "").strip().lower()
        method = scope.get("method", "POST")
        path = scope.get("path", "")
        query = scope.get("query_string", b"").decode("latin-1")
        if not is_valid_sha256_hex(declared_sha) or not self._pairing_nonces.verify_request(
            token,
            nonce,
            signature,
            method,
            path,
            query,
            body_sha256=declared_sha,
            challenge=challenge,
        ):
            await _send_json_error(send, 403, "Pairing signature required")
            return
        scope[PAIRING_PREFLIGHT_BODY_SHA256_SCOPE_KEY] = declared_sha
        await self.app(scope, receive, send)


def _measure_upload_size(file_obj: Any) -> int | None:
    try:
        pos = file_obj.tell()
        file_obj.seek(0, os.SEEK_END)
        size = int(file_obj.tell())
        file_obj.seek(pos)
        return size
    except Exception:
        return None


class WebSocketHub:
    """Tracks connected touchscreen/DS WebSocket clients and broadcasts state JSON."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        text = json.dumps(payload)

        async def _send(ws: WebSocket) -> WebSocket | None:
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=1.0)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send(ws) for ws in clients))
        stale = [ws for ws in results if ws is not None]
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


def _parse_byte_range(range_header: str, file_size: int) -> tuple[int, int]:
    """Parse HTTP `Range: bytes=start-end` header."""
    if not range_header.startswith("bytes="):
        raise ValueError("Unsupported range unit")
    spec = range_header[len("bytes=") :].split(",")[0].strip()
    start_s, end_s = spec.split("-", 1)
    if start_s == "":
        length = int(end_s)
        start = max(0, file_size - length)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
    if start < 0 or end < start or start >= file_size:
        raise ValueError("Requested range not satisfiable")
    end = min(end, file_size - 1)
    return start, end
