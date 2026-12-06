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

## Stage 3 — Official GitHub Releases & 1-Command Windows 11 Deployment

All production scripts live in `install.ps1` and `deploy/` and are **Windows PowerShell 5.1 compatible**.

### 3.1 Cut an Official Release (CI/CD + GitHub Releases)
Official releases are built automatically on `windows-latest` by `.github/workflows/release.yml`:
1. Runs `ruff`, `pytest`, and PowerShell 5.1 AST syntax validation.
2. Builds both React frontends (`cart-hub/frontend` and `pit-agent/dashboard`).
3. Downloads pinned standalone **Python 3.12** (`python-build-standalone`) and **WinSW v2.12.0**, builds a 100% ABI-matched offline `wheelhouse/`, and packs `team118-pit-advantagescope-<version>.zip` + `.sha256`.
4. Runs an automated **end-to-end smoke test** booting both `pit-agent` and `cart-hub` from the freshly built zip using the bundled Python runtime.
5. Publishes the official **GitHub Release** with attached `.zip`, `.sha256`, and `install.ps1`, and refreshes the GitHub Pages portal (`docs-site/`).

To cut a release from your dev machine:
```powershell
powershell -ExecutionPolicy Bypass -File .\tools\cut-release.ps1 -Version 1.0.0
```
Or trigger **Actions → Build & Publish Official Release → Run workflow** directly in GitHub.

To build the exact same self-contained archive locally without pushing a tag:
```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\build-release.ps1 -Version 1.0.0 -DownloadTools
```

### 3.2 One-Command Interactive Setup Wizard (Pit PC or Cart PC)
On any fresh Windows 11 machine (no Python, Conda, Node.js, or Git required), open **PowerShell as Administrator** and run:

```powershell
# Option A — GitHub CLI (after one-time `gh auth login`):
$p="$env:TEMP\team118-install.ps1"; gh api repos/lukalyc/pit-advantagescope/contents/install.ps1 -H "Accept: application/vnd.github.raw" | Set-Content $p -Encoding UTF8; & $p

# Option B — Pure PowerShell (prompts once for a read-only GitHub PAT, optionally saves encrypted via DPAPI):
$t=Read-Host "GitHub Token" -AsSecureString; $env:GITHUB_TOKEN=[Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($t)); $p="$env:TEMP\team118-install.ps1"; irm "https://api.github.com/repos/lukalyc/pit-advantagescope/contents/install.ps1" -Headers @{Authorization="Bearer $env:GITHUB_TOKEN";Accept="application/vnd.github.raw"} -OutFile $p; & $p

# Option C — 100% Offline USB Install:
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Package .\team118-pit-advantagescope-1.0.0.zip
```

The wizard handles everything in the correct order:
- Downloads & SHA-256 verifies the latest release from GitHub Releases.
- Prompts for Role (**Pit** or **Cart**), Team Number, Archive path, wired Ethernet NIC from a numbered list (`10.1.18.240/24` for Pit, `10.1.18.250/24` for Cart, no gateway), Google Shared Drive (`rclone`), and optional `winget` installation of `rclone` / `ffmpeg`.
- Installs the isolated bundled Python 3.12 venv into `C:\Team118\releases\<version>` and activates `C:\Team118\current`.
- Registers the WinSW Windows Service (or logon Scheduled Task if non-Admin) and creates Desktop & Start Menu shortcuts (**Dashboard**, **Match Archive**, **Update to Latest Release**, **Setup Wizard & Reconfigure**, **Run Health Check**, **Uninstall**).
- Starts the service, waits for `/api/health`, and runs `deploy\verify-node.ps1` (separating critical service health from optional tool warnings).

> **Note on `10.1.18.250` & `.240`:** In the Team 118 subnet, `.1`–`.19` are static robot infrastructure and `.20`–`.199` is the DHCP pool. Using `10.1.18.250` (Cart Hub) and `10.1.18.240` (Pit PC) with **no default gateway** keeps both clear of DHCP collisions and lets the Pit PC route Google Drive traffic over Wi-Fi/cellular.

### 3.3 One-Click Updates, Remote SSH Deploy & 3-Second Rollback
- **One-click update on the PC:** Open **Start Menu → Team 118 Pit AdvantageScope → Update to Latest Release** (or run `install.ps1 -UpdateOnly`). Keeps all configs, SQLite ledgers, and match archives untouched.
- **Deploy or rollback locally / over wired SSH (`-SshTarget`):**

```powershell
# Deploy a local zip to Cart or Pit over wired SSH:
powershell -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Role Cart -Package .\releases\team118-pit-advantagescope-1.0.0.zip -SshTarget carthub@10.1.18.250

# Instant 3-second rollback if an issue appears at competition:
powershell -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Role Cart -Rollback -SshTarget carthub@10.1.18.250

# Clean uninstall (preserves C:\FRC_MatchData and C:\ProgramData\Team118 unless -PurgeData is passed):
powershell -ExecutionPolicy Bypass -File C:\Team118\current\deploy\uninstall.ps1
```

### 3.4 AI-Agent Diagnostics Over Wired SSH
When diagnosing an issue on a deployed machine over wired Pit/Cart Ethernet:

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\collect-diag.ps1 -Role Cart -SshTarget carthub@10.1.18.250 -OutputPath .\diag-cart.json
```

This gathers `/api/diagnostics/bundle` (live status, sanitized config, SQLite error summary, last 200 log lines) alongside Windows service state, IP routes, firewall rules, wireless compliance state, and `adb devices` in one JSON snapshot. Fix issues in Git on the dev laptop, re-run `pytest`, and re-deploy via `deploy.ps1`.
