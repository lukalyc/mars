"""Regression tests guarding backend and Firefox/frontend performance optimizations."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from cart_hub.config import CartConfig
from cart_hub.state import CartRuntimeState
from frc_match_core import BundleStore, MatchManifest, TransferLedger
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_transfer_ledger_reuses_persistent_connection(tmp_path: Path) -> None:
    """TransferLedger must reuse one persistent sqlite3 connection across queries."""
    db_path = tmp_path / "ledger.db"
    connect_calls = 0
    real_connect = sqlite3.connect

    def counting_connect(*args, **kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return real_connect(*args, **kwargs)

    async def run() -> None:
        ledger = TransferLedger(db_path)
        with patch("frc_match_core.ledger.sqlite3.connect", side_effect=counting_connect):
            await ledger.init()
            for i in range(10):
                await ledger.is_ingested("roborio:10.1.18.2", f"log_{i}.wpilog", 100 + i)
                await ledger.mark_ingested(
                    source_id="roborio:10.1.18.2",
                    original_name=f"log_{i}.wpilog",
                    size_bytes=100 + i,
                    mtime_epoch=1700000000.0,
                    sha256="abc",
                    bundle_id="2026_TXMAN_Q1",
                    relative_path=f"robot/log_{i}.wpilog",
                )
                await ledger.is_synced("2026_TXMAN_Q1", f"robot/log_{i}.wpilog", "shuttle_ssd", "abc")
            await ledger.close()

    asyncio.run(run())
    assert connect_calls == 1


def test_bundle_store_caches_unchanged_manifests(tmp_path: Path) -> None:
    """BundleStore.list_bundles() must reuse cached manifests when mtime/size are unchanged."""
    store = BundleStore(tmp_path / "archive")
    bdir, _ = store.ensure_bundle(
        event_code="TXMAN",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
    )
    first = store.list_bundles()
    assert len(first) == 1

    with patch.object(MatchManifest, "model_validate", side_effect=AssertionError("unexpected re-parse")):
        second = store.list_bundles()
    assert len(second) == 1
    assert second[0].bundle_id == first[0].bundle_id
    assert (bdir / "manifest.json").is_file()


def test_ws_broadcasts_suppress_unchanged_snapshots(tmp_path: Path) -> None:
    """CartRuntimeState.notify() and PitAgentController.broadcast_status() must diff-gate idle ticks."""

    async def run() -> None:
        cart_cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False)
        cart_store = BundleStore(Path(cart_cfg.archive_dir))
        cart_ledger = TransferLedger(Path(cart_cfg.data_dir) / "ledger.db")
        await cart_ledger.init()
        cart_state = CartRuntimeState(cart_cfg, cart_store, cart_ledger)
        cart_sent: list[dict] = []

        async def capture_cart(payload: dict) -> None:
            cart_sent.append(payload)

        cart_state.set_broadcast_callback(capture_cart)
        await cart_state.notify(force=True)
        await cart_state.notify(force=True)
        assert len(cart_sent) == 1
        cart_state.roborio_state.detail = "Scanning /U/logs..."
        await cart_state.notify(force=True)
        assert len(cart_sent) == 2
        await cart_ledger.close()

        pit_cfg = PitConfig(
            archive_root=str(tmp_path / "pit_archive"),
            data_dir=str(tmp_path / "pit_data"),
            enable_mdns=False,
            rclone_enabled=False,
            scan_system_drives=False,
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.ledger.init()
        pit_sent: list[dict] = []

        async def capture_pit(payload: dict) -> None:
            pit_sent.append(payload)

        pit_ctrl.ws_hub.broadcast = capture_pit  # type: ignore[method-assign]
        await pit_ctrl.broadcast_status()
        await pit_ctrl.broadcast_status()
        assert len(pit_sent) == 1
        pit_ctrl.status.cart_connected = True
        await pit_ctrl.broadcast_status()
        assert len(pit_sent) == 2
        await pit_ctrl.ledger.close()

    asyncio.run(run())


def test_cart_discovery_fast_path_skips_unreachable_timeout(tmp_path: Path) -> None:
    """CartDiscoveryWatcher.poll_once() must not wait 2s on 10.1.18.250 when primary URL is up."""
    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        cart_hub_url="http://127.0.0.1:8080",
        enable_mdns=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    ctrl = PitAgentController(pit_cfg)

    async def fake_probe(_client: httpx.AsyncClient, url: str) -> bool:
        if "127.0.0.1" in url:
            return True
        await asyncio.sleep(2.0)
        return False

    async def fake_sync(_url: str, **_kwargs) -> int:
        return 0

    async def run() -> float:
        t0 = time.monotonic()
        with (
            patch.object(ctrl.cart_discovery, "_probe_url", side_effect=fake_probe),
            patch.object(ctrl.sync_engine, "sync_from_cart_http", side_effect=fake_sync),
        ):
            await ctrl.cart_discovery.poll_once()
        return time.monotonic() - t0

    elapsed = asyncio.run(run())
    assert elapsed < 0.5


@pytest.mark.parametrize(
    "css_rel",
    [
        "cart-hub/frontend/src/index.css",
        "pit-agent/dashboard/src/index.css",
    ],
)
def test_css_avoids_firefox_compositor_traps(css_rel: str) -> None:
    """index.css must not use backdrop-filter blur cascades or permanent will-change on .hig-pressable."""
    text = (REPO_ROOT / css_rel).read_text(encoding="utf-8")
    assert "backdrop-filter: blur" not in text
    pressable_block = text.split(".hig-pressable {", 1)[1].split("}", 1)[0]
    assert "will-change" not in pressable_block


@pytest.mark.parametrize(
    "sky_rel",
    [
        "cart-hub/frontend/src/sky.ts",
        "pit-agent/dashboard/src/sky.ts",
    ],
)
def test_sky_renders_events_on_opaque_canvas_without_dom_spawning(sky_rel: str) -> None:
    """sky.ts must use alpha:false canvas and render sky events without DOM createElement('span')."""
    text = (REPO_ROOT / sky_rel).read_text(encoding="utf-8")
    assert 'alpha: false' in text
    assert 'createElement("span")' not in text


def test_get_installed_version_prefers_source_pyproject_over_stale_metadata(tmp_path: Path) -> None:
    """Source checkouts must report shared/pyproject.toml version even if editable metadata is stale."""
    import tomllib

    from frc_match_core.updater import get_installed_version

    expected = tomllib.loads((REPO_ROOT / "shared" / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    with patch("frc_match_core.updater.importlib.metadata.version", return_value="1.1.0"):
        assert get_installed_version(tmp_path / "nonexistent") == expected
