# 05 — Implementation Roadmap & Repository Layout

This roadmap breaks the Team 118 workflow into **5 independent, testable phases** so each stage can be validated on a dev machine and real hardware well before competition.

---

## 1. Confirmed Team 118 Configuration Baseline

| Parameter | Locked Value |
| :--- | :--- |
| **FRC Team Number** | **118** (Subnet `10.1.18.0/24`, roboRIO `10.1.18.2`, Cart Hub `eth-robot` `10.1.18.50`) |
| **Robot Logging Format** | Strictly **WPILib `DataLogManager` `.wpilog`** (`FRC_YYYYMMDD_HHMMSS[_<EVENT>_<P\|Q\|E><N>].wpilog`) — no AdvantageKit, no CTRE `.hoot` |
| **Limelights** | Configurable list in `config.yaml` (e.g., `10.1.18.11+` or mDNS `limelight-*.local:5801`) |
| **Cart PC OS & Screen** | **Ubuntu 24.04 LTS Server**; hardware & screen TBD (responsive UI for 7"–12" landscape touchscreens) |
| **Field Video Ingestion** | All adapters supported behind a unified `MediaIngestAdapter` (Android ADB, SD/USB SSD, iPad `ifuse`, HTTP upload) |
| **Pit Computer OS** | **Windows 11** |
| **Cloud Storage** | **Google Shared Drive** (`rclone` native `team_drive` support) |
| **Team Website / Portal Hosting** | Main site on **Wix** → Web AdvantageScope Portal hosted on **Cloudflare Pages + Workers** mapped via Wix DNS `CNAME` (`logs.<team-domain>`), accompanied by a self-contained `web-portal/SETUP.md` installation guide |

---

## 2. Proposed Monorepo Structure

```text
pit-advantagescope/
├── README.md
├── docs/                           # Architecture, workflow, UX & roadmap documentation
├── shared/                         # Shared Python schemas (manifest.json, WPILib log parser, hashing)
│   └── frc_match_core/
├── cart-hub/                       # Runs on Robot Cart Mini-PC (Ubuntu 24.04 LTS)
│   ├── backend/                    # FastAPI + asyncio workers (roboRIO, Limelight, Media, Shuttle)
│   ├── frontend/                   # React + TypeScript + Tailwind responsive touchscreen kiosk UI
│   └── system/                     # systemd units, udev rules, Cage kiosk launcher, netplan (10.1.18.50)
├── pit-agent/                      # Runs on Windows 11 Pit Computer
│   ├── agent/                      # mDNS Cart sync, Windows Shuttle SSD watcher, FFmpeg, rclone Shared Drive queue
│   ├── dashboard/                  # Local pit status web UI (http://localhost:8090)
│   └── windows/                    # Windows Task Scheduler installer & AdvantageScope launcher helpers
├── web-portal/                     # Team 4414-style AdvantageScope Lite Web Wrapper (Wix + Cloudflare)
│   ├── portal-ui/                  # Mobile-friendly Event/Match selector + HTML5 Video + AS Lite build
│   ├── functions/                  # Cloudflare Pages Functions API (Google Shared Drive Service Account / R2)
│   ├── wrangler.toml               # Cloudflare Pages/Workers configuration
│   ├── .env.example                # Required secrets & configuration template
│   └── SETUP.md                    # Complete, self-contained installation & Wix DNS setup guide
└── tools/                          # Mock roboRIO SFTP, mock Limelight HTTP, & mock media simulators
```

> [!TIP]
> **Why `tools/` Simulators Matter:** Building lightweight mock servers (a fake SFTP roboRIO serving real Team 118 `.wpilog` files and a fake HTTP Limelight serving sample `.avi` clips) lets us test the **entire** Cart → Shuttle → Windows 11 Pit PC → Google Shared Drive → Web Portal pipeline on a single dev laptop without needing the physical robot or cart hardware yet!

---

## 3. Phased Build Plan

### Phase 1 — Core Data Model & Local Simulators (Can Start Immediately!)
- Build `shared/frc_match_core`:
  - Pydantic/dataclass models for `manifest.json` and Match Bundles.
  - Exact WPILib `DataLogManager` filename parser (`FRC_YYYYMMDD_HHMMSS[_<EVENT>_<P|Q|E><N>].wpilog`) with multi-log-per-match support (e.g., `TXHOU1_Q23` reboot pairs) and UTC timestamp handling.
  - Atomic streaming file writer (`.part` + live SHA-256 + `os.replace`) and SQLite deduplication ledger.
- Build `tools/` local simulators (mock roboRIO SFTP server + mock Limelight `:5801` Rewind API) and run automated pytest verification against your real log directory structure (`TXCLE`, `TXHOU`, `TXMAN`, `TXCL2`, `TXHOU1`, `CODE`, off-FMS logs, and ~240 MB files).

### Phase 2 — Cart Hub Backend + Responsive Touchscreen Kiosk UI
- Implement `cart-hub/backend`:
  - `RobotLogWorker` (SFTP to `10.1.18.2` `/U/logs` & `/home/lvuser/logs`)
  - `LimelightWorker` (HTTP `/recording-list` + flush-stability wait + parallel `/recording/<file>`)
  - `MediaIngestWorker` with all pluggable adapters (**Android Pre-Authorized ADB**, **SD/USB Mass Storage**, **iPad `ifuse`**, and **HTTP upload**)
  - `ShuttleMirrorWorker` (continuous atomic mirror to `FRC_SHUTTLE` exFAT SSD + safe eject)
  - FastAPI REST + WebSocket status server + Driver Station download page (`http://10.1.18.50:8080/ds`).
- Build `cart-hub/frontend` responsive touchscreen kiosk UI implementing [04 — Cart UX & Touchscreen Design](04-cart-ux-and-touchscreen.md).
- Package Ubuntu 24.04 provisioning scripts (`cart-hub/system`: `netplan` dual-NIC template for `10.1.18.50`, `rfkill`, `udev` rules, ADB key persistence, `cage` + Chromium kiosk `systemd` service).

### Phase 3 — Windows 11 Pit Agent & Google Shared Drive Sync
- Implement `pit-agent` tailored for **Windows 11**:
  - Auto-discover Cart Hub on Pit LAN via `zeroconf` (mDNS) and pull missing bundles over HTTP into `C:\FRC_MatchData\`.
  - Auto-detect `FRC_SHUTTLE` USB SSD across Windows drive letters (`D:\`–`Z:\`) and pull missing bundles via the exact same ingestion pipeline.
  - Background `ffmpeg.exe` worker transcoding Limelight `.avi` → browser-friendly `.mp4`.
  - Priority `rclone.exe` upload queue to Team 118's **Google Shared Drive** (`.wpilog` → Field Video → Limelight clips) with retry & progress tracking.
  - Local Pit Dashboard (`http://localhost:8090`) with 1-click open in Windows Desktop AdvantageScope.

### Phase 4 — Web / Mobile AdvantageScope Portal + `SETUP.md`
- Build pipeline for **AdvantageScope Lite (`ASCOPE_DISTRIBUTION=LITE`)**.
- Build `web-portal` wrapper:
  - Responsive Match Browser (Event → Match list, supporting multi-log reboot matches).
  - Embedded **AdvantageScope Lite** `.wpilog` viewer + tabbed / side-by-side **HTML5 Video Player** for field-side and transcoded Limelight clips.
  - **Cloudflare Pages Functions** backend streaming directly from Team 118's Google Shared Drive via read-only Service Account (with optional R2 cache support) and proper CORS/Range headers.
- Author `web-portal/SETUP.md` as a complete, standalone, step-by-step installation guide covering build, Google Service Account permissions, Cloudflare deployment, Wix DNS `CNAME` configuration, and verification tests.

### Phase 5 — Competition Dress Rehearsal & Failure-Mode Testing
Run realistic pit/hallway drills once hardware is assembled:
- **Cable-yank test:** Unplug Robot Ethernet, Media USB, and Pit Ethernet mid-transfer; verify zero corrupt files and clean auto-resume.
- **Zero-tap media test:** Verify selected media rig offloads automatically with zero taps on the tablet/camera.
- **Large log & reboot-duplicate test:** Transfer a 240+ MB `.wpilog` alongside a duplicate-match reboot pair (`TXHOU1_Q23`) and verify both files commit intact.
- **Fast-turnaround Shuttle drill:** Eject `FRC_SHUTTLE` SSD from Cart, plug into Windows 11 Pit PC, verify automatic ingest, return SSD to Cart.
- **Back-to-back match stress test:** Simulate 3 consecutive matches offline in transit, then dock at Pit and verify all 3 sync, upload to Google Shared Drive in priority order, and render on the live web portal.
