# Team 118 Pit AdvantageScope — Competition Match Telemetry & Media Workflow

An end-to-end, competition-hardened FRC Team 118 (Robonauts) workflow for getting **WPILib `.wpilog` telemetry logs**, **Limelight replay footage**, and **field-side match video** off the robot and cameras as fast as possible — using the **Robot Cart** as an intelligent transit data hub — and delivering everything to the **Windows 11 Pit AdvantageScope station**, **Google Shared Drive**, and a **web/mobile AdvantageScope viewer** integrated with the team's Wix domain.

---

## Core Design Principles

1. **Zero-CLI Ease of Use** — Flight crew, media leads, and pit crew should never hunt for scripts or open a terminal. Plugging in a cable triggers the workflow automatically, with unmistakable touch-friendly visual status.
2. **Fastest Possible Release of Bottleneck Hardware** — Two assets cannot wait around after a match:
   - **The Robot** must finish log/Limelight offload during the walk back to the pit so pit crew can power it down and start mechanical/electrical turnaround immediately.
   - **The Field-Side Media Tablet** must finish video offload with **zero taps on the tablet** (always trusted, no unlock/trust prompts) so the flight crew can take it straight into their post-match strategy huddle.
3. **Cart as Data Mediator** — The Robot Cart carries a dedicated computing hub (**Windows 11 ThinkCentre** or Ubuntu 24.04 LTS), wired local switch, and touchscreen (cart power/battery is handled separately and is out of scope for this software workflow). It decouples the robot and cameras from the pit network and internet.
4. **Resilient Under Competition Chaos** — Supports offline transit, sudden unplugs (atomic transfers + checksum verification), back-to-back matches (via a **Detachable Shuttle SSD** fallback when the cart can't linger in the pit), and hardware-agnostic video capture sources.
5. **FRC Rule Compliant** — Strictly **wired Ethernet and USB** on the cart and in the pit (zero rogue Wi-Fi access points or hotspots).

---

## System Overview

```mermaid
flowchart LR
    subgraph Field["Field & Transit (Robot Cart)"]
        R["Robot (roboRIO + Limelights)"] -->|Ethernet Tether| SW["Cart Gigabit Switch"]
        DS["Driver Station Laptop"] -->|Ethernet| SW
        SW -->|"NIC 1: 10.1.18.50"| HUB["Cart Computing Hub (Ubuntu + Touchscreen)"]
        CAM["Field Video (Android / SD / SSD / iPad)"] -->|"USB-C / SD Card"| HUB
        HUB <-->|"Continuous Mirror"| SSD["Detachable Shuttle SSD (exFAT)"]
    end

    subgraph Pit["Team Pit"]
        HUB -.->|"NIC 2: Pit Ethernet (Normal)"| PIT["Windows 11 Pit PC (Sync Agent + AdvantageScope)"]
        SSD -.->|"USB Sneakernet (Fast Turnaround)"| PIT
        PIT --> AS["Pit AdvantageScope Station"]
    end

    subgraph Cloud["Cloud & Stands"]
        PIT -->|"rclone (Priority Queue)"| GD["Team Google Shared Drive"]
        GD --> WEB["Web/Mobile AdvantageScope Portal (Cloudflare Pages + Wix CNAME)"]
        GD --> STANDS["Scouting / Drive Team / Mentors"]
    end
```

---

## Documentation Index

| Document | Contents |
| :--- | :--- |
| [01 — Workflow Overview](docs/01-workflow-overview.md) | Clean operational breakdown of every stage from match buzzer to stands viewing, team roles, timing targets, edge cases, and failure handling. |
| [02 — Architecture & Networking](docs/02-architecture-and-networking.md) | Dual-NIC cart LAN isolation, Team 118 `10.1.18.x` & VH-109 compatibility, ruggedized data bulkheads, real WPILib log naming, canonical match bundle directory structure, and atomic sync protocol. |
| [03 — Tech Stack](docs/03-tech-stack.md) | Complete technology stack for Ubuntu Cart OS, Kiosk UI, Ingestion Daemons (WPILib `.wpilog`, Limelight, multi-adapter Media Ingest), Shuttle SSD, Windows 11 Pit Agent, Google Shared Drive (`rclone`), and the Wix-compatible Cloudflare Pages/Workers Web AdvantageScope portal. |
| [04 — Cart UX & Touchscreen Design](docs/04-cart-ux-and-touchscreen.md) | Responsive touchscreen kiosk layout, wireframes, state machine, auto-pull log detection logic, anonymous video-to-match pairing, and safe-eject flows. |
| [05 — Implementation Roadmap](docs/05-implementation-roadmap.md) | Locked-in Team 118 configuration, proposed monorepo directory layout, 5-phase build plan, and competition testing strategy. |
| [06 — Testing & Windows 11 Deployment](docs/06-testing-and-deployment.md) | Zero-hardware local sandbox, competition chaos tests, mock-hardware pit rehearsal, and atomic Windows 11 deployment/rollback toolkit. |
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

### 4. Windows 11 Production Packaging & Deployment
```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\build-release.ps1 -Version 1.0.0
powershell -ExecutionPolicy Bypass -File .\deploy\provision-cart-win11.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Role Cart -Package .\releases\team118-pit-advantagescope-1.0.0.zip
```
See [06 — Testing & Windows 11 Deployment](docs/06-testing-and-deployment.md) for full details.

---

## Status

- **Implemented & Verified:** Core shared library (`shared/`), hardware simulators (`tools/`), Cart Hub backend + responsive touchscreen UI + Ubuntu provisioning (`cart-hub/`), Windows 11 Pit Sync Agent + dashboard + Task Scheduler installer (`pit-agent/`), Cloudflare Pages + Wix Web AdvantageScope wrapper + `SETUP.md` (`web-portal/`), and end-to-end integration tests (`tests/`).
