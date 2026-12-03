# 06 — Testing, Mock-Hardware Rehearsal & Windows 11 Deployment

This guide covers the complete verification and deployment lifecycle for Team 118 Pit AdvantageScope—from **zero-hardware laptop verification**, to **mock-hardware pit rehearsal with mentors**, to **failure-tolerant production deployment on the Lenovo ThinkCentre M80q Tiny (Windows 11 Pro) Cart PC and Pit PC**.

---

## Stage 1 — Pure Software Verification (Dev Laptop, Zero Hardware)

### 1.1 Automated Unit, Integration & Competition Chaos Suite
Run the full automated test suite and linter:

```powershell
conda run -n pit-advantagescope pytest shared/tests cart-hub/backend/tests pit-agent/tests tests -v
conda run -n pit-advantagescope ruff check shared cart-hub/backend pit-agent tools tests
```

`tests/test_chaos_and_windows.py` explicitly verifies competition failure modes:
- **Mid-transfer cable yank:** Drops an SFTP stream halfway through, ensures no corrupt file or `.part` stub survives, and verifies clean SHA-256 recovery on reconnect.
- **Multi-match state reset:** Ensures `robot_safe_to_power_off` and `media_safe_to_unplug` reset cleanly upon disconnect so Match 2 never flashes green from Match 1.
- **Late-arriving field video:** Verifies `BundleStore.record_file()` resets `pit_pc` / `shuttle_ssd` sync state back to `pending` so Pit Agent pulls late media incrementally without duplicating logs.
- **Newest-first FMS pull + age cutoff:** Ensures recent matches pull immediately while stale regional logs older than `fms_log_max_age_days` are skipped automatically.
- **Android ADB staging + Windows drive scanning:** Regression tests `AndroidAdbAdapter.pull_clip()`, Windows drive-letter Shuttle/media isolation, dual-NIC mDNS filtering, and `/api/diagnostics/bundle`.

### 1.2 Interactive 4-Service Local Sandbox
Use `tools/run_sandbox.ps1` to launch all four services locally against real `.wpilog` files (copied from `../match-logs` if present, or synthetic payloads):

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\run_sandbox.ps1
```

In a second terminal, simulate new matches landing on the cart after the buzzer:

```powershell
conda run -n pit-advantagescope python -m tools.sandbox_ctl drop-match Q42 --with-video --with-limelight
```

Open:
- **Cart Touchscreen UI:** `http://127.0.0.1:8080`
- **Driver Station View:** `http://127.0.0.1:8080/ds`
- **Pit Agent Dashboard:** `http://127.0.0.1:8090`

---

## Stage 2 — Mock-Hardware Lab & Pit Rehearsal (Mentor Walkthrough Ready)

Because the **Windows 11 Pit PC**, **physical pit**, and **Google Shared Drive** already exist, you can validate the full physical workflow before the cart ThinkCentre and cameras arrive:

| Production Hardware | Mock Stand-In Today | What It Verifies |
| :--- | :--- | :--- |
| **Windows 11 Pit PC** | **Real Pit PC** in the pit | Real `pit-agent`, `ffmpeg`, `rclone` → Google Shared Drive (`FRC_MatchData_TEST`), Desktop AdvantageScope launch. |
| **ThinkCentre Cart PC (Win 11)** | **Windows 11 Laptop** | Single-NIC static `10.1.18.250/24` (no gateway), Windows drive-letter Shuttle/SD detection, ADB offload, Edge `--kiosk`. |
| **Robot (roboRIO + Limelights)** | **Raspberry Pi** with IP aliases `10.1.18.2`, `.11`, `.12` | Runs `mock_roborio_sftp.py` + `mock_limelight_http.py`. Optionally throttle `eth0` to 100 Mbps (`tc qdisc ... rate 100mbit`) to match real roboRIO SFTP throughput (~8–10 MB/s). |
| **Field Video Rig** | Spare **Android phone** (pre-authorized ADB) or **SD card** | Zero-tap ADB offload (even with screen locked/off) and SD card auto-ingest. |
| **Shuttle SSD** | Spare **USB 3.0 flash drive / SSD** formatted exFAT with `.frc-shuttle.json` | Cart mirror, Windows safe eject, physical handoff to Pit PC, zero-duplicate ingest. |

### Raspberry Pi "Mock Robot" Quick Setup
```bash
sudo ip addr add 10.1.18.2/24 dev eth0
sudo ip addr add 10.1.18.11/24 dev eth0
sudo ip addr add 10.1.18.12/24 dev eth0
# Optional: simulate 100 Mbps roboRIO port speed
sudo tc qdisc replace dev eth0 root tbf rate 100mbit burst 32kbit latency 50ms

python3 -m tools.mock_roborio_sftp --host 10.1.18.2 --port 22 --seed &
python3 -m tools.mock_limelight_http --host 10.1.18.11 --port 5801 --simulate-flush-seconds 8 --seed &
python3 -m tools.mock_limelight_http --host 10.1.18.12 --port 5801 --simulate-flush-seconds 5 --seed &
```

### 10-Minute Mentor Walkthrough
1. **Hallway Offload:** Plug the Mock Robot (Pi) into the Mock Cart switch. Watch the kiosk transition **Blue → Amber (Limelight flushing) → Green + Chime (`Safe to power off robot`)**.
2. **Zero-Tap Media:** Plug in the Android phone or SD card with zero taps; confirm **Green (`Safe to unplug media`)**.
3. **Normal Pit Dock:** Plug the Cart Switch `PIT UPLINK` cable into the Pit Switch; watch the real Pit PC (`10.1.18.240`) auto-discover the Cart Hub (`10.1.18.250`), pull the match, open in AdvantageScope, and sync to Google Shared Drive when online.
4. **Shuttle Fast Turnaround:** Drop a second match, tap **Eject Shuttle SSD**, walk the USB drive to the Pit PC, and confirm automatic deduplicated ingest.
5. **Cable Yank Test:** Unplug Ethernet mid-transfer and reconnect to prove zero corrupt files.

---

## Stage 3 — Windows 11 Production Packaging, Provisioning & Rollback

All production scripts live under `deploy/` and are **Windows PowerShell 5.1 compatible**.

### 3.1 Build an Offline Release Bundle (On Dev Laptop)
```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\build-release.ps1 -Version 1.0.0 -BinDir C:\path\to\tools
```
This builds both React frontends, creates an offline `wheelhouse/`, bundles optional tools (`winsw.exe`, `rclone.exe`, `ffmpeg.exe`, `adb.exe` if in `-BinDir`), and outputs `releases\team118-pit-advantagescope-1.0.0.zip` + `.sha256`.

### 3.2 Provision Each Windows 11 Machine Once (Idempotent)
Preview changes first with `-DryRun`, then run in an elevated PowerShell prompt:

```powershell
# On the Cart ThinkCentre (single onboard Ethernet NIC, static 10.1.18.250/24, no gateway):
powershell -ExecutionPolicy Bypass -File .\deploy\provision-cart-win11.ps1 -RobotNicName "Ethernet" -RobotIp 10.1.18.250 -DryRun

# On the Pit PC (wired Ethernet static 10.1.18.240/24, no gateway; Wi-Fi/cellular handles internet):
powershell -ExecutionPolicy Bypass -File .\deploy\provision-pit-win11.ps1 -DryRun
```

> **Note on `10.1.18.250` & `.240`:** In the Team 118 subnet, `.1`–`.19` are static robot infrastructure and `.20`–`.199` is the DHCP pool. Using `10.1.18.250` (Cart Hub) and `10.1.18.240` (Pit PC) with **no default gateway** keeps both clear of DHCP collisions and lets the Pit PC route Google Drive traffic over Wi-Fi/cellular.

### 3.3 Atomic Deploy & 3-Second Rollback
Deploy locally or over wired SSH (`-SshTarget`):

```powershell
# Deploy to Cart or Pit:
powershell -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Role Cart -Package .\releases\team118-pit-advantagescope-1.0.0.zip -SshTarget carthub@10.1.18.250

# Instant rollback if verify-node.ps1 fails or an issue appears at competition:
powershell -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Role Cart -Rollback -SshTarget carthub@10.1.18.250
```

`deploy.ps1` unpacks to `C:\Team118\releases\<version>`, installs Python packages into an isolated venv from `wheelhouse/`, swaps `C:\Team118\current` atomically, restarts the service, and runs `deploy\verify-node.ps1` (auto-rolling back on failure). Configs, SQLite ledgers, and rotating logs in `C:\ProgramData\Team118\` are never overwritten.

### 3.4 AI-Agent Diagnostics Over Wired SSH
When diagnosing an issue on a deployed machine over wired Pit/Cart Ethernet:

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\collect-diag.ps1 -Role Cart -SshTarget carthub@10.1.18.250 -OutputPath .\diag-cart.json
```

This gathers `/api/diagnostics/bundle` (live status, sanitized config, SQLite error summary, last 200 log lines) alongside Windows service state, IP routes, firewall rules, wireless compliance state, and `adb devices` in one JSON snapshot. Fix issues in Git on the dev laptop, re-run `pytest`, and re-deploy via `deploy.ps1`.
