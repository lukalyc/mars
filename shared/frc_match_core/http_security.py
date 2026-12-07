"""Request guards shared by Cart Hub and Pit Agent (issue #2: H2, H4).

Neither service has user accounts, so these guards stop the two ways a web page can reach them:

* **Cross-site requests**: a page on another origin POSTing (forms need no CORS) or opening a
  WebSocket. State-changing requests and WebSockets whose ``Origin`` doesn't match the ``Host``
  they were sent to are rejected.
* **DNS rebinding**: an attacker domain re-pointed at the Cart/Pit IP. Only IP literals,
  single-label names, ``*.local`` (mDNS) and explicitly allowed host names are accepted in
  the ``Host`` header.

Non-browser clients (Pit PC sync, DS pusher, debrief tablets) send no ``Origin`` and are unaffected.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:  # starlette ships with the FastAPI apps; frc_match_core itself doesn't depend on it
    from starlette.types import ASGIApp, Receive, Scope, Send

LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# ---- Pit/Cart pairing (challenge-response; the shared token never crosses the network) ----
#
# 1. Cart identity: the Pit sends a fresh random challenge to ``GET /api/health?challenge=…`` and the
#    Cart answers with HMAC(token, challenge). A rogue Cart can't answer, and an old answer can't be
#    replayed against a new challenge.
# 2. Pit requests: for each protected call the Pit fetches a single-use nonce from the Cart
#    (``GET /api/pairing/nonce``) and signs HMAC(token, nonce + method + path). The Cart checks the
#    signature and burns the nonce, so a captured request can't be replayed or pointed at another
#    endpoint.
PAIRING_NONCE_HEADER = "X-Team118-Pair-Nonce"
PAIRING_SIGNATURE_HEADER = "X-Team118-Pair-Signature"
_CART_PROOF_CONTEXT = "team118-cart-proof-v2"
_PIT_REQUEST_CONTEXT = "team118-pit-request-v2"
_HEX_VALUE_RE = re.compile(r"^[0-9a-f]{32,128}$")


def _hmac_hex(token: str, message: str) -> str:
    return hmac.new(token.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def new_pairing_challenge() -> str:
    """A fresh random challenge (or nonce): 128 bits, hex."""
    return secrets.token_hex(16)


def is_valid_pairing_challenge(value: str | None) -> bool:
    return bool(value) and bool(_HEX_VALUE_RE.match(value or ""))


def compute_cart_challenge_proof(pairing_token: str, challenge: str) -> str:
    """The Cart's answer to a Pit challenge; empty when pairing is off or the challenge is malformed."""
    token = (pairing_token or "").strip()
    if not token or not is_valid_pairing_challenge(challenge):
        return ""
    return _hmac_hex(token, f"{_CART_PROOF_CONTEXT}\n{challenge}")


def compute_pit_request_signature(pairing_token: str, nonce: str, method: str, path: str) -> str:
    """The Pit's signature over one request, bound to a Cart-issued nonce, the method and the path."""
    token = (pairing_token or "").strip()
    if not token or not is_valid_pairing_challenge(nonce):
        return ""
    return _hmac_hex(token, f"{_PIT_REQUEST_CONTEXT}\n{nonce}\n{method.upper()}\n{path}")


class PairingNonceStore:
    """Single-use nonces the Cart hands out for Pit request signatures (bounded, short-lived)."""

    def __init__(
        self,
        ttl_seconds: float = 120.0,
        max_size: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max_size = max_size
        self._clock = clock
        self._nonces: OrderedDict[str, float] = OrderedDict()

    def _prune(self) -> None:
        now = self._clock()
        while self._nonces:
            nonce, expires = next(iter(self._nonces.items()))
            if expires > now and len(self._nonces) <= self._max_size:
                break
            self._nonces.pop(nonce)

    def issue(self) -> str:
        nonce = new_pairing_challenge()
        self._nonces[nonce] = self._clock() + self._ttl
        self._prune()
        return nonce

    def verify_request(
        self, pairing_token: str, nonce: str | None, signature: str | None, method: str, path: str
    ) -> bool:
        """True when pairing is off, or the signature is valid for a live nonce (which is then burned)."""
        if not (pairing_token or "").strip():
            return True
        if not nonce or not signature:
            return False
        expected = compute_pit_request_signature(pairing_token, nonce, method, path)
        provided = signature.strip().lower()
        if not expected or not provided.isascii() or not hmac.compare_digest(provided, expected):
            return False
        self._prune()
        expires = self._nonces.pop(nonce, None)
        return expires is not None and expires > self._clock()


def split_host(hostport: str) -> str:
    """Return the lower-cased host part of a ``Host``/netloc value (handles ``[::1]:8080``)."""
    value = (hostport or "").strip().lower()
    if value.startswith("["):
        return value[1 : value.find("]")] if "]" in value else value.strip("[]")
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def is_loopback_host(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        addr = ipaddress.ip_address(host)
        if addr.is_loopback:
            return True
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            return addr.ipv4_mapped.is_loopback
        return False
    except ValueError:
        return False


def host_header_allowed(host: str, extra_hosts: Iterable[str] = ()) -> bool:
    """Accept IPs, single-label names, mDNS ``.local`` names and configured names; reject other domains."""
    if not host:
        return False
    if is_ip_literal(host) or host in LOOPBACK_NAMES:
        return True
    if "." not in host or host.endswith(".local"):
        return True
    return host in {h.strip().lower() for h in extra_hosts if h.strip()}


def origin_allowed(origin: str, request_host: str) -> bool:
    """Allow same-origin requests, or loopback pages talking to a loopback service (Vite dev proxy)."""
    if not origin or origin == "null":
        return False
    origin_netloc = urlsplit(origin).netloc.lower()
    if origin_netloc and origin_netloc == (request_host or "").strip().lower():
        return True
    return is_loopback_host(split_host(origin_netloc)) and is_loopback_host(split_host(request_host))


def is_loopback_client(client_host: str | None, extra_ips: Iterable[str] = ()) -> bool:
    """True if the TCP peer is this machine (the kiosk) or an explicitly allowed control IP."""
    if not client_host:
        return False
    normalized_client = client_host.strip().lower()
    if is_loopback_host(normalized_client):
        return True
    allowed = {ip.strip().lower() for ip in extra_ips if ip.strip()}
    if normalized_client in allowed:
        return True
    try:
        addr = ipaddress.ip_address(normalized_client)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped) in allowed
    except ValueError:
        pass
    return False


class RequestGuardMiddleware:
    """Pure-ASGI middleware applying the Host and Origin checks to HTTP and WebSocket scopes."""

    def __init__(self, app: ASGIApp, *, allowed_hosts: Iterable[str] = ()) -> None:
        self.app = app
        self.allowed_hosts = tuple(allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host_header = headers.get("host", "")
        reason: str | None = None

        if not host_header_allowed(split_host(host_header), self.allowed_hosts):
            reason = "Host not allowed"
        else:
            origin = headers.get("origin")
            unsafe = scope["type"] == "websocket" or scope.get("method", "GET").upper() not in SAFE_METHODS
            if unsafe and origin is not None and not origin_allowed(origin, host_header):
                reason = "Cross-origin request blocked"
            elif unsafe and origin is None and headers.get("sec-fetch-site") == "cross-site":
                reason = "Cross-site request blocked"

        if reason is None:
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"detail": reason}).encode()
        start: dict[str, Any] = {
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        }
        await send(start)
        await send({"type": "http.response.body", "body": body})
