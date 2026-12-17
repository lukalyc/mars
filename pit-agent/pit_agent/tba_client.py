"""The Blue Alliance (TBA) API v3 schedule poller and offline cache for Pit Agent."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from frc_match_core import (
    BundleStore,
    EventScheduleSnapshot,
    TbaEventSummary,
    atomic_write_json,
    select_active_event_from_tba,
    tba_event_to_summary,
    tba_match_to_scheduled,
)
from frc_match_core.models import utc_now

from .config import PitConfig, save_pit_config
from .sync_engine import PitLiveStatus

logger = logging.getLogger(__name__)

TBA_BASE_URL = "https://www.thebluealliance.com/api/v3"


class TbaScheduleWorker:
    """Fetches Team 118's season events and active event match schedule from TBA."""

    def __init__(
        self,
        config: PitConfig,
        store: BundleStore,
        status: PitLiveStatus,
        *,
        config_path: Path | None = None,
        http_client: httpx.AsyncClient | None = None,
        on_status_change: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.store = store
        self.status = status
        self._http_client = http_client
        self._on_status_change = on_status_change
        self._stop_event = asyncio.Event()
        self._etags: dict[str, str] = {}
        self._schedule_path = Path(config.data_dir) / "tba_schedule.json"
        self.snapshot: EventScheduleSnapshot = self._load_cached_snapshot()
        self._apply_to_status()

    def _load_cached_snapshot(self) -> EventScheduleSnapshot:
        if self._schedule_path.is_file():
            try:
                raw = json.loads(self._schedule_path.read_text(encoding="utf-8"))
                snap = EventScheduleSnapshot.model_validate(raw)
                snap.tba_configured = bool(self.config.tba_api_key.strip())
                return snap
            except Exception:
                pass
        return EventScheduleSnapshot(
            team_number=self.config.team_number,
            season_year=self.config.active_event_year or datetime.now(timezone.utc).year,
            active_event_code=(self.config.active_event_code or "TEST"),
            active_event_source="manual" if self.config.active_event_code else "default",
            tba_configured=bool(self.config.tba_api_key.strip()),
        )

    def _save_snapshot(self) -> None:
        self._schedule_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._schedule_path, self.snapshot.model_dump(mode="json"))

    def _apply_to_status(self) -> None:
        self.status.active_event_code = self.snapshot.active_event_code
        self.status.active_event_name = self.snapshot.active_event_name
        self.status.tba_configured = bool(self.config.tba_api_key.strip())
        self.status.tba_fetched_at = self.snapshot.fetched_at
        self.status.tba_match_count = len(self.snapshot.matches)
        self.status.tba_last_error = self.snapshot.last_error

    def get_snapshot(self) -> EventScheduleSnapshot:
        self.snapshot.tba_configured = bool(self.config.tba_api_key.strip())
        return self.snapshot

    async def set_active_event(
        self,
        event_code: str | None,
        *,
        season_year: int | None = None,
        mode: str = "manual",
    ) -> EventScheduleSnapshot:
        if mode == "auto" or event_code is None:
            self.config.active_event_code = None
            self.config.active_event_year = season_year
        else:
            clean = event_code.strip().upper()
            self.config.active_event_code = clean
            if season_year is not None:
                self.config.active_event_year = season_year

        if self.config_path is not None:
            save_pit_config(self.config_path, self.config)

        await self.refresh_once()
        return self.snapshot

    async def _fetch_json(self, client: httpx.AsyncClient, path: str) -> Any | None:
        api_key = self.config.tba_api_key.strip()
        if not api_key:
            return None
        headers: dict[str, str] = {"X-TBA-Auth-Key": api_key}
        if path in self._etags:
            headers["If-None-Match"] = self._etags[path]
        base_url = (self.config.tba_base_url or TBA_BASE_URL).rstrip("/")
        resp = await client.get(f"{base_url}{path}", headers=headers)
        if resp.status_code == 304:
            return None
        resp.raise_for_status()
        etag = resp.headers.get("ETag")
        if etag:
            self._etags[path] = etag
        return resp.json()

    async def refresh_once(self, *, today: date | None = None) -> EventScheduleSnapshot:
        now = utc_now()
        today_d = today or datetime.now().date()
        year = self.config.active_event_year or today_d.year
        api_key = self.config.tba_api_key.strip()

        events = list(self.snapshot.events)
        matches = list(self.snapshot.matches)
        last_error: str | None = None

        if self.config.tba_enabled and api_key:
            own_client = self._http_client is None
            client = self._http_client or httpx.AsyncClient(timeout=10.0)
            try:
                raw_events = await self._fetch_json(
                    client, f"/team/frc{self.config.team_number}/events/{year}/simple"
                )
                if isinstance(raw_events, list):
                    parsed_events = [
                        e for item in raw_events if (e := tba_event_to_summary(item)) is not None
                    ]
                    parsed_events.sort(key=lambda e: e.start_date)
                    events = parsed_events

                chosen_event = self._resolve_active_event(events, today_d, year)
                if chosen_event is not None and chosen_event.event_key:
                    raw_matches = await self._fetch_json(
                        client,
                        f"/team/frc{self.config.team_number}/event/{chosen_event.event_key}/matches/simple",
                    )
                    if isinstance(raw_matches, list):
                        parsed_matches = [
                            m
                            for item in raw_matches
                            if (m := tba_match_to_scheduled(item, self.config.team_number)) is not None
                        ]
                        order = {"P": 0, "Q": 1, "E": 2}
                        parsed_matches.sort(key=lambda m: (order[m.match_type], m.match_number))
                        matches = parsed_matches
                elif not self.config.active_event_code:
                    matches = []
                self.snapshot.fetched_at = now
            except Exception as exc:
                last_error = str(exc)
                logger.warning("TBA refresh failed: %s", exc)
            finally:
                if own_client:
                    await client.aclose()

        chosen_event = self._resolve_active_event(events, today_d, year)
        if self.config.active_event_code:
            active_code = self.config.active_event_code.strip()
            active_source: Any = "manual"
            ev_match = next(
                (e for e in events if e.event_code.upper() == active_code.upper()), None
            )
            active_key = ev_match.event_key if ev_match else None
            active_name = (
                ev_match.name
                if ev_match
                else ("Practice" if active_code.upper() == "TEST" else active_code)
            )
            if active_code.upper() == "TEST":
                matches = []
        elif chosen_event is not None:
            active_code = chosen_event.event_code
            active_key = chosen_event.event_key
            active_name = chosen_event.name
            active_source = "tba_auto"
        else:
            fms_ev = self._latest_today_fms_event(today_d)
            if fms_ev is not None:
                active_code = fms_ev
                active_key = None
                active_name = fms_ev
                active_source = "fms_auto"
            else:
                active_code = "TEST"
                active_key = None
                active_name = "Practice"
                active_source = "default"
                matches = []

        self.snapshot = EventScheduleSnapshot(
            team_number=self.config.team_number,
            season_year=year,
            active_event_code=active_code,
            active_event_key=active_key,
            active_event_name=active_name,
            active_event_source=active_source,
            events=events,
            matches=matches,
            fetched_at=self.snapshot.fetched_at,
            pushed_to_cart_at=self.snapshot.pushed_to_cart_at,
            tba_configured=bool(api_key),
            last_error=last_error,
        )
        self._save_snapshot()
        self._apply_to_status()
        if self._on_status_change is not None:
            await self._on_status_change()
        return self.snapshot

    def _resolve_active_event(
        self,
        events: list[TbaEventSummary],
        today_d: date,
        year: int,
    ) -> TbaEventSummary | None:
        if self.config.active_event_code:
            code = self.config.active_event_code.strip().upper()
            return next(
                (e for e in events if e.event_code.upper() == code and e.year == year), None
            ) or next((e for e in events if e.event_code.upper() == code), None)
        return select_active_event_from_tba(events, today_d)

    def _latest_today_fms_event(self, today_d: date) -> str | None:
        for m in self.store.list_bundles():
            if m.bundle_kind == "match" and m.event_code != "UNMATCHED":
                if m.updated_at.date() == today_d:
                    return m.event_code
        return None

    async def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.refresh_once()
            except Exception as exc:
                logger.exception("TbaScheduleWorker iteration failed: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=max(10.0, self.config.tba_poll_interval_seconds),
                )
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
