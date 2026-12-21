"""Regression tests for path traversal defenses.

Untrusted names (event codes, Limelight recording names, Cart manifests synced over the network)
must never resolve outside the bundle archive.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from frc_match_core import BundleFileEntry, BundleStore, MatchManifest
from frc_match_core.models import utc_now
from frc_match_core.storage import UnsafePathError, safe_join, safe_path_segment, validate_event_code
from pit_agent.app import PitAgentController
from pit_agent.config import PitConfig


@pytest.mark.parametrize(
    "rel",
    ["../escape.txt", "robot/../../escape.txt", "..\\..\\escape.txt", "/etc/passwd", "C:/Windows/x", "a/./b", ""],
)
def test_safe_join_rejects_escaping_paths(tmp_path: Path, rel: str) -> None:
    with pytest.raises(UnsafePathError):
        safe_join(tmp_path, rel)


def test_safe_join_allows_nested_bundle_files(tmp_path: Path) -> None:
    assert safe_join(tmp_path, "limelight/front/rec_0042.avi") == tmp_path / "limelight" / "front" / "rec_0042.avi"
    assert safe_join(tmp_path, "robot\\FRC_2026.wpilog") == tmp_path / "robot" / "FRC_2026.wpilog"


@pytest.mark.parametrize(
    "name",
    ["..", ".", ".. ", "foo.", "foo ", "CON", "nul.txt", "COM1", "LPT9.mp4", "a/b", "a\\b", "clip.mp4:stream", "x\x00y", "  "],
)
def test_safe_path_segment_rejects_unsafe_names(name: str) -> None:
    with pytest.raises(UnsafePathError):
        safe_path_segment(name)


@pytest.mark.parametrize("code", ["X/../../ESCAPED", "TX HOU", "", "TXHOU\\..", "A" * 25])
def test_event_codes_must_be_alphanumeric(code: str) -> None:
    with pytest.raises(UnsafePathError):
        validate_event_code(code)


def test_ensure_bundle_cannot_escape_archive(tmp_path: Path) -> None:
    store = BundleStore(tmp_path / "archive")
    with pytest.raises(UnsafePathError):
        store.ensure_bundle(
            event_code="X/../../ESCAPED", season_year=2026, match_type="Q", match_number=1, display_name="Q1"
        )
    with pytest.raises(UnsafePathError):
        store.ensure_bundle(
            event_code="TXHOU",
            season_year=2026,
            match_type="Q",
            match_number=1,
            display_name="Q1",
            event_dir="..",
            match_dir="..",
        )
    assert not (tmp_path / "ESCAPED").exists()


@pytest.mark.asyncio
async def test_cart_api_rejects_traversal_event_codes_and_limelight_names(tmp_path: Path) -> None:
    cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, scan_system_drives=False)
    app = create_cart_app(cfg, start_workers=False)
    await app.state.controller.initialize()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as api:
        resp = await api.post("/api/session/match", json={"match_label": "Q1", "event_code": "X/../../ESCAPED"})
        assert resp.status_code == 422
        resp = await api.put(
            "/api/config", json={"limelights": [{"name": "../../evil", "host": "10.1.18.11", "port": 5801}]}
        )
        assert resp.status_code == 422
        resp = await api.put("/api/config", json={"default_event_code": "..\\..\\x"})
        assert resp.status_code == 422
    assert not (tmp_path / "ESCAPED").exists()


@pytest.mark.asyncio
async def test_pit_ignores_malicious_cart_manifest_paths(tmp_path: Path) -> None:
    """A fake Cart (e.g. spoofed via mDNS) must not be able to write outside the Pit archive."""
    payload = b"pwned"
    import hashlib

    sha = hashlib.sha256(payload).hexdigest()

    def entry(rel: str) -> BundleFileEntry:
        return BundleFileEntry(
            relative_path=rel,
            category="robot_log",
            source_device="evil",
            original_filename="x.wpilog",
            size_bytes=len(payload),
            sha256=sha,
            ingested_at=utc_now(),
        )

    manifests = [
        MatchManifest(
            bundle_id="evil_traversal_dir",
            event_code="TXHOU",
            season_year=2026,
            display_name="Q1",
            event_dir="..",
            match_dir="..",
            files=[entry("robot/a.wpilog")],
        ),
        MatchManifest(
            bundle_id="2026_TXHOU_Q1",
            event_code="TXHOU",
            season_year=2026,
            match_type="Q",
            match_number=1,
            display_name="Q1",
            event_dir="2026_TXHOU",
            match_dir="Q1",
            files=[entry("../../../escaped.wpilog"), entry("robot/ok.wpilog")],
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/bundles":
            return httpx.Response(200, json=[m.model_dump(mode="json") for m in manifests])
        if "/files/" in request.url.path:
            return httpx.Response(200, content=payload)
        return httpx.Response(200, json={})

    cfg = PitConfig(
        archive_root=str(tmp_path / "pit" / "archive"),
        data_dir=str(tmp_path / "pit" / "data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    ctrl = PitAgentController(cfg)
    await ctrl.initialize()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pulled = await ctrl.sync_engine.sync_from_cart_http("http://evil-cart", http_client=client)

    assert pulled == 1  # only robot/ok.wpilog
    assert (tmp_path / "pit" / "archive" / "2026_TXHOU" / "Q1" / "robot" / "ok.wpilog").read_bytes() == payload
    assert not any(p.name == "escaped.wpilog" for p in tmp_path.rglob("*"))
    assert not (tmp_path / "pit" / "manifest.json").exists()


@pytest.mark.asyncio
async def test_cart_download_blocks_manifest_and_part_files(tmp_path: Path) -> None:
    """download_bundle_file must only serve files recorded in manifest.files (never manifest.json or .part)."""
    import hashlib

    cfg = CartConfig(data_dir=str(tmp_path / "cart_data"), enable_mdns=False, scan_system_drives=False)
    app = create_cart_app(cfg, start_workers=False)
    ctrl = app.state.controller
    await ctrl.initialize()

    bdir, _ = ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
    )
    ok_dir = bdir / "robot"
    ok_dir.mkdir(parents=True, exist_ok=True)
    ok_bytes = b"valid-wpilog"
    (ok_dir / "ok.wpilog").write_bytes(ok_bytes)
    (bdir / ".hidden.part").write_bytes(b"partial-temp")
    (bdir / "unlisted.txt").write_bytes(b"not-in-manifest")
    ctrl.store.record_file(
        bdir,
        BundleFileEntry(
            relative_path="robot/ok.wpilog",
            category="robot_log",
            source_device="roborio",
            original_filename="ok.wpilog",
            size_bytes=len(ok_bytes),
            sha256=hashlib.sha256(ok_bytes).hexdigest(),
            ingested_at=utc_now(),
        ),
    )

    bundle_id = ctrl.store.list_bundles()[0].bundle_id
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1",
    ) as api:
        assert (await api.get(f"/api/bundles/{bundle_id}/files/robot/ok.wpilog")).status_code == 200
        assert (await api.get(f"/api/bundles/{bundle_id}/files/manifest.json")).status_code == 404
        assert (await api.get(f"/api/bundles/{bundle_id}/files/.hidden.part")).status_code == 404
        assert (await api.get(f"/api/bundles/{bundle_id}/files/unlisted.txt")).status_code == 404


@pytest.mark.asyncio
async def test_media_push_and_debrief_video_reject_traversal_and_reserved_names(tmp_path: Path) -> None:
    from debrief_agent.app import DebriefAgentController
    from debrief_agent.app import create_app as create_debrief_app
    from debrief_agent.config import DebriefConfig

    cart_app = create_cart_app(
        CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            limelights=[],
            enable_mdns=False,
            scan_system_drives=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        ),
        start_workers=False,
    )
    await cart_app.state.controller.initialize()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("10.1.18.200", 50001)),
        base_url="http://10.1.18.250:8080",
    ) as remote_api:
        for bad_name in ("CON.mp4", "nul.mp4", "clip.mp4:stream"):
            resp = await remote_api.post(
                "/api/media/push",
                files={"file": (bad_name, b"fake-video", "video/mp4")},
            )
            assert resp.status_code == 400, (bad_name, resp.status_code)

        # Send a raw multipart body with a literal NUL byte (httpx encodes \x00 as %00 in files=).
        boundary = "----mars-nul-test"
        raw_body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="bad\x00name.mp4"\r\n'
            "Content-Type: video/mp4\r\n\r\n"
            "fake-video\r\n"
            f"--{boundary}--\r\n"
        ).encode("latin1")
        nul_resp = await remote_api.post(
            "/api/media/push",
            content=raw_body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        assert nul_resp.status_code == 400, ("literal-nul", nul_resp.status_code)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app, client=("127.0.0.1", 50001)),
        base_url="http://10.1.18.250:8080",
    ) as kiosk_api:
        # Traversal event codes must be rejected with 400/422 on kiosk staging assign
        bad_stage = await kiosk_api.post(
            "/api/staging/assign",
            json={
                "relative_paths": ["video/missing.mp4"],
                "target_mode": "match",
                "match_label": "Q1",
                "event_code": "../EVIL",
            },
        )
        assert bad_stage.status_code in (400, 422), ("../EVIL", bad_stage.status_code)

        # Reserved event codes on target_mode="match" intentionally fall back to active/default/LOCAL
        # (never creating or returning _UNSORTED, _STAGING, 2026__UNSORTED, or 2026__STAGING).
        for reserved_ev in ("_UNSORTED", "_STAGING"):
            res = await kiosk_api.post(
                "/api/staging/assign",
                json={
                    "relative_paths": ["video/missing.mp4"],
                    "target_mode": "match",
                    "match_label": "Q1",
                    "event_code": reserved_ev,
                },
            )
            assert res.status_code in (200, 400, 422), (reserved_ev, res.status_code)
            if res.status_code == 200:
                payload = res.json()
                assert payload.get("event_code") not in ("_UNSORTED", "_STAGING")
                assert payload.get("event_dir") not in (
                    "_UNSORTED",
                    "_STAGING",
                    "2026__UNSORTED",
                    "2026__STAGING",
                )
        archive_root = tmp_path / "cart_data" / "archive"
        assert not (archive_root / "2026__UNSORTED").exists()
        assert not (archive_root / "2026__STAGING").exists()

    debrief_ctrl = DebriefAgentController(
        DebriefConfig(
            archive_root=str(tmp_path / "debrief_archive"),
            data_dir=str(tmp_path / "debrief_data"),
            auto_open_on_disconnect=False,
            auto_configure_usb_nic=False,
        )
    )
    debrief_app = create_debrief_app(
        debrief_ctrl.config,
        start_workers=False,
        controller=debrief_ctrl,
    )
    debrief_ctrl.store.ensure_bundle(
        event_code="TXHOU",
        season_year=2026,
        match_type="Q",
        match_number=1,
        display_name="Q1",
        event_dir="2026_TXHOU",
        match_dir="Q1",
        bundle_kind="match",
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=debrief_app, client=("127.0.0.1", 50002)),
        base_url="http://127.0.0.1:8095",
    ) as dapi:
        assert (await dapi.get("/api/video/2026_TXHOU_Q1/../../manifest.json")).status_code == 404
        assert (await dapi.get("/api/video/_UNSORTED_Run_1/video/secret.mp4")).status_code == 404
        assert (await dapi.get("/api/video/_STAGING_INBOX/video/secret.mp4")).status_code == 404


