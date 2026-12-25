"""Request guards shared by Cart Hub and Pit Agent.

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
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:  # starlette and httpx ship with the apps/clients; frc_match_core itself doesn't depend on them
    import httpx
    from starlette.types import ASGIApp, Receive, Scope, Send

LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# ---- Pit/Cart pairing (challenge-response; the shared token never crosses the network) ----
#
# 1. Cart identity: the Pit sends a fresh random challenge to ``GET /api/health?challenge=…`` and the
#    Cart answers with HMAC(token, challenge). A rogue Cart can't answer, and an old answer can't be
#    replayed against a new challenge.
# 2. Pit requests: for each protected call the Pit fetches a nonce from the Cart
#    (``GET /api/pairing/nonce``) and signs HMAC(token, nonce, method, path, query, SHA-256(body)).
#    The Cart checks the signature and burns the nonce, so a captured request can't be replayed,
#    pointed at another endpoint, or have its body swapped. Nonces are stateless (MAC'd by a
#    per-process Cart secret with an expiry), so asking for many of them can't push out live ones.
# 3. Cart responses: the Pit also sends its own fresh challenge (covered by its signature), and the
#    bundle list it syncs from carries HMAC(token, challenge, status, SHA-256(body), headers). A device
#    relaying traffic between Pit and Cart can't alter the manifests or replay an older list (the
#    Cart-issued nonce isn't used here, since a relay chooses which nonce the Pit sees). Files are
#    then checked against the manifest hashes.
PAIRING_NONCE_HEADER = "X-Team118-Pair-Nonce"
PAIRING_CHALLENGE_HEADER = "X-Team118-Pair-Challenge"
PAIRING_SIGNATURE_HEADER = "X-Team118-Pair-Signature"
PAIRING_RESPONSE_HEADER = "X-Team118-Pair-Response"
PAIRING_BODY_SHA256_HEADER = "X-Team118-Pair-Body-Sha256"
_CART_PROOF_CONTEXT = "team118-cart-proof-v2"
_PIT_REQUEST_CONTEXT = "team118-pit-request-v2"
_CART_RESPONSE_CONTEXT = "team118-cart-response-v2"
_HEX_VALUE_RE = re.compile(r"^[0-9a-f]{32,128}$")
EMPTY_BODY_SHA256 = hashlib.sha256(b"").hexdigest()


def _hmac_hex(token: str, message: str) -> str:
    return hmac.new(token.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _digest_equal(provided: str | None, expected: str) -> bool:
    value = (provided or "").strip().lower()
    return bool(expected) and value.isascii() and hmac.compare_digest(value, expected)


def new_pairing_challenge() -> str:
    """A fresh random challenge: 128 bits, hex."""
    return secrets.token_hex(16)


def is_valid_pairing_challenge(value: str | None) -> bool:
    return bool(value) and bool(_HEX_VALUE_RE.match(value or ""))


def is_valid_sha256_hex(value: str | None) -> bool:
    return bool(value) and bool(re.fullmatch(r"[0-9a-f]{64}", value.strip().lower()))


def compute_cart_challenge_proof(pairing_token: str, challenge: str) -> str:
    """The Cart's answer to a Pit challenge; empty when pairing is off or the challenge is malformed."""
    token = (pairing_token or "").strip()
    if not token or not is_valid_pairing_challenge(challenge):
        return ""
    return _hmac_hex(token, f"{_CART_PROOF_CONTEXT}\n{challenge}")


def compute_pit_request_signature(
    pairing_token: str,
    nonce: str,
    method: str,
    path: str,
    query: str = "",
    body_sha256: str = EMPTY_BODY_SHA256,
    challenge: str = "",
) -> str:
    """The Pit's signature over one request: Cart nonce, method, decoded path, raw query, body hash
    and the Pit's own response challenge."""
    token = (pairing_token or "").strip()
    if not token or not is_valid_pairing_challenge(nonce):
        return ""
    message = (
        f"{_PIT_REQUEST_CONTEXT}\n{nonce}\n{method.upper()}\n{path}\n{query}\n{body_sha256}\n{challenge}"
    )
    return _hmac_hex(token, message)


def compute_cart_response_mac(
    pairing_token: str, challenge: str, status_code: int, body: bytes, headers: str = ""
) -> str:
    """The Cart's MAC over a response, bound to the Pit's own challenge, the status, body and headers."""
    token = (pairing_token or "").strip()
    if not token or not is_valid_pairing_challenge(challenge):
        return ""
    body_sha256 = hashlib.sha256(body).hexdigest()
    return _hmac_hex(token, f"{_CART_RESPONSE_CONTEXT}\n{challenge}\n{status_code}\n{body_sha256}\n{headers}")


def verify_cart_response(
    pairing_token: str, challenge: str, status_code: int, body: bytes, headers: str, mac: str | None
) -> bool:
    if not (pairing_token or "").strip():
        return True
    return _digest_equal(mac, compute_cart_response_mac(pairing_token, challenge, status_code, body, headers))


def build_cart_response_signed_headers(
    pending_bundles: str = "",
    pending_files: str = "",
    active_event: str = "",
) -> str:
    """Canonicalize Cart response headers covered by the pairing response MAC."""
    if active_event:
        return f"{pending_bundles}\n{pending_files}\n{active_event}"
    if pending_files:
        return f"{pending_bundles}\n{pending_files}"
    return pending_bundles


class PairingNonceStore:
    """Stateless single-use nonces for Pit request signatures.

    A nonce is ``random || expiry || MAC(cart secret, random || expiry)``, so issuing one stores
    nothing and unauthenticated callers can't crowd out live nonces. Only nonces spent by a valid
    Pit signature are remembered (until they expire), to refuse replays.
    """

    _RAND_LEN = 32
    _EXPIRY_LEN = 16
    _MAC_LEN = 32

    def __init__(
        self,
        ttl_seconds: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
        secret: bytes | None = None,
    ) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._secret = secret or secrets.token_bytes(32)
        self._spent: dict[str, float] = {}

    def _mac(self, value: str) -> str:
        return hmac.new(self._secret, value.encode("ascii"), hashlib.sha256).hexdigest()[: self._MAC_LEN]

    def issue(self) -> str:
        expires_ms = int((self._clock() + self._ttl) * 1000)
        value = f"{secrets.token_hex(self._RAND_LEN // 2)}{expires_ms:0{self._EXPIRY_LEN}x}"
        return value + self._mac(value)

    def _expiry(self, nonce: str) -> float | None:
        """Expiry of a nonce this Cart issued that is still live, else None."""
        head = self._RAND_LEN + self._EXPIRY_LEN
        if len(nonce) != head + self._MAC_LEN or not is_valid_pairing_challenge(nonce):
            return None
        value, mac = nonce[:head], nonce[head:]
        if not hmac.compare_digest(mac, self._mac(value)):
            return None
        expires = int(value[self._RAND_LEN :], 16) / 1000
        return expires if expires > self._clock() else None

    def is_live_unspent(self, nonce: str | None) -> bool:
        """True when ``nonce`` was issued by this Cart, is unexpired, and has not been spent."""
        now = self._clock()
        self._spent = {n: e for n, e in self._spent.items() if e > now}
        if not nonce or self._expiry(nonce) is None:
            return False
        return nonce not in self._spent

    def verify_request(
        self,
        pairing_token: str,
        nonce: str | None,
        signature: str | None,
        method: str,
        path: str,
        query: str = "",
        body_sha256: str = EMPTY_BODY_SHA256,
        challenge: str = "",
    ) -> bool:
        """True when pairing is off, or the signature is valid for a live, unspent nonce (now spent)."""
        if not (pairing_token or "").strip():
            return True
        if not nonce or not signature:
            return False
        expected = compute_pit_request_signature(
            pairing_token, nonce, method, path, query, body_sha256, challenge
        )
        if not _digest_equal(signature, expected):
            return False
        expires = self._expiry(nonce)
        if expires is None:
            return False
        now = self._clock()
        self._spent = {n: e for n, e in self._spent.items() if e > now}
        if nonce in self._spent:
            return False
        self._spent[nonce] = expires
        return True


async def verify_cart_pairing(
    client: httpx.AsyncClient,
    base_url: str,
    pairing_token: str,
    *,
    timeout: float = 2.5,
) -> None:
    """Challenge the Cart to prove it holds the pairing token, without sending the token."""
    token = (pairing_token or "").strip()
    if not token:
        return
    base = base_url.rstrip("/")
    challenge = new_pairing_challenge()
    resp = await client.get(f"{base}/api/health", params={"challenge": challenge}, timeout=timeout)
    resp.raise_for_status()
    actual = str(resp.json().get("pairing_proof") or "").strip().lower()
    expected = compute_cart_challenge_proof(token, challenge)
    if not actual or not actual.isascii() or not hmac.compare_digest(actual, expected):
        raise PermissionError(f"Cart Hub at {base} failed pairing verification.")


async def signed_cart_headers(
    client: httpx.AsyncClient,
    base_url: str,
    pairing_token: str,
    method: str,
    url: str,
    *,
    body_sha256: str = EMPTY_BODY_SHA256,
    params: Any = None,
    timeout: float | None = None,
) -> tuple[dict[str, str], str]:
    """Fetch a fresh Cart nonce and sign a request without buffering its body."""
    token = (pairing_token or "").strip()
    if not token:
        return {}, ""
    req = client.build_request(method, url, params=params)
    nonce_url = f"{base_url.rstrip('/')}/api/pairing/nonce"
    if timeout is not None:
        nonce_resp = await client.get(nonce_url, timeout=timeout)
    else:
        nonce_resp = await client.get(nonce_url)
    nonce_resp.raise_for_status()
    nonce = str(nonce_resp.json().get("nonce") or "")
    challenge = new_pairing_challenge()
    signature = compute_pit_request_signature(
        token,
        nonce,
        method,
        req.url.path,
        req.url.query.decode("latin-1"),
        body_sha256,
        challenge,
    )
    if not signature:
        raise PermissionError("Cart Hub returned an invalid pairing nonce.")
    return (
        {
            PAIRING_NONCE_HEADER: nonce,
            PAIRING_SIGNATURE_HEADER: signature,
            PAIRING_CHALLENGE_HEADER: challenge,
            PAIRING_BODY_SHA256_HEADER: body_sha256,
        },
        challenge,
    )


async def send_signed_cart_request(
    client: httpx.AsyncClient,
    base_url: str,
    pairing_token: str,
    method: str,
    url: str,
    *,
    verify_response: bool = False,
    **kwargs: Any,
) -> httpx.Response:
    """Send one Pit request to the Cart, signed over a fresh Cart nonce (method, path, query, body).

    With ``verify_response`` the Cart's MAC over the response is checked against a challenge the Pit
    generated for this request, so a device relaying traffic can't alter or replay what the Pit receives.
    """
    request = client.build_request(method, url, **kwargs)
    token = (pairing_token or "").strip()
    if not token:
        return await client.send(request)
    nonce_url = f"{base_url.rstrip('/')}/api/pairing/nonce"
    if "timeout" in kwargs:
        nonce_resp = await client.get(nonce_url, timeout=kwargs["timeout"])
    else:
        nonce_resp = await client.get(nonce_url)
    nonce_resp.raise_for_status()
    nonce = str(nonce_resp.json().get("nonce") or "")
    body = request.read()
    body_sha256 = hashlib.sha256(body).hexdigest()
    challenge = new_pairing_challenge()
    signature = compute_pit_request_signature(
        token,
        nonce,
        method,
        request.url.path,
        request.url.query.decode("latin-1"),
        body_sha256,
        challenge,
    )
    if not signature:
        raise PermissionError("Cart Hub returned an invalid pairing nonce.")
    request.headers[PAIRING_NONCE_HEADER] = nonce
    request.headers[PAIRING_SIGNATURE_HEADER] = signature
    request.headers[PAIRING_CHALLENGE_HEADER] = challenge
    request.headers[PAIRING_BODY_SHA256_HEADER] = body_sha256
    response = await client.send(request)
    if verify_response and response.status_code < 400:
        ok = verify_cart_response(
            token,
            challenge,
            response.status_code,
            response.content,
            build_cart_response_signed_headers(
                response.headers.get("X-Cart-Transcode-Pending-Bundles", ""),
                response.headers.get("X-Cart-Transcode-Pending-Files", ""),
                response.headers.get("X-Cart-Active-Event", ""),
            ),
            response.headers.get(PAIRING_RESPONSE_HEADER),
        )
        if not ok:
            raise PermissionError(f"Cart Hub at {base_url} sent a response that failed pairing verification.")
    return response


class _BodyDigest:
    def __init__(self) -> None:
        self._hash = hashlib.sha256()
        self.complete = False

    def update(self, chunk: bytes, more_body: bool) -> None:
        self._hash.update(chunk)
        if not more_body:
            self.complete = True

    def hexdigest(self) -> str:
        return self._hash.hexdigest()


class PairingBodyDigestMiddleware:
    """Hashes the body of signed Pit requests as the app reads it (no buffering).

    ``request.scope[SCOPE_KEY]`` then holds the running digest; once the body has been read in
    full, it is the SHA-256 the Pit signed.
    """

    SCOPE_KEY = "team118.pairing_body_digest"
    _SIGNATURE_HEADER = PAIRING_SIGNATURE_HEADER.lower().encode("latin-1")

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not any(k == self._SIGNATURE_HEADER for k, _ in scope["headers"]):
            await self.app(scope, receive, send)
            return
        digest = _BodyDigest()
        scope[self.SCOPE_KEY] = digest

        async def hashing_receive() -> Any:
            message = await receive()
            if message["type"] == "http.request" and not digest.complete:
                digest.update(message.get("body", b""), message.get("more_body", False))
            return message

        await self.app(scope, hashing_receive, send)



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
