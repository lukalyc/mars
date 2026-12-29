# 06 — Testing, Hardware Rehearsal & Windows 11 Deployment

This guide covers the complete verification and deployment lifecycle for Team 118 MARS (Match Archive & Robot Sync)—from **zero-hardware laptop verification**, to **mock-hardware pit rehearsal**, to **failure-tolerant production deployment and Pit-driven OTA updates on Windows 11 Cart Hub, Pit Station, and Debrief Laptop machines**.

---

## Stage 1 — Pure Software Verification (Dev Laptop, Zero Hardware)

### 1.1 Automated Python Lint, Unit, Chaos & Scale Suites (`ruff` & `pytest`)
Run the full Python linter and test suite (matches `.github/workflows/ci.yml`):

```powershell
conda run -n mars ruff check shared cart-hub/backend pit-agent debrief-agent tools tests e2e
conda run -n mars pytest shared/tests cart-hub/backend/tests pit-agent/tests debrief-agent/tests tests -v
```

Key test suites covering competition failure modes, operator routing, and scale:
- **`tests/test_chaos_and_windows.py`:**
  - **Mid-transfer cable yank:** Drops an SFTP stream halfway through, ensures no corrupt file or `.part` stub survives, and verifies clean SHA-256 recovery on reconnect.
  - **Multi-match state reset:** Ensures `robot_safe_to_power_off` and `media_safe_to_unplug` reset cleanly upon disconnect so Match 2 never flashes green from Match 1.
  - **Late-arriving field video:** Verifies `BundleStore.record_file()` resets `pit_pc` / `shuttle_ssd` sync state back to `pending` so Pit Agent pulls late media incrementally without duplicating logs.
  - **Newest-first FMS pull + age cutoff:** Ensures recent matches pull immediately while stale logs older than `fms_log_max_age_days` are skipped automatically.
  - **Android ADB staging + Windows drive scanning:** Regression tests `AndroidAdbAdapter.pull_clip()`, Windows drive-letter Shuttle/media isolation, single-NIC mDNS filtering, and `/api/diagnostics/bundle`.
- **`tests/test_chaos_stress.py`:**
  - **Corrupt / truncated log resilience:** Verifies `inspect_wpilog()` and `RobotLogWorker` never crash on empty, malformed, or truncated `.wpilog` / `.hoot` files, and `group_staged_runs()` clusters skewed/missing timestamps deterministically.
  - **Concurrent multi-source fault injection:** Simulates failures across roboRIO, Limelight HTTP, and Shuttle SSD (`OSError` on write), confirming zero leftover `.part` files and clean recovery.
  - **Offline `_UNSORTED` convergence:** Verifies moving `_UNSORTED` files on Pit while the Cart is at the field converges back to Cart on reconnect without Shuttle SSD re-scans resurrecting the moved files.
  - **Debrief sync isolation & pruning:** Confirms legacy `DebriefSyncClient` and `debrief-agent` exclude `Test_*`, `_STAGING_INBOX`, and `_UNSORTED` while safely evicting oldest unlocked matches on low disk space.
  - **200-bundle (800-file) scale benchmark:** Validates sub-2s `/api/bundles`, `/api/matches`, and `/api/status` response latency with persistent SQLite `TransferLedger` connections (`connect_calls == 2`).
- **`debrief-agent/tests` & `tests/test_debrief_provisioning.py`:**
  - Covers loopback-only access guards, HTTP `206` video streaming, match-only filtering (`Test_*` excluded), two-phase newest-match ACK + prior-event retention, AdvantageScope-locked file eviction skip, disconnect auto-open state machine, and ThinkPad X12 Gen 1 AC/DC 15-min power provisioning.
- **`tests/test_sandbox_tba_seed.py`:**
  - Verifies `seed_sandbox_from_tba()` against mocked TBA responses: played vs. unplayed match filtering, v1.2+ `Test_<stamp>`, `_UNSORTED`, and Cart-only `_STAGING_INBOX` edge cases, `active_event.json`/`.frc-event.json`, schedule & ledger seeding across Cart/Pit/Shuttle, API key exclusion from `tba_seed.json`, `tba_enabled: false` preservation across `init_sandbox()`, and Pit sync timestamp preservation for unchanged bundles.
- **`tests/test_e2e_workflow.py`, `tests/test_operator_routing_and_triage.py`, `tests/test_competition_sim.py` & `tests/test_ota_updates.py`:**
  - End-to-end pipeline verification (mock roboRIO + Limelight + Media → Cart → Shuttle → Pit → Cloud queue), operator-driven routing & `StagedTriageModal` grouping, Competition-in-a-Box drills, and Ed25519-signed Pit-to-Cart OTA handshakes.

### 1.2 Frontend Builds, Web Portal Patch & API Tests, PowerShell AST & Playwright E2E
Build the four TypeScript/React frontends and run the Web Portal and Field Recorder verification suites (matching `.github/workflows/ci.yml`):

```powershell
# Cart Hub, Pit Agent & Debrief Agent frontends
Push-Location cart-hub/frontend; npm ci; npm run build; Pop-Location
Push-Location pit-agent/dashboard; npm ci; npm run build; Pop-Location
Push-Location debrief-agent/player; npm ci; npm run build; Pop-Location

# Web Portal (API Worker verification + production build)
Push-Location web-portal; npm ci; npm run test:api; npm run build; Pop-Location

# Field Recorder (syntax check, sync tests & smoke test)
Push-Location field-recorder; npm run check; npm test; npm run test:smoke; Pop-Location
```

- **`web-portal` (`npm run test:api && npm run build`):** `scripts/test-api.mjs` verifies Cloudflare Functions auth, range streaming, `.wpilogxz` listing/download, `public/_headers` CSP, and Google Drive API behavior before TypeScript compilation and Vite bundling of the `@team581/doglog-studio-embed` portal.
- **`field-recorder` (`npm run check; npm test; npm run test:smoke`):** Requires `ffmpeg` and `ffprobe` (with `libx264`) on `PATH` for `npm run test:smoke`.
- **Playwright Browser E2E (`e2e/`):** Run the automated browser E2E suite across Cart Kiosk (`cart-kiosk.spec.ts`), Pit Dashboard (`pit-dashboard.spec.ts`), Debrief Video Browser (`debrief-player.spec.ts`), Web Portal (`web-portal.spec.ts`), and Field Recorder (`field-recorder.spec.ts`). Note that `web-portal` must be built (`npm run build` in `web-portal/`) before running `e2e/` standalone:
  ```powershell
  Push-Location e2e; npm ci; npx playwright test; Pop-Location
  ```
- **PowerShell 5.1 AST Syntax Validation:** CI parses every `.ps1` file with `[System.Management.Automation.Language.Parser]::ParseFile(...)` to enforce Windows PowerShell 5.1 compatibility.

### 1.3 Interactive 4-Service Local Sandbox (`tools/run_sandbox.ps1` & `tools/sandbox_ctl.py`)
Use `tools/run_sandbox.ps1` to launch all four services locally (auto-rebuilding stale frontend `dist/` bundles unless `-SkipFrontendBuild` is passed, with synthetic `.wpilog` payloads or logs copied from `-RealLogsDir`):

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\run_sandbox.ps1
```

Optional sandbox flags on `run_sandbox.ps1`:
- `-Reset` — wipe and recreate `.\data\sandbox` before starting.
- `-FlushSeconds <n>` — simulate Limelight rewind flush duration (default `6.0`).
- `-SkipFrontendBuild` — skip rebuilding `cart-hub/frontend` and `pit-agent/dashboard`.
- `-TbaKey <key> -TbaEvent <code|key> -TbaYear 2026 [-AllEvents]` — optionally pre-seed historical bundles via `tools.sandbox_ctl seed-tba` (still configures Pit `tba_enabled: false` to match production offline-first behavior).

In a second terminal, use `tools/sandbox_ctl.py` to simulate post-match arrivals and inspect/reset sandbox state (set Active Match `Q42` in the Cart UI or assign the arrived run in **Staged Triage**):

```powershell
# Simulate a completed match on mock roboRIO + field video + Limelight
conda run -n mars python -m tools.sandbox_ctl drop-match Q42 --with-video --with-limelight

# Other sandbox_ctl.py subcommands:
conda run -n mars python -m tools.sandbox_ctl drop-video --size-mb 2.0
conda run -n mars python -m tools.sandbox_ctl init
conda run -n mars python -m tools.sandbox_ctl reset
```

Open:
- **Cart Touchscreen UI:** `http://127.0.0.1:8080`
- **Driver Station View:** `http://127.0.0.1:8080/ds`
- **Pit Agent Dashboard:** `http://127.0.0.1:8090`

---

## Stage 2 — Mock-Hardware Lab & Pit Rehearsal

You can validate the full physical workflow on a bench using a Pit PC, a Windows 11 laptop for the Cart Hub, and a mock robot host:

| Production Hardware | Mock Stand-In | What It Verifies |
| :--- | :--- | :--- |
| **Windows 11 Pit PC** | **Pit PC** | Real `pit-agent`, `rclone` → Google Shared Drive (`FRC_MatchData_TEST`), Desktop AdvantageScope launch. |
| **Cart Computing Hub (Win 11)** | **Windows 11 Laptop** | Single-NIC static `10.1.18.250/24` (no gateway), Windows drive-letter Shuttle/SD detection, ADB offload, Cart FFmpeg `.avi` → `.mp4` transcoding, Edge `--kiosk`. |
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

*(For full multi-laptop scripted drills with a Director Console, run `powershell -ExecutionPolicy Bypass -File .\mock-test\start-competition-sim.ps1` and follow [mock-test/FLIGHT-CREW-DRILL-RUNBOOK.md](../mock-test/FLIGHT-CREW-DRILL-RUNBOOK.md).)*

### 10-Minute Bench Walkthrough
1. **Hallway Offload:** Set the match on the Cart touchscreen (`SET MATCH` → `Q42`), then plug the Mock Robot (Pi) into the Mock Cart switch. Watch the kiosk transition **Hold robot power (Active transfer) → Limelight flushing → Solid Gold `Safe to power off robot` + Green lamp + Chime**.
2. **Zero-Tap Media:** Plug in the Android phone or SD card with zero taps; confirm **`Unplug media tablet`**.
3. **Normal Pit Dock:** Plug the Cart Switch `PIT UPLINK` cable into the Pit Switch; watch the real Pit PC (`10.1.18.240`) auto-discover the Cart Hub (`10.1.18.250`), push its Active Event, pull the match, open in AdvantageScope, and sync to Google Shared Drive when online.
4. **Shuttle Fast Turnaround:** Drop a second match, tap **Eject Shuttle SSD**, walk the USB drive to the Pit PC, and confirm automatic deduplicated ingest.
5. **Cable Yank Test:** Unplug Ethernet mid-transfer and reconnect to prove zero corrupt files.

---

## Stage 3 — Official GitHub Releases, `install.ps1` & Pit-Driven OTA Deployment

All production scripts live in `install.ps1` and `deploy/` and are **Windows PowerShell 5.1 compatible**.

### 3.1 Cut an Official Release (CI/CD + GitHub Releases)
Official releases are built automatically on `windows-latest` by `.github/workflows/release.yml`:
1. Runs `ruff`, `pytest`, PowerShell 5.1 AST syntax validation, LAN addressing policy tests, `web-portal` tests/build, and `field-recorder` checks/tests.
2. Builds all React frontends (`cart-hub/frontend`, `pit-agent/dashboard`, and `debrief-agent/player`).
3. Downloads pinned standalone **Python 3.12** (`python-build-standalone`), **Node.js 22**, **WinSW v2.12.0**, `ffmpeg.exe`, `ffprobe.exe`, `rclone.exe`, and Android `platform-tools` with SHA-256 verification (`build-release.ps1` records `tool_sha256` and `node_bundled` in `release-manifest.json`), stages `field-recorder/`, builds a 100% ABI-matched offline `wheelhouse/`, packs `team118-mars-<version>.zip` + `.sha256`, and signs the release with Ed25519 (`.sig`).
4. Runs an automated **end-to-end smoke test** booting `pit-agent`, `cart-hub`, `debrief-agent`, and `field-recorder` — and deploying/verifying `DriverStation` (`Team118-DsCompanion` lean venv, `provision-driver-station-win11.ps1`, `tools.ds_log_pusher --help`, and `verify-node.ps1 -Role DriverStation -Port 0`) — from the freshly built zip using the bundled Python and Node.js runtimes.
5. Publishes the official **GitHub Release** with attached `.zip`, `.sha256`, `.sig`, and `install.ps1`.

To cut a release from your dev machine:
```powershell
powershell -ExecutionPolicy Bypass -File .\tools\cut-release.ps1 -Version X.Y.Z
```
Or trigger **Actions → Build & Publish Official Release → Run workflow** directly in GitHub.

To build the exact same self-contained archive locally without pushing a tag:
```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\build-release.ps1 -Version X.Y.Z -DownloadTools
```

### 3.2 One-Command Interactive Setup Wizard (`install.ps1`)
On any fresh Windows 11 machine (no Python, Conda, Node.js, or Git required), open **PowerShell as Administrator** and run:

```powershell
# Option A — Public 1-line PowerShell installer (zero tokens or extra tools required):
$p = "$env:TEMP\team118-install.ps1"; Remove-Item $p -ErrorAction SilentlyContinue; irm "https://raw.githubusercontent.com/lukalyc/mars/main/install.ps1" -OutFile $p; if (Test-Path $p) { & $p }

# Option B — 100% Offline USB Install:
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Package .\team118-mars-<version>.zip
```

The wizard handles everything in order:
- Requires the `.sha256` and 64-byte `.sig` release assets from GitHub Releases (verifying the SHA-256 checksum and `.sig` format on fresh installs, plus full cryptographic Ed25519 signature verification via Python when updating an existing install), or consumes a local `-Package` zip.
- Prompts for Role (**Pit Station**, **Cart Hub**, **Debrief Laptop**, **Field Recorder**, or **Driver Station**), Team Number (plus Debrief Unit Number `1–3`), Archive path (`C:\FRC_MatchData`, `C:\FRC_DebriefData`, or `C:\FRC_FieldFootage`), wired Ethernet NIC (`10.1.18.240/24` for Pit, `10.1.18.250/24` for Cart via `deploy/lan-address.ps1` `Set-TeamLanAddress` — preserving internet routes via `alias`/`repaired`/`pinned` modes recorded in `C:\ProgramData\Team118\network-state.json` — `.245`–`.247` auto-assigned on Cart USB-C GbE for Debrief, or optional `.248/24` for Field Recorder; **Driver Station leaves all NICs untouched**), Google Shared Drive (`rclone`), AdvantageScope Desktop path, and optional `ffmpeg` / Android `platform-tools` (`adb`) installation.
- On **Debrief** laptops (ThinkPad X12 Gen 1), `deploy/provision-debrief-win11.ps1` applies competition power policy (plugged in = never sleep/screen-off; battery = **15-minute screen timeout**, sleep & hibernation disabled via `powercfg /h off`), pins `C:\FRC_DebriefData` in Explorer Quick Access, leaves Wi-Fi toggleable for updates, and prints a competition **Airplane Mode ON** reminder.
- On **Field Recorder** laptops (`-Role FieldRecorder`), `deploy/provision-field-recorder-win11.ps1` creates `C:\FRC_FieldFootage`, writes `C:\ProgramData\Team118\field-recorder-config.json` (UTF-8 without BOM), applies recording-safe ThinkPad power policy (AC/DC never sleep/hibernate, DC 15-min display timeout, lid Do Nothing, USB selective suspend disabled for capture card & USB-C GbE), registers `Team118-FieldRecorder` on `http://127.0.0.1:1185/`, and creates **Team 118 Field Recorder** & **Team 118 Field Footage** shortcuts.
- On **Driver Station** laptops (`-Role DriverStation`), `deploy/provision-driver-station-win11.ps1` writes `C:\ProgramData\Team118\ds-config.yaml` (UTF-8 without BOM) with **zero NIC, IP, `network-state.json`, or DS gamepad/settings changes**, applies `#106` competition power/sleep/lock/USB tuning (`powercfg /h off`, `monitor-timeout-dc 0`, `CONSOLELOCK`, `NoLockScreen`, `ScreenSaveActive`, USB selective suspend disabled), registers `Team118-DsCompanion` (`BelowNormal`, `5 sec` stop timeout, lean venv without `fastapi`/`uvicorn`) running `tools.ds_log_pusher` for dock-gated **2027 `FIRST_DS_*.wpilog`** and legacy `.dslog`/`.dsevents` sync, sets safe interactive-user ACL `(A;;CCLCSWRPWPLORC;;;IU)` via `sc.exe sdset`, and creates two Desktop shortcuts for operators behind the glass at FMS: **`STOP Team 118 MARS (Emergency)`** (`deploy/ds-emergency-stop.ps1`) and **`START Team 118 MARS (Driver Station)`** (`deploy/ds-start-companion.ps1`).
- Installs the isolated bundled Python 3.12 venv (skipped for Node-only `FieldRecorder`; lean non-server deps for `DriverStation`) into `C:\Team118\releases\<version>`, updates the `C:\Team118\current` junction, and records `C:\ProgramData\Team118\install-meta.json`.
- Registers the WinSW Windows Service (`Team118-CartHub`, `Team118-PitAgent`, headless `Team118-DebriefAgent`, `Team118-FieldRecorder`, or `Team118-DsCompanion`, with Scheduled Task fallback) and creates Desktop & Start Menu shortcuts (**Dashboard** / **Debrief Video Browser** / **Field Recorder** / **STOP & START Driver Station**, **Match Archive** / **Field Footage**, **Update to Latest Release**, **Setup Wizard & Reconfigure**, **Run Health Check**, **Uninstall**).
- Starts the service, waits for `/api/health` (skipped for portless `DriverStation`), runs `deploy/verify-node.ps1`, and optionally enables full Cart boot kiosk mode (`deploy/enable-cart-kiosk.ps1`).

> **Note on `10.1.18.250` & `.240`:** In the Team 118 subnet, `.1`–`.19` are static robot infrastructure and `.20`–`.199` is the DHCP pool. Using `10.1.18.250` (Cart Hub), `10.1.18.240` (Pit PC), `10.1.18.245`–`.247` (Debrief Laptops), and `10.1.18.248` (optional Field Recorder) keeps every node clear of DHCP collisions; if the same wired NIC also carries venue/lab internet, `Set-TeamLanAddress` keeps the default gateway and DNS alive. **Driver Station laptops are excluded from automatic IP configuration and keep their existing FIRST/FMS NIC setup untouched.**

### 3.3 Pit-Driven OTA Updates & Cart Offline Bundle Push
Because the Cart Hub has **no internet access** (Wi-Fi/Bluetooth disabled) and **no keyboard** in competition, `pit-agent` acts as the single OTA coordinator:

1. **Release Discovery & Cached Verification (Pit PC):** `PitUpdateManager` checks GitHub Releases, downloads the official `.zip` + `.sha256` + Ed25519 `.sig` into `C:\ProgramData\Team118\updates\cache\`, and verifies the Ed25519 signature against `RELEASE_SIGNING_PUBLIC_KEY_B64`.
2. **Offer & Touchscreen Confirmation (No Cart Keyboard):** When the Cart docks over Pit Ethernet, Pit queries `/api/version` and notifies Cart via `POST /api/update/notify`. Cart refuses unconfirmed installs (`HTTP 409` on `POST /api/update/apply`) until an operator taps **`Update Cart Now`** (`POST /api/update/request`) on the Cart touchscreen.
3. **Offline Package + Pre-Staged Cart Config Push:** Once confirmed on the Cart touchscreen, Pit pushes the cached release `.zip` over the wired `10.1.18.0/24` link to `POST /api/update/apply` — along with any Pit-prepped `config_overrides` (configured in the Pit UI's *"Pre-configure Cart settings for update"* panel against `deploy/cart-config-migrations.json` and validated by `SAFE_REMOTE_CART_CONFIG_KEYS`).
4. **WinSW Job-Object Escape & `install.ps1` Reuse:** Both Pit and Cart run updates through `launch_detached_deploy()` (`shared/frc_match_core/updater.py`), which escapes the WinSW Windows Job Object (via WMI `Win32_Process.Create`, `schtasks`, or `CREATE_BREAKAWAY_FROM_JOB`), extracts `deploy/*` from the new zip, and runs `install.ps1 -UpdateOnly -NonInteractive -ProgressFile ... [-ConfigOverridesJson ...]`. Both dashboards stream live progress and installer log output (`/api/update/log` and `/api/updates/log`).
5. **Debrief, Field Recorder & Driver Station Updates (Internet On + `install.ps1`):** Because Debrief, Field Recorder, and Driver Station updates are infrequent, these roles deliberately avoid chained `Pit -> Cart -> Laptop` OTA distribution. Instead, turn Wi-Fi/internet back on, run **Start Menu → Team 118 MARS → Update to Latest Release** (`deploy/update.ps1`) or rerun `install.ps1` and choose **`[1] Update`** (or pass `-Package` for offline USB), then turn **Airplane Mode ON** (or disable Wi-Fi on DS) before returning to the field. Configs, SQLite ledgers, DS settings/NICs, and match archives/footage remain untouched.

### 3.4 Remote SSH Deploy, 3-Second Rollback & Diagnostics
- **Deploy or rollback locally / over wired SSH (`-SshTarget`):**

```powershell
# Deploy a local zip to Cart or Pit over wired SSH:
powershell -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Role Cart -Package .\releases\team118-mars-<version>.zip -SshTarget carthub@10.1.18.250

# Instant 3-second rollback if an issue appears at competition:
powershell -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Role Cart -Rollback -SshTarget carthub@10.1.18.250

# Clean uninstall (preserves C:\FRC_MatchData and C:\ProgramData\Team118 unless -PurgeData is passed):
powershell -ExecutionPolicy Bypass -File C:\Team118\current\deploy\uninstall.ps1
```

- **Remote Diagnostics Over Wired SSH:**
```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\collect-diag.ps1 -Role Cart -SshTarget carthub@10.1.18.250 -OutputPath .\diag-cart.json
```
This gathers `/api/diagnostics/bundle` (live status, sanitized config, SQLite error summary, last 200 log lines) alongside Windows service state, IP routes, firewall rules, wireless compliance state, and `adb devices` in one JSON snapshot.
