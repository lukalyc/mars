"""Competition chaos, regression, and Windows 11 compatibility tests."""

from __future__ import annotations

import os
import socket
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cart_hub.app import CartHubController
from cart_hub.app import create_app as create_cart_app
from cart_hub.config import CartConfig
from cart_hub.mdns import _local_ipv4_addresses
from cart_hub.workers.media_worker import (
    AndroidAdbAdapter,
    MassStorageAdapter,
    MediaClip,
    MediaDevice,
)
from cart_hub.workers.robot_worker import ProgressCb, RemoteLogFile, RobotLogAdapter
from frc_match_core import (
    LimelightConfig,
    StreamingAtomicWriter,
    compute_file_sha256,
    configure_logging,
    eject_volume,
    list_candidate_volume_roots,
)
from pit_agent.app import PitAgentController
from pit_agent.app import create_app as create_pit_app
from pit_agent.config import PitConfig

from tools.mock_media_drop import create_mock_video, init_mock_shuttle
from tools.mock_roborio_sftp import MockRoboRioServer


class _CableYankRobotAdapter(RobotLogAdapter):
    """Simulates a mid-transfer Ethernet yank on first attempt, then succeeds cleanly."""

    def __init__(self, payload: bytes, filename: str) -> None:
        self.payload = payload
        self.filename = filename
        self.attempts = 0
        self.reachable = True

    async def is_reachable(self, config: CartConfig) -> bool:
        return self.reachable

    async def list_logs(self, config: CartConfig) -> list[RemoteLogFile]:
        return [
            RemoteLogFile(
                filename=self.filename,
                remote_path=f"/U/logs/{self.filename}",
                size_bytes=len(self.payload),
                mtime_epoch=time.time(),
                is_fms=True,
                is_stub=False,
                event_code="TXMAN",
                match_id="Q77",
            )
        ]

    async def download_log(
        self,
        config: CartConfig,
        remote_file: RemoteLogFile,
        dest: Path,
        progress_cb: ProgressCb | None = None,
    ) -> tuple[int, str]:
        self.attempts += 1
        half = len(self.payload) // 2
        with StreamingAtomicWriter(dest, expected_size=len(self.payload)) as writer:
            writer.write(self.payload[:half])
            if self.attempts == 1:
                raise ConnectionResetError("Simulated Ethernet cable yank mid-transfer")
            writer.write(self.payload[half:])
            if progress_cb:
                progress_cb(len(self.payload), len(self.payload), 10.0)
        return writer.bytes_written, writer.sha256


@pytest.mark.asyncio
async def test_sftp_cable_yank_mid_transfer_leaves_no_corrupt_file_and_recovers(
    tmp_path: Path,
) -> None:
    payload = b"WPILOG\x00\x01" + os.urandom(1024 * 1024)
    filename = "FRC_20260329_150000_TXMAN_Q77.wpilog"
    adapter = _CableYankRobotAdapter(payload, filename)
    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        limelights=[],
        scan_system_drives=False,
        enable_mdns=False,
        enable_adb_adapter=False,
        enable_ifuse_adapter=False,
        enable_mass_storage_adapter=False,
    )
    ctrl = CartHubController(cfg, robot_adapter=adapter)
    await ctrl.initialize()
    await ctrl.state.set_active_event("TXMAN", source="pit")
    await ctrl.state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=77)

    # First attempt yanks cable halfway through: per-file error isolation keeps error status without raising
    pulled_first = await ctrl.robot_worker.sync_once()
    assert pulled_first == 0
    assert ctrl.state.roborio_state.status == "error"

    dest_file = cfg.archive_dir / "2026_TXMAN" / "Q77" / "robot" / filename
    assert not dest_file.exists()
    assert not list(dest_file.parent.glob(f".{filename}*.part"))

    # Second attempt succeeds and verifies exact SHA-256
    pulled = await ctrl.robot_worker.sync_once()
    assert pulled == 1
    assert dest_file.is_file()
    assert not list(dest_file.parent.glob(f".{filename}*.part"))
    assert compute_file_sha256(dest_file) == compute_file_sha256(
        _write_temp_bytes(tmp_path / "expected.wpilog", payload)
    )


def _write_temp_bytes(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


@pytest.mark.asyncio
async def test_multi_match_disconnect_resets_safe_to_power_off_and_unplug(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    (rio_logs / "FRC_20260329_143001_TXMAN_Q42.wpilog").write_bytes(b"WPILOG" + os.urandom(80_000))

    media_dir = tmp_path / "media_sd"
    media_dir.mkdir()
    clip1 = create_mock_video(media_dir, filename="VID_Q42.mp4", size_bytes=40_000)
    os.utime(clip1, (time.time(), time.time()))

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            media_watch_dirs=[str(media_dir)],
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()
        await ctrl.state.set_active_event("TXMAN", source="pit")
        await ctrl.state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=42)

        # Match 1 completes -> green safe flags
        assert await ctrl.robot_worker.sync_once() == 1
        assert await ctrl.media_worker.sync_once() == 1
        s1 = await ctrl.state.build_live_status()
        assert s1.robot_safe_to_power_off is True
        assert s1.media_safe_to_unplug is True

        # Disconnect both robot and media -> safe flags MUST clear to idle / False
        await rio_srv.stop()
        clip1.unlink()
        assert await ctrl.robot_worker.sync_once() == 0
        assert await ctrl.media_worker.sync_once() == 0
        s_disc = await ctrl.state.build_live_status()
        assert s_disc.robot_card_status == "idle"
        assert s_disc.robot_safe_to_power_off is False
        assert s_disc.media_card_status == "idle"
        assert s_disc.media_safe_to_unplug is False

        # Reconnect for Match 2 (Q53)
        (rio_logs / "FRC_20260329_164813_TXMAN_Q53.wpilog").write_bytes(b"WPILOG" + os.urandom(90_000))
        clip2 = create_mock_video(media_dir, filename="VID_Q53.mp4", size_bytes=45_000)
        os.utime(clip2, (time.time(), time.time()))

        async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv2:
            ctrl.config.roborio_port = rio_srv2.port
            await ctrl.state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=53)
            assert await ctrl.robot_worker.sync_once() == 1
            assert await ctrl.media_worker.sync_once() == 1
            s2 = await ctrl.state.build_live_status()
            assert s2.session.bundle_id == "2026_TXMAN_Q53"
            assert s2.robot_safe_to_power_off is True
            assert s2.media_safe_to_unplug is True


@pytest.mark.asyncio
async def test_late_field_video_resets_pit_sync_and_syncs_incrementally(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    (rio_logs / "FRC_20260329_143001_TXMAN_Q42.wpilog").write_bytes(b"WPILOG" + os.urandom(80_000))

    media_dir = tmp_path / "media_sd"
    media_dir.mkdir()

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cart_cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            media_watch_dirs=[str(media_dir)],
            shuttle_mount_paths=[],
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
        )
        cart_ctrl = CartHubController(cart_cfg)
        await cart_ctrl.initialize()
        await cart_ctrl.state.set_active_event("TXMAN", source="pit")
        await cart_ctrl.state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=42)
        assert await cart_ctrl.robot_worker.sync_once() == 1

        pit_cfg = PitConfig(
            archive_root=str(tmp_path / "pit_archive"),
            data_dir=str(tmp_path / "pit_data"),
            enable_mdns=False,
            ffmpeg_enabled=False,
            rclone_enabled=False,
            scan_system_drives=False,
        )
        pit_ctrl = PitAgentController(pit_cfg)
        await pit_ctrl.initialize()
        await pit_ctrl.set_active_event("TXMAN")

        cart_app = create_cart_app(cart_cfg, start_workers=False, controller=cart_ctrl)
        transport = httpx.ASGITransport(app=cart_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://cart-hub") as api:
            assert await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=api) == 1
            assert (await cart_ctrl.state.build_live_status()).unsynced_pit_bundles == 0

            # Now late field video arrives for Q42
            clip = create_mock_video(media_dir, filename="VID_LATE_Q42.mp4", size_bytes=50_000)
            os.utime(clip, (time.time(), time.time()))
            assert await cart_ctrl.media_worker.sync_once() == 1

            status_after_video = await cart_ctrl.state.build_live_status()
            assert status_after_video.unsynced_pit_bundles == 1
            q42 = cart_ctrl.store.get_bundle("2026_TXMAN_Q42")
            assert q42 is not None and q42[1].sync_state.pit_pc == "pending"

            # Next Pit sync pulls ONLY the 1 late video file
            assert await pit_ctrl.sync_engine.sync_from_cart_http("http://cart-hub", http_client=api) == 1
            assert (await cart_ctrl.state.build_live_status()).unsynced_pit_bundles == 0


@pytest.mark.asyncio
async def test_newest_fms_log_pulled_first_and_sets_active_session(tmp_path: Path) -> None:
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    now = time.time()

    ancient = rio_logs / "FRC_20260301_100000_OLD_Q1.wpilog"
    older = rio_logs / "FRC_20260329_120000_TXMAN_Q12.wpilog"
    newest = rio_logs / "FRC_20260329_143001_TXMAN_Q42.wpilog"
    for fpath, age_sec in ((ancient, 10 * 86_400), (older, 3600), (newest, 60)):
        fpath.write_bytes(b"WPILOG" + os.urandom(70_000))
        os.utime(fpath, (now - age_sec, now - age_sec))

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            fms_log_max_age_days=3,
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()
        await ctrl.state.set_active_event("TXMAN", source="pit")
        await ctrl.state.set_manual_match(event_code="TXMAN", match_type="Q", match_number=42)

        pulled = await ctrl.robot_worker.sync_once()
        assert pulled == 2  # Q42 + Q12; 10-day-old Q1 skipped
        assert ctrl.state.session.bundle_id == "2026_TXMAN_Q42"
        assert ctrl.store.get_bundle("2026_OLD_Q1") is None
        staged = ctrl.state.list_staged_runs()
        assert len(staged) == 2
        assert {c.suggested_match_label for c in staged} == {"Q42", "Q12"}


@pytest.mark.asyncio
async def test_android_adb_adapter_pull_clip_preserves_pulled_file(tmp_path: Path) -> None:
    adapter = AndroidAdbAdapter()
    payload = b"\x00\x00\x00\x18ftypmp42" + os.urandom(64_000)

    async def fake_run_adb(*args: str) -> tuple[int, str, str]:
        if "pull" in args:
            dest_arg = Path(args[-1])
            dest_arg.parent.mkdir(parents=True, exist_ok=True)
            dest_arg.write_bytes(payload)
            return 0, "1 file pulled", ""
        return 0, "", ""

    adapter._run_adb = fake_run_adb  # type: ignore[method-assign]
    dev = MediaDevice(adapter_name="android_adb", device_id="adb:TEST1234", label="Android Test")
    clip = MediaClip(
        clip_id="adb:TEST1234::/sdcard/FRCMatchVideo/VID_01.mp4",
        adapter_name="android_adb",
        device_id="adb:TEST1234",
        device_label="Android Test",
        filename="VID_01.mp4",
        remote_path="/sdcard/FRCMatchVideo/VID_01.mp4",
        size_bytes=len(payload),
        mtime_epoch=time.time(),
    )
    dest = tmp_path / "bundle" / "video" / "field_TXMAN_Q42.mp4"
    size_written, sha = await adapter.pull_clip(CartConfig(), dev, clip, dest)

    assert size_written == len(payload)
    assert dest.is_file()
    assert compute_file_sha256(dest) == sha
    assert not (dest.parent / f".{dest.name}.part").exists()
    assert not (dest.parent / f".{dest.name}.adb.tmp").exists()


@pytest.mark.asyncio
async def test_shared_volume_discovery_and_shuttle_media_isolation(tmp_path: Path) -> None:
    shuttle_dir = tmp_path / "shuttle_vol"
    init_mock_shuttle(shuttle_dir, team_number=118)

    sd_dir = tmp_path / "gopro_sd"
    dcim = sd_dir / "DCIM" / "100GOPRO"
    dcim.mkdir(parents=True)
    create_mock_video(dcim, filename="GH010042.MP4", size_bytes=32_000)

    roots = list_candidate_volume_roots(
        [str(shuttle_dir), str(sd_dir), str(shuttle_dir)],
        scan_system_drives=False,
    )
    assert roots == [shuttle_dir, sd_dir]

    cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        media_watch_dirs=[str(shuttle_dir), str(sd_dir)],
        shuttle_mount_paths=[str(shuttle_dir)],
        scan_system_drives=False,
        enable_mdns=False,
    )
    ctrl = CartHubController(cfg)
    await ctrl.initialize()

    assert ctrl.shuttle_worker.find_shuttle_mount() == shuttle_dir

    mass = MassStorageAdapter()
    detected = await mass.detect_devices(cfg)
    assert len(detected) == 1
    assert detected[0].root_path == sd_dir

    ok, detail = eject_volume(shuttle_dir)
    assert ok is True
    assert detail


@pytest.mark.asyncio
async def test_single_nic_mdns_advertises_team_subnet_and_pit_tries_reachable_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_addrinfo = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.10.20", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.1.18.250", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.168.50.10", 0)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: fake_addrinfo)
    # Single-NIC default keeps 10.1.18.250 and filters loopback/link-local
    ips_default = [socket.inet_ntoa(b) for b in _local_ipv4_addresses()]
    assert ips_default == ["10.1.18.250", "192.168.50.10"]

    # Explicit exclusion still works if configured
    ips_filtered = [
        socket.inet_ntoa(b)
        for b in _local_ipv4_addresses(
            exclude_ips={"10.1.18.250"},
            exclude_prefixes=("127.", "169.254.", "10.1.18."),
        )
    ]
    assert ips_filtered == ["192.168.50.10"]

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_ctrl = PitAgentController(pit_cfg)
    await pit_ctrl.initialize()

    tried_urls: list[str] = []

    async def fake_sync(url: str) -> int:
        tried_urls.append(url)
        if "10.1.18.250" in url:
            raise OSError("Unreachable interface")
        return 1

    pit_ctrl.sync_engine.sync_from_cart_http = fake_sync  # type: ignore[method-assign]

    class _FakeAioZc:
        async def async_get_service_info(self, *args: object, **kwargs: object) -> object:
            return SimpleNamespace(
                addresses=[
                    socket.inet_aton("10.1.18.250"),
                    socket.inet_aton("192.168.50.10"),
                ],
                port=8080,
            )

    pit_ctrl.cart_discovery._aiozc = _FakeAioZc()  # type: ignore[assignment]
    await pit_ctrl.cart_discovery._handle_change(
        None,  # type: ignore[arg-type]
        "_frc-carthub._tcp.local.",
        "Team118-CartHub._frc-carthub._tcp.local.",
        1,  # ServiceStateChange.Added
    )
    assert tried_urls == ["http://10.1.18.250:8080", "http://192.168.50.10:8080"]


@pytest.mark.asyncio
async def test_diagnostics_bundle_endpoints(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    cart_log = configure_logging("cart-hub", log_dir)
    pit_log = configure_logging("pit-agent", log_dir)
    assert cart_log and pit_log

    cart_cfg = CartConfig(
        data_dir=str(tmp_path / "cart_data"),
        log_dir=str(log_dir),
        roborio_password="secret-not-leaked",
        limelights=[LimelightConfig(name="ll-front", host="127.0.0.1", port=59999)],
        scan_system_drives=False,
        enable_mdns=False,
    )
    cart_app = create_cart_app(cart_cfg, start_workers=False)
    await cart_app.state.controller.initialize()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cart_app), base_url="http://cart"
    ) as client:
        resp = await client.get("/api/diagnostics/bundle")
        assert resp.status_code == 200
        body = resp.json()
        assert body["service"] == "cart-hub"
        assert "roborio_password" not in body["config"]
        assert "ledger_summary" in body
        assert isinstance(body["log_tail"], list)

    pit_cfg = PitConfig(
        archive_root=str(tmp_path / "pit_archive"),
        data_dir=str(tmp_path / "pit_data"),
        log_dir=str(log_dir),
        enable_mdns=False,
        ffmpeg_enabled=False,
        rclone_enabled=False,
        scan_system_drives=False,
    )
    pit_app = create_pit_app(pit_cfg, start_workers=False)
    await pit_app.state.controller.initialize()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pit_app), base_url="http://pit"
    ) as client:
        resp = await client.get("/api/diagnostics/bundle")
        assert resp.status_code == 200
        body = resp.json()
        assert body["service"] == "pit-agent"
        assert "ledger_summary" in body
        assert body["disk_archive_free_gb"] >= 0


@pytest.mark.asyncio
async def test_live_growing_wpilog_pulled_once_per_session_and_batch_non_fms(tmp_path: Path) -> None:
    """Real roboRIO keeps appending to active .wpilog while disabled: must not crash or re-pull."""
    rio_logs = tmp_path / "rio_logs"
    rio_logs.mkdir()
    now = time.time()

    old_july = rio_logs / "FRC_20260706_190153.wpilog"
    recent_a = rio_logs / "FRC_20261203_021000.wpilog"
    active_b = rio_logs / "FRC_20261203_022000.wpilog"
    for fpath, age_sec in ((old_july, 30 * 86_400), (recent_a, 600), (active_b, 5)):
        fpath.write_bytes(b"WPILOG" + os.urandom(60_000))
        os.utime(fpath, (now - age_sec, now - age_sec))

    # Verify StreamingAtomicWriter allow_larger commits growing file but still rejects truncation
    grow_dest = tmp_path / "grow.wpilog"
    with StreamingAtomicWriter(grow_dest, expected_size=100, allow_larger=True) as w:
        w.write(b"x" * 120)
    assert grow_dest.read_bytes() == b"x" * 120

    trunc_dest = tmp_path / "trunc.wpilog"
    with pytest.raises(ValueError, match="Size mismatch"):
        with StreamingAtomicWriter(trunc_dest, expected_size=100, allow_larger=True) as w:
            w.write(b"x" * 80)
    assert not trunc_dest.exists()

    async with MockRoboRioServer(logs_dir=rio_logs) as rio_srv:
        cfg = CartConfig(
            data_dir=str(tmp_path / "cart_data"),
            roborio_host=rio_srv.host,
            roborio_port=rio_srv.port,
            limelights=[],
            auto_pull_non_fms_logs=True,
            fms_log_max_age_days=7,
            scan_system_drives=False,
            enable_mdns=False,
            enable_adb_adapter=False,
            enable_ifuse_adapter=False,
            enable_mass_storage_adapter=False,
        )
        ctrl = CartHubController(cfg)
        await ctrl.initialize()

        # Both recent non-FMS logs pull together in ONE batch; 30-day-old July log is skipped
        pulled_first = await ctrl.robot_worker.sync_once()
        assert pulled_first == 2
        assert ctrl.state.roborio_state.status == "complete"
        assert ctrl.store.get_bundle("UNMATCHED_20260706_190153") is None

        # Simulate WPILib appending 15 bytes to the active log while robot sits disabled on cart
        with open(active_b, "ab") as fh:
            fh.write(b"0123456789abcde")
        ctrl.robot_worker._last_sftp_scan_monotonic = 0.0  # force rescan immediately

        # Must NOT re-pull the same active file during the same connection session!
        pulled_again = await ctrl.robot_worker.sync_once()
        assert pulled_again == 0
