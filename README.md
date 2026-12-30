# Team 118 MARS

**MARS (Match Archive & Robot Sync)** automates wired post-match log, video, and telemetry capture from FRC robots, Driver Stations, and field cameras to pit workstations, **Lenovo ThinkPad X12 Gen 1** debrief laptops, and a web **DogLog Studio** match portal.

[![CI](https://github.com/lukalyc/mars/actions/workflows/ci.yml/badge.svg)](https://github.com/lukalyc/mars/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/lukalyc/mars)](https://github.com/lukalyc/mars/releases)
![Platform](https://img.shields.io/badge/platform-Windows%2011%20%7C%20Python%203.12-0a0a0a)

**Status:** Actively maintained. **License:** [BSD 3-Clause](LICENSE).

## Why MARS?

Manual USB thumb-drive workflows stall robot turnaround and scatter logs across devices. MARS takes a deliberate engineering approach instead:

- **FRC-compliant wired networking:** Cart, Pit, and ThinkPad X12 Gen 1 debrief laptops share a flat wired `10.1.18.0/24` LAN (`10.1.18.250` Cart Hub, `10.1.18.240` Pit PC, `10.1.18.245`–`.247` Debrief Laptops) with Wi-Fi and Bluetooth disabled on the cart. When that same cable also carries the lab/venue internet, the installer keeps the internet working and records how in `C:\ProgramData\Team118\network-state.json`.
- **Crash-safe atomic transfers:** Every file streams into a `.part` staging file with single-pass SHA-256 verification and a SQLite transfer ledger so mid-transfer cable disconnects never corrupt bundles or duplicate downloads.
- **Cart-side video transcoding:** `CartTranscodeWorker` converts Limelight MJPEG `.avi` clips to browser-playable H.264 (`yuv420p`) `.mp4` right on the Cart Hub; Pit Agent keeps FFmpeg disabled by default as an opt-in fallback.
- **Offline-first pit sync & priority cloud upload:** Pit workstations open local `.wpilog`, `.hoot`, DS logs, and video in Desktop AdvantageScope completely offline, while `rclone` uploads to Google Shared Drive in 3 priority tiers (`.wpilog` and metadata first, video second) whenever internet is available.
- **Operator-driven match routing (TBA deprecated):** Pit sets the active event (`YYYY_<EventCode>`) once at load-in and Cart inherits it automatically when docked. Cart boots into `UNSET`, the operator sets the Active Match before each match, and WPILib header inspection catches mismatches, auto-routes non-FMS pit runs to `Test_<stamp>` (`bundle_kind: "test"`), and parks disabled runs in `_UNSORTED`.
- **Pit-managed OTA & Cart bundle push:** Pit reuses `install.ps1` for updates and can push offline update packages + pre-staged config directly to a keyboardless Cart Hub over the pit link.

## Quick Install (Windows 11)

Target Pit, Cart, and Debrief (**Lenovo ThinkPad X12 Gen 1**) Windows 11 machines need **no Python, Conda, Node.js, or Git**—only PowerShell and internet access to pull the latest release (or a USB copy of the release zip). On a Debrief Laptop, turn Wi-Fi/internet on to run `install.ps1`, then switch **Airplane Mode ON** before returning to the field.

Open **PowerShell as Administrator** and run:

```powershell
$p = "$env:TEMP\mars-install.ps1"; Remove-Item $p -ErrorAction SilentlyContinue; irm "https://raw.githubusercontent.com/lukalyc/mars/main/install.ps1" -OutFile $p; if (Test-Path $p) { & $p }
```

For a 100% offline USB install using a downloaded release zip:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Package .\team118-mars-<version>.zip
```

The interactive wizard requires the `.sha256` and 64-byte `.sig` release assets (verifying the SHA-256 checksum and `.sig` encoding on fresh online installs, plus full cryptographic Ed25519 verification via Python when `C:\Team118\current\venv\Scripts\python.exe` is already present on updates), prompts for **Pit Station**, **Cart Hub**, **Debrief Laptop**, **Field Recorder**, or **Driver Station** (`Team118-DsCompanion`) role and wired NIC (`10.1.18.240/24`, `10.1.18.250/24`, `.245`–`.247`, or optional `.248/24`; **Driver Station makes zero NIC/FMS/DS-setting edits**), sets up `rclone` / `ffmpeg` if desired, applies competition power/OS settings, installs the isolated runtime under `C:\Team118\current` (bundling `node.exe`, `ffmpeg.exe`, and `ffprobe.exe` for `FieldRecorder`, and a lean Python venv with no `fastapi`/`uvicorn` for `DriverStation` running `tools.ds_log_pusher`), registers the WinSW background service (`Team118-PitAgent`, `Team118-CartHub`, `Team118-DebriefAgent`, `Team118-FieldRecorder`, or `Team118-DsCompanion`), and creates Desktop and Start Menu shortcuts (including **Update to Latest Release**, **Uninstall**, and on Driver Station laptops the **STOP Team 118 MARS (Emergency)** and **START Team 118 MARS (Driver Station)** Desktop shortcuts for FMS operators).

> **NIC safety:** one wired NIC may carry both the pit/robot LAN address and this PC's internet configuration. The wizard does not trust that the two can coexist: after adding the address it verifies the default route, the gateway and a live DNS answer, re-enables DHCP if Windows dropped it, pins the current LAN lease as static when the OS refuses to hold both, and rolls the adapter back to DHCP rather than leaving the machine offline. What it decided (and how to reverse it) is recorded in `C:\ProgramData\Team118\network-state.json`; the previous IP config is saved to `network-backup.json` and restored by `uninstall.ps1`. To undo by hand: `netsh interface ipv4 set address name="<adapter>" source=dhcp`. **If the wizard reports `pinned`, reserve that LAN address for the PC in the DHCP server** so it can never be handed to another device. **Driver Station laptops (`-Role DriverStation`) never touch network adapters, IPs, `network-state.json`, or DS gamepad/settings files.**

Optional provisioning steps (OpenSSH Server, power tuning, firewall rules, NIC changes) are best-effort: if one fails (for example `Add-WindowsCapability` cannot reach Windows Update on an offline pit PC), the installer warns, still registers the service and shortcuts, and the summary tells you to re-run the wizard with **[2] Reconfigure** to retry.

## Try Locally (Zero-Hardware Sandbox)

Run all four backend services locally (mock roboRIO SFTP, mock Limelight HTTP, Cart Hub, and Pit Agent) without physical robot hardware:

```powershell
conda env create -f environment.yml
conda activate mars
pip install -e ./shared -e ./cart-hub/backend -e ./pit-agent

powershell -ExecutionPolicy Bypass -File .\tools\run_sandbox.ps1
```

In a second terminal, simulate a completed match arriving on the mock robot and camera rig:

```powershell
python -m tools.sandbox_ctl drop-match Q42 --with-video --with-limelight
```

Set **Active Match → `Q42`** in the Cart UI (or assign the run in **Staged Triage**), then open the local web interfaces to watch the ingest, transcode, and Pit sync pipeline run end to end:

- **Cart Touchscreen UI:** `http://127.0.0.1:8080`
- **Driver Station View:** `http://127.0.0.1:8080/ds`
- **Pit Agent Dashboard:** `http://127.0.0.1:8090`

> [!NOTE]
> `run_sandbox.ps1` runs the prebuilt frontend assets if present, or serves API endpoints while you run Vite dev servers (`npm run dev`) in `cart-hub/frontend` (`:5173`) and `pit-agent/dashboard` (`:5174`).

## System Architecture

```mermaid
flowchart LR
    subgraph Cart["Field & Transit (Robot Cart — 10.1.18.0/24 Wired Only)"]
        R["Robot (roboRIO + Limelights)<br/>.wpilog, .hoot, Limelight Rewind"] -->|Ethernet Tether| SW["Cart Gigabit Switch"]
        DS["Driver Station Laptop<br/>2027 FIRST_DS_*.wpilog, .dslog / .dsevents"] -->|Ethernet| SW
        SW -->|"Onboard GbE (10.1.18.250)"| HUB["Cart Computing Hub + Touchscreen<br/>Ingest + H.264 Transcode"]
        CAM["Field Recorder Laptop (Optional .248)<br/>GoPro HDMI Capture + .match.json"] -->|"LAN Push (/api/media/push) or USB/SD"| HUB
        HUB -->|"USB-C GbE (.245-.247)"| DEBRIEF["Debrief Laptops (ThinkPad X12 Gen 1)<br/>Match-Only Sync + Touch Video Browser (:8095)"]
        HUB <-->|"Background Mirror"| SSD["Detachable Shuttle SSD (exFAT)"]
    end

    subgraph Pit["Team Pit (Local Wired LAN + Client Wi-Fi/Cellular Uplink)"]
        SW -.->|"Pit Ethernet Uplink"| PIT["Pit Station (10.1.18.240)<br/>Local Match Archive + Pit Agent"]
        SSD -.->|"USB Sneakernet (Fallback)"| PIT
        PIT --> AS["Desktop AdvantageScope<br/>(.wpilog, .hoot, Video)"]
        PIT -->|"rclone Priority Queue"| GD["Google Shared Drive"]
    end

    subgraph Cloud["Cloud & Stands"]
        GD --> WEB["DogLog Studio Match Portal<br/>(Cloudflare Pages + Functions)"]
        WEB --> STANDS["Phones, Tablets & Laptops"]
    end
```

### Repository Layout

| Directory | Purpose |
| :--- | :--- |
| `cart-hub/` | FastAPI Cart backend (`backend/`), React touchscreen kiosk UI (`frontend/`), and optional Linux systemd/udev provisioning (`system/`). |
| `pit-agent/` | Windows 11 Pit sync service (`pit_agent/`), React status dashboard (`dashboard/`), and `rclone` Shared Drive setup notes (`windows/`). |
| `debrief-agent/` | Headless ThinkPad X12 Gen 1 debrief sync service (`debrief_agent/`) and iPhone Photos-style touch Video Browser (`player/`). |
| `field-recorder/` | Standalone offline-safe Node.js capture app for field-side GoPro HDMI feeds, title cards, `.match.json` sidecars, and SHA-256 Cart Hub push. |
| `shared/` | Shared `frc_match_core` models, WPILib/sidecar parsers, atomic streaming writers, SQLite ledger, OTA Ed25519 updater, and HTTP request guards. |
| `web-portal/` | Responsive `@team581/doglog-studio-embed` Match Portal and Cloudflare Pages Functions streaming authenticated `.wpilog`, `.wpilogxz`, and `.mp4` files from Google Shared Drive. |
| `deploy/` | Self-contained release builder (`build-release.ps1`), Windows 11 provisioning, SSH deploy/rollback (`deploy.ps1`), diagnostics collector, and WinSW XML configs. |
| `tools/` | Zero-hardware local sandbox (`run_sandbox.ps1`, `sandbox_ctl.py`), Competition-in-a-Box simulator (`competition_sim.py`), mock roboRIO/Limelight servers, DS log pusher, debrief sync client, and release helper (`cut-release.ps1`). |
| `mock-test/` | Hardware-in-the-loop bench testing scripts, flight-crew drills (`FLIGHT-CREW-DRILL-RUNBOOK.md`), and runbook against a real roboRIO and Pit PC. |

## Documentation

| Document | Contents |
| :--- | :--- |
| [01 — Workflow Overview](docs/01-workflow-overview.md) | Stage-by-stage match data lifecycle, timing targets, and failure-handling behavior. |
| [02 — Architecture & Networking](docs/02-architecture-and-networking.md) | Single-NIC `10.1.18.0/24` topology, bulkhead ports, canonical bundle schema, and atomic sync protocol. |
| [03 — Tech Stack](docs/03-tech-stack.md) | Component breakdown across Cart Hub, Pit Agent, Debrief Agent, Shuttle SSD, and the DogLog Studio Match Portal. |
| [04 — Cart UX & Touchscreen](docs/04-cart-ux-and-touchscreen.md) | High-Contrast Starfield UI states, Active Match Session state machine, and Driver Station browser view. |
| [06 — Testing & Windows 11 Deployment](docs/06-testing-and-deployment.md) | Automated unit/chaos/Playwright E2E tests, local sandbox, bench rehearsal, official GitHub Releases, and Pit/Cart OTA updates. |
| [07 — Cart Hardware Requirements & Cabling](docs/07-cart-hardware-and-bom.md) | Hardware specifications, port allocation, ThinkPad X12 Gen 1 debrief laptops, and physical cable-flow diagrams. |
| [08 — Competition Operator Quick Reference](docs/08-operator-quick-reference.md) | **Printable 1-page laminated card** for Pit, Cart, and Debrief competition operators. |
| [TBA Deprecation & Hardware Notes](docs/tba-deprecation-and-hardware-notes.md) | Rationale for retiring The Blue Alliance UI dependency in favor of operator-driven routing. |
| [Web Portal Setup Guide](web-portal/SETUP.md) | Building the DogLog Studio Match Portal, configuring Google Shared Drive read-only access, deploying to Cloudflare Pages, and linking a Wix DNS `CNAME`. |
| [Mock Test Runbook](mock-test/README.md) | Running an offline hardware-in-the-loop bench test with a real roboRIO and Pit PC (plus [Flight-Crew Drill Runbook](mock-test/FLIGHT-CREW-DRILL-RUNBOOK.md)). |

## Development, Testing & Releases

Run the full CI verification suite locally:

```powershell
ruff check shared cart-hub/backend pit-agent debrief-agent tools tests e2e
pytest shared/tests cart-hub/backend/tests pit-agent/tests debrief-agent/tests tests -v
```

Build the frontends, verify Field Recorder (`Node.js 20+`), and run Playwright browser E2E tests:

```powershell
cd cart-hub/frontend; npm ci; npm run build
cd ../../pit-agent/dashboard; npm ci; npm run build
cd ../../debrief-agent/player; npm ci; npm run build
cd ../../web-portal; npm ci; npm run test:api; npm run build
cd ../field-recorder; npm run check; npm test; npm run test:smoke
cd ../e2e; npm ci; npx playwright test
```

> [!NOTE]
> `field-recorder`'s `npm run test:smoke` requires `ffmpeg` and `ffprobe` (with `libx264`) on `PATH`.

Cut and tag an official GitHub Release (runs checks, bumps versions, tags `vX.Y.Z`, and optionally pushes to trigger `.github/workflows/release.yml`), or build a release zip locally:

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\cut-release.ps1 -Version X.Y.Z
powershell -ExecutionPolicy Bypass -File .\deploy\build-release.ps1 -Version X.Y.Z -DownloadTools
```
