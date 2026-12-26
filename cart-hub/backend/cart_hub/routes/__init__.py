"""Shared auth dependency bundle for Cart Hub FastAPI route modules."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from frc_match_core.http_security import PairingNonceStore


@dataclass(slots=True)
class CartAuthDeps:
    """Auth dependency lists and inline guard callables passed to route builders."""

    kiosk_only: list[Any]
    paired_pit_only: list[Any]
    paired_client_only: list[Any]
    pairing_preflight_only: list[Any]
    kiosk_or_paired_pit: list[Any]
    require_kiosk: Callable[[Request], None]
    require_paired_pit: Callable[[Request], Awaitable[None]]
    require_paired_client: Callable[[Request], Awaitable[None]]
    require_kiosk_or_paired_pit: Callable[[Request], Awaitable[None]]
    require_paired_client_after_body: Callable[[Request], Awaitable[None]]
    pairing_nonces: PairingNonceStore
