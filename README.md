# Team 118 Pit AdvantageScope — Competition Match Telemetry & Media Workflow

An end-to-end, competition-hardened FRC Team 118 (Robonauts) workflow for getting **WPILib `.wpilog` telemetry logs**, **CTRE `.hoot` logs**, **Driver Station logs**, **Limelight rewind footage**, and **field-side match video** off the robot, driver station, and cameras as fast as possible — using the **Robot Cart** as an intelligent transit data hub and debrief distribution station — and delivering everything to the **Pit Computers (AdvantageScope + Post-Match Debrief App)**, **Google Shared Drive** (our central database), and a **web/mobile AdvantageScope Lite portal** on the team's domain.

---

## Quick Install on Any Windows 11 Pit or Cart PC

Every official GitHub Release ships a **self-contained Windows 11 bundle** (built React UIs + offline Python wheelhouse + standalone **Python 3.12** + **WinSW** service wrapper). Target PCs need **no Python, no Conda, no Node.js, and no Git** — just internet access to pull the release.

Open **PowerShell as Administrator** on the Pit PC or Cart PC and run one of the commands below to launch the interactive **Setup Wizard**:

### Option 1 — Using GitHub CLI (`gh`, recommended for private repo)
*(One-time login: `winget install GitHub.cli`, then `gh auth login`)*
```powershell
$p="$env:TEMP\team118-install.ps1"; gh api repos/lukalyc/pit-advantagescope/contents/install.ps1 -H "Accept: application/vnd.github.raw" | Set-Content $p -Encoding UTF8; & $p
```

### Option 2 — Pure Built-in PowerShell (zero tools installed)
*(Uses a read-only fine-grained GitHub Personal Access Token with `Contents: Read` on this repo; the wizard can save it encrypted with Windows DPAPI so future 1-click updates never ask again)*
```powershell
$t=Read-Host "GitHub Token" -AsSecureString; $env:GITHUB_TOKEN=[Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($t)); $p="$env:TEMP\team118-install.ps1"; irm "https://api.github.com/repos/lukalyc/pit-advantagescope/contents/install.ps1" -Headers @{Authorization="Bearer $env:GITHUB_TOKEN";Accept="application/vnd.github.raw"} -OutFile $p; & $p
```

### What the Setup Wizard Does Automatically
1. **Downloads & verifies** the latest official GitHub Release zip + SHA-256 checksum.
2. **Walks you through configuration** — choose **Pit Station** or **Cart Hub**, pick your wired Ethernet adapter from a numbered list (`10.1.18.240` / `10.1.18.250`), configure Google Shared Drive, auto-detect AdvantageScope Desktop, and optionally install `rclone` / `ffmpeg` via `winget`.
3. **Installs & starts the background service** in `C:\Team118\current` using its own bundled Python 3.12 venv (with instant 3-second rollback to `previous.txt`).
4. **Creates Desktop & Start Menu shortcuts** (`Team 118 Pit AdvantageScope`):
   - **Desktop:** Pit Dashboard / Cart Hub app shortcut + Match Archive folder
   - **Start Menu:** Dashboard, Match Archive, **Update to Latest Release**, **Setup Wizard & Reconfigure**, **Run Health Check**, and **Uninstall**

> **Updating later:** Just open **Start Menu → Team 118 Pit AdvantageScope → Update to Latest Release** (preserves all configs and match data).
>
> **Offline USB install:** Pass `-Package .\team118-pit-advantagescope-<version>.zip` to `install.ps1`.

---

## Publishing an Official GitHub Release

CI (`.github/workflows/ci.yml`) runs Ruff, Pytest, frontend builds, and PowerShell 5.1 syntax checks on every push/PR. Official releases are built, smoke-tested, and published automatically by `.github/workflows/release.yml` whenever a `v*` tag is pushed (or manually from the GitHub Actions UI):

```powershell
# Runs local checks, bumps package versions, tags v1.0.0, and pushes to trigger GitHub Releases:
powershell -ExecutionPolicy Bypass -File .\tools\cut-release.ps1 -Version 1.0.0
```

> **GitHub Pages Download Portal:** `.github/workflows/pages.yml` builds a download & quick-install page from `docs-site/` on every release. To enable it in GitHub: **Settings → Pages → Build and deployment → Source: GitHub Actions** *(note: GitHub Pages on a private repo requires GitHub Pro/Team/Enterprise; GitHub Releases and the CLI/PowerShell installers above work on all plans including Free)*.

---

## Core Design Principles

1. **Zero-CLI Ease of Use** — Flight crew, media leads, and pit crew should never hunt for scripts or open a terminal. Plugging in a cable triggers the workflow automatically, with unmistakable touch-friendly visual status.
2. **Fastest Possible Release of Bottleneck Hardware** — Multiple assets cannot wait around after a match:
   - **The Robot** must finish log (`.wpilog`, `.hoot`) and Limelight rewind offload during the walk back to the pit so pit crew can power it down and start mechanical/electrical turnaround immediately.
   - **The Field-Side Media Tablet** (likely a GoPro streaming through a video capture card to an Android or Windows tablet) must finish video offload rapidly, ideally with match-number labeling from a custom Android app so the Cart PC knows the exact match immediately.
   - **Cart Debrief Devices (2–3 iPads / Tablets)** are housed on the cart, automatically receive the matched field video and key log data (e.g., battery voltage) from the Cart PC, and light up a touchscreen notification when ready to be unplugged for the flight crew's post-match debrief.
3. **Cart as Data Mediator** — The Robot Cart carries a **Lenovo ThinkCentre M80q Tiny** computing hub (Intel Core i5-10500T, 16 GB RAM, 512 GB SSD, Windows 11 Pro), wired Gigabit switch, and touchscreen (cart power/battery is handled separately; when docked in the pit, pit power and Ethernet are plugged into the cart). Once the cart offloads all data to the Pit PC, the cart's ferrying job is complete.
4. **Resilient Under Competition Chaos** — Supports offline transit, sudden unplugs (atomic transfers + checksum verification), back-to-back matches (via a **Detachable Shuttle SSD** fallback when the cart can't linger in the pit), and hardware-agnostic video capture sources.
5. **Pit Dual-Monitor Async Workflow & Central Google Drive Database** — The pit uses 1–2 linked computers driving two asynchronous monitors: one for **AdvantageScope** (`.wpilog`, `.hoot`, DS logs, video) and one for a **mentor-developed Post-Match Debrief & Battery Analytics App** (replacing the team's 22-attribute Google Sheet and attaching log-derived metrics like battery internal resistance). A minimal sync service uploads all local pit data to **Google Drive** whenever internet access is available.
6. **FRC Rule Compliant** — Strictly **wired Ethernet and USB** on the cart for robot/device transfers (zero rogue Wi-Fi access points or hotspots).

---

## System Overview

```mermaid
flowchart LR
    subgraph Field["Field & Transit (Robot Cart)"]
        R["Robot (roboRIO + Limelights)<br/>.wpilog, .hoot, Limelight Rewind"] -->|Ethernet Tether| SW["Cart Gigabit Switch"]
        DS["Driver Station Laptop<br/>DS Logs (.dslog/.dsevents)"] -->|Ethernet| SW
        SW -->|"Single Onboard GbE<br/>10.1.18.250"| HUB["Cart Computing Hub + Touchscreen"]
        CAM["Field Camera Rig<br/>(GoPro + Capture Card -> Android/Win Tablet)"] -->|"USB-C / SD"| HUB
        HUB -->|"Auto-Push Video + Logs"| DEBRIEF["2-3 Cart Debrief iPads / Tablets<br/>(Flight Crew Post-Match Debrief)"]
        HUB <-->|"Continuous Mirror"| SSD["Detachable Shuttle SSD (exFAT)"]
    end

    subgraph Pit["Team Pit (Pit Power + Flat 10.1.18.0/24 Ethernet)"]
        SW -.->|"Pit Ethernet Uplink"| PIT["Pit Computer(s) — Local Archive<br/>10.1.18.240 (No Gateway)"]
        SSD -.->|"USB Sneakernet (Fallback)"| PIT
        PIT --> AS["Monitor 1: AdvantageScope<br/>(.wpilog, .hoot, Video)"]
        PIT --> DEBRIEF_APP["Monitor 2: Flight Crew Debrief App<br/>(22-Attr Log + Battery DB)"]
        PIT -->|"Minimal Sync UI (When Online)"| GD["Google Shared Drive<br/>(Central Database)"]
    end

    subgraph Cloud["Cloud & Stands"]
        GD --> WEB["AdvantageScope Lite Web Portal<br/>(Team Domain + Raw File Downloads)"]
        GD --> STANDS["Students / Mentors in Stands<br/>(Phone, Tablet, Laptop)"]
    end
```

---

## Documentation Index

| Document | Contents |
| :--- | :--- |
| [01 — Workflow Overview](docs/01-workflow-overview.md) | Clean operational breakdown of every stage from match buzzer to stands viewing, team roles, timing targets, edge cases, and failure handling. |
| [02 — Architecture & Networking](docs/02-architecture-and-networking.md) | Single-NIC flat `10.1.18.0/24` cart/pit LAN, static IP map & VH-109 rules, ruggedized data bulkheads, real WPILib/CTRE/DS log naming, canonical match bundle structure, and atomic sync protocol. |
| [03 — Tech Stack](docs/03-tech-stack.md) | Complete technology stack for the Cart, ingestion (`.wpilog`, `.hoot`, DS logs, Limelight, field video + custom Android labeling app), debrief devices, Shuttle SSD, Windows 11 Pit Agent + Drive sync, the mentor Post-Match Debrief & Battery App, and the Web AdvantageScope Lite portal. |
| [04 — Cart UX & Touchscreen Design](docs/04-cart-ux-and-touchscreen.md) | Responsive touchscreen kiosk layout, wireframes, state machine, auto-pull log detection logic, anonymous video-to-match pairing, and safe-eject flows. |
| [05 — Implementation Roadmap](docs/05-implementation-roadmap.md) | Locked-in Team 118 configuration, proposed monorepo directory layout, 5-phase build plan, and competition testing strategy. |
| [06 — Testing & Windows 11 Deployment](docs/06-testing-and-deployment.md) | Zero-hardware local sandbox, competition chaos tests, mock-hardware pit rehearsal, and atomic Windows 11 deployment/rollback toolkit. |
| [07 — Cart Hardware, BOM & Debrief Devices](docs/07-cart-hardware-and-bom.md) | Confirmed Lenovo ThinkCentre M80q Tiny Cart PC specs, port map, required additional cart hardware (8-port switch, touchscreen, powered USB/PD hub, bulkheads, cables), and Lenovo-preferred flight crew debrief device recommendations. |
| [Web Portal Setup Guide](web-portal/SETUP.md) | Self-contained setup and deployment guide for Google Shared Drive Service Account, AdvantageScope Lite build, Cloudflare Pages, and Wix DNS `CNAME`. |

---

## Local Development & Quickstart (Conda)

### 1. Create the Conda Environment & Install Packages
```powershell
conda env create -f environment.yml
conda activate pit-advantagescope
pip install -e ./shared
pip install --no-deps -e ./cart-hub/backend
pip install --no-deps -e ./pit-agent
```

### 2. Run Automated Tests
```powershell
pytest shared/tests cart-hub/backend/tests pit-agent/tests tests -v
ruff check shared cart-hub/backend pit-agent tools tests
```

### 3. Run Locally with the 1-Command Sandbox
```powershell
powershell -ExecutionPolicy Bypass -File .\tools\run_sandbox.ps1
# In another terminal, drop a simulated match:
python -m tools.sandbox_ctl drop-match Q42 --with-video --with-limelight
```

*(Manual alternative: launch `tools.mock_roborio_sftp`, `tools.mock_limelight_http`, `cart_hub.app`, `pit_agent.app`, and `web-portal` individually.)*

### 4. Local Self-Contained Release Build (Manual / Offline)
```powershell
# Builds the same self-contained zip (bundled Python 3.12 + WinSW + wheels + frontends) locally:
powershell -ExecutionPolicy Bypass -File .\deploy\build-release.ps1 -Version 1.0.0 -DownloadTools
# Test/install locally from the offline zip via the Setup Wizard:
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Package .\releases\team118-pit-advantagescope-1.0.0.zip
```
See [06 — Testing & Windows 11 Deployment](docs/06-testing-and-deployment.md) for full details.

---

## Status

- **Implemented & Verified:** Core shared library (`shared/`), hardware simulators (`tools/`), Cart Hub backend + responsive touchscreen UI + Ubuntu provisioning (`cart-hub/`), Windows 11 Pit Sync Agent + dashboard + Task Scheduler installer (`pit-agent/`), Cloudflare Pages + Wix Web AdvantageScope wrapper + `SETUP.md` (`web-portal/`), and end-to-end integration tests (`tests/`).
