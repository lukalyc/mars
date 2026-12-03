# 03 — Recommended Tech Stack

This stack optimizes for **competition reliability**, **fast transfers**, **low maintenance**, and **approachability for an FRC student software team**. Every component runs offline-first and avoids fragile OS-specific magic.

---

## Summary Matrix

| Layer | Recommended Technology | Rationale |
| :--- | :--- | :--- |
| **Cart Hardware** | **Lenovo ThinkCentre M80q Tiny (Gen 1)** — Intel Core i5-10500T (2.3 GHz), 16 GB RAM, 512 GB SSD, Intel UHD 630, Single Onboard GbE (`10.1.18.250`) + 11.6" Metal Capacitive Touchscreen | Confirmed cart machine (7.2" × 7.0" × 1.4" USFF); single onboard RJ45 eliminates USB NIC failure points. See [07 — Cart Hardware & BOM](07-cart-hardware-and-bom.md). |
| **Cart OS** | **Windows 11 Pro** (preinstalled on M80q; **Ubuntu 24.04 LTS Server** also supported) | Matches existing Windows 11 deployment scripts (`deploy/provision-cart-win11.ps1`) and Pit PC ecosystem; Wi-Fi & Bluetooth disabled in BIOS/OS. |
| **Cart Kiosk Display** | **Cage** (Wayland single-app kiosk compositor) + **Chromium (`--kiosk`)** | Launches directly into fullscreen touch UI on boot — no desktop taskbar, no window chrome, impossible for crew to accidentally minimize or break. |
| **Cart Backend Daemon** | **Python 3.12+ (`FastAPI` + `uvicorn` + `asyncio` + `SQLite`)** | Easy for students to maintain; async concurrency handles Robot SFTP, Limelight HTTP, Media USB/SD, Shuttle mirroring, and WebSocket UI updates simultaneously. |
| **Cart & Pit Frontend UI** | **React + TypeScript + Vite + Tailwind CSS** | Responsive touch UI (`1024×600` to `1920×1080`) served by FastAPI over localhost and accessible from the Driver Station browser (`http://10.1.18.250:8080`). |
| **Robot Log Pull** | **`asyncssh` (SFTP)** over Cart LAN (`lvuser@10.1.18.2`) | Native non-blocking Python SFTP pulling WPILib `.wpilog` and CTRE `.hoot` files from `/U/logs` and `/home/lvuser/logs`. |
| **Limelight Pull** | **`httpx` (Async HTTP streaming)** to Limelight REST API (`:5801`) | Streams `/recording-list` and `/recording/<file>` directly from all configured Limelights in parallel. |
| **Field Video Ingest** | **Pluggable `udev` Adapter Layer**: Android Pre-Authorized ADB + Mass Storage/SD (`udisks2`) + iPad (`libimobiledevice`/`ifuse`) + HTTP Upload | Keeps **all** hardware paths supported cleanly while Android ADB & SD/SSD deliver strict **100% zero-tap** operation. |
| **Shuttle SSD** | **Rugged USB 3.2 Gen 2 NVMe SSD** (e.g., SanDisk Extreme Portable / Crucial X9 Pro — no Samsung per team policy) formatted **exFAT**, labeled `FRC_SHUTTLE` | Cross-platform (Cart ↔ Windows 11 Pit PC), 500–900 MB/s transfers, zero driver setup. |
| **Pit PC Sync Agent** | **Python (`pit-agent` — Windows 11 First-Class)** + local web status dashboard (`http://localhost:8090`) | Built natively for the team's **Windows 11** Pit PC: mDNS Cart sync, Windows drive-letter `FRC_SHUTTLE` auto-ingest, Task Scheduler auto-start, and 1-click AdvantageScope launch. |
| **Media Post-Processing (Pit PC)** | **FFmpeg** (Windows binary) | Runs in the background on the Pit PC (never slows down the Cart!): transcodes Limelight MJPEG `.avi` → browser/mobile-friendly H.264 `.mp4`. *(`.hoot` logs may optionally be converted to `.wpilog` here for web viewing — TBD.)* |
| **Google Shared Drive Upload** | **`rclone.exe`** (configured with native `team_drive` Shared Drive support) | Battle-tested resumable uploads to Team 118's **Google Shared Drive** with 3-tier priority ordering (`.wpilog` first, video second). |
| **Driver Station Log Ingest** | DS → Cart transfer over Cart LAN (pull from DS log folder `C:\Users\Public\Documents\FRC\Log Files\`, or DS-side push agent — TBD) | Captures `.dslog` / `.dsevents` alongside robot logs. |
| **Robot `.hoot` Logs** | Same SFTP worker as `.wpilog` (CTRE Phoenix log directory) | Pull every available robot log source. |
| **Field Camera Rig (Likely)** | GoPro → video capture card → Android or Windows tablet, plus **custom Android match-labeling app** | App tags the match number before/after recording so the Cart knows the match on ingest. |
| **Cart Debrief Devices** | 2–3 iPads / Android tablets docked over USB; **viewer app TBD (open question)** | Flight crew post-match debrief (video + key logs like battery voltage). |
| **Pit Debrief App (Monitor 2)** | **Mentor-developed** (not built in this repo; documented only) | Replaces the 22-attribute post-match debrief Google Sheet and adds log-linked battery analytics. |
| **Pit Drive Sync UI** | Optional, bare-bones status UI for the sync agent | Shows online/offline, sync status, speed, ETA only. |
| **Web/Mobile AdvantageScope** | **AdvantageScope Lite (`ASCOPE_DISTRIBUTION=LITE`)** + Match Portal Wrapper on **Cloudflare Pages + Workers**, attached to the **Wix** site via a DNS `CNAME` subdomain (`logs.<team-domain>`) | Zero server maintenance ($0 free tier), fully compatible with Wix domains, native `.wpilog` playback + HTML5 video player, delivered with a self-contained `SETUP.md` installation guide. |

---

## Detailed Component Breakdown

### 1. Cart OS & Kiosk Runtime
- **OS:** **Ubuntu 24.04 LTS Server** (minimal install — no GNOME/KDE bloat).
- **Disabled Services:** `unattended-upgrades` disabled during competition season; `rfkill block wifi bluetooth` enforced via a `systemd` boot unit.
- **Display Stack:** `cage` (Wayland kiosk compositor) launched automatically on `tty1` via `systemd` auto-login, starting Chromium in kiosk mode pointed at `http://localhost:8080`:
  ```bash
  cage -- chromium --kiosk --noerrdialogs --disable-infobars \
    --disable-pinch --overscroll-history-navigation=0 \
    --touch-events=enabled http://localhost:8080
  ```
- **Watchdog:** `systemd` automatically restarts the Cart backend or Chromium within 1 second if anything crashes.

---

### 2. Cart Hub Backend (`cart-hub`)
Built in **Python 3.12+** using `asyncio` so every I/O pipeline runs concurrently without blocking the touchscreen UI:

- **API & Realtime State:** `FastAPI` + WebSocket (`/ws/status`) broadcasting live transfer percentages, speeds (MB/s), ETAs, and device states at ~5–10 Hz to the touchscreen (and to any connected Driver Station browser).
- **Persistence:** `SQLite` (`aiosqlite`) storing:
  - Ingested file ledger (source ID, original filename, size, mtime, SHA-256) to guarantee zero duplicate downloads.
  - Active Event & Match Sessions.
  - Shuttle SSD & Pit sync queues.
- **Network Advertisement:** `zeroconf` advertises `_frc-carthub._tcp.local.` on the Cart Hub's wired interface (`10.1.18.250`) so the Pit PC discovers the cart automatically within 1–2 seconds of plugging in Pit Ethernet (with static `10.1.18.250:8080` direct fallback).
- **Sync Server Endpoint:** Exposes a high-speed HTTP bundle API (`GET /api/bundles`, `GET /api/bundles/{id}/files/{path}`) with HTTP Range support so the Pit PC, Ethernet-docked debrief tablets, and Driver Station can pull match bundles at full Gigabit speed (~100 MB/s) over the shared `10.1.18.0/24` wired switch.

---

### 3. Robot Log & Limelight Ingestion Workers

#### A. Robot Log Worker (`asyncssh`)
- **Discovery Loop:** Lightweight TCP probe on `10.1.18.2:22` (every 1.5s while disconnected; optional fallback to `roborio-118-frc.local` and USB `172.22.11.2`).
- **Log Locations Scanned (in priority order):**
  1. `/U/logs` (and `/media/sda1/logs`) — where WPILib `DataLogManager` writes when a USB stick is installed in the roboRIO.
  2. `/home/lvuser/logs` — internal roboRIO fallback.
- **Smart "Latest Match Log" Detection (Calibrated to Real Team 118 Logs):**
  - Targets WPILib `DataLogManager` `.wpilog` files for match identification (UTC timestamps), and also pulls CTRE `.hoot` logs and any other available robot log sources into the same bundle:
    - **With FMS:** `FRC_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog` (e.g., `FRC_20260329_143001_TXMAN_Q42.wpilog`, `FRC_20260321_195500_TXHOU_E11.wpilog`, `FRC_20260409_190741_CODE_P6.wpilog`).
    - **Without FMS:** `FRC_YYYYMMDD_HHMMSS.wpilog` (e.g., `FRC_20260320_140215.wpilog`).
  - Filters out tiny incomplete boot stubs (< 50 KB) unless manually selected. Real match logs are typically **25–245 MB**.
  - Sorts by modification time (newest first), skips files already verified in the SQLite ledger, and auto-downloads **all unsynced FMS match logs** from the current competition day — including **multiple logs sharing the same match ID** (e.g., `FRC_20260626_213946_TXHOU1_Q23.wpilog` + `FRC_20260626_214023_TXHOU1_Q23.wpilog` after a mid-match reboot!).
  - **Future-Proofing:** Structured behind a `RobotLogAdapter` interface so adding **WPILib Systemcore** (2027+) later is just a new adapter class.

#### B. Limelight Worker (`httpx`)
- **Configuration:** Configurable list of Limelights in `config.yaml` (e.g., `limelight-front` at `10.1.18.11:5801`, `limelight-back` at `10.1.18.12:5801`, or mDNS `limelight-*.local:5801`).
- **API Integration:**
  1. Polls `GET /recording-list` (with fallback to `GET /videolist`).
  2. **Flush-Stability Check:** Right after a match ends, a Limelight may still be flushing its RAM rewind buffer to disk. If the newest recording's byte size is still increasing across two consecutive 1.5s polls (or within a short post-connect grace window), the worker waits until the size stabilizes before downloading.
  3. Downloads `.avi`, `_manifest.jsonl`, and optional `_bootlog.txt.gz` via `GET /recording/<filename>` concurrently across Limelights — **in parallel** with the roboRIO `.wpilog` SFTP transfer.

---

### 4. Hardware-Agnostic, Zero-Tap Field Video Ingest (`MediaIngestAdapter`)

Because the exact camera/tablet hardware is not finalized yet, **all four ingestion adapters are built and supported cleanly** behind a unified `MediaIngestAdapter` interface triggered by Linux `udev`.

| Priority | Source Hardware | Linux Driver / Method | Typical Transfer Time (500 MB clip) | Zero-Tap Notes |
| :--- | :--- | :--- | :--- | :--- |
| **1 (Recommended Tablet)** | **Android Tablet via USB-C 3.2** | `udev` + **Pre-Authorized ADB** (`adb pull` + optional Kotlin companion app) | **4 – 12 seconds** | **100% Zero-Tap (Even Screen Off!).** Set screen lock to `None/Swipe`, pre-authorize Cart Hub's persistent RSA key (`~/.android/adbkey`), and disable ADB timeout. |
| **2 (Zero-OS Hardware)** | **GoPro SD Card** or **USB-C Recording SSD** | `udev` + `udisks2` read-only mount + Python copy | **1 – 6 seconds** | **100% Zero-Tap.** Pure block storage — no OS trust layer at all. |
| **3 (Supported Adapter)** | **iPad via USB-C** | `udev` (VID `05ac`) + `libimobiledevice` + `ifuse` (AFC) | **10 – 25 seconds** | Pre-paired in `/var/lib/lockdown`. *Caveat:* Apple's USB Restricted Mode & periodic pairing expiration can occasionally trigger a lockscreen/trust prompt after reboots or OS updates — hence Android or SD/SSD is preferred if strict zero-tap is non-negotiable. |
| **4 (Fallback)** | Any device over Cart Ethernet or local upload | Web upload endpoint on Cart UI (`http://10.1.18.250:8080/upload`) | **5 – 15 seconds** | Instant manual backup if a USB cable is damaged. |

> [!IMPORTANT]
> **Planned Custom Android Match-Labeling App (Kotlin):**
> The likely field rig is a **GoPro streaming through a video capture card into an Android (or Windows) tablet**. We intend to build our own Android app that records from the capture card and lets the media lead **label the match number before or after recording** (e.g., writing a sidecar `<clip>.match.json` with `event`, `match_type`, `match_number`). On ingest, the Cart Hub reads the label and files the clip straight into the correct match bundle, falling back to the Active Match Session only for unlabeled clips. If a Windows tablet is chosen instead, the same label sidecar convention applies.

**How only the latest clip is pulled (never the whole gallery):**
- Every adapter scans its configured video folder (e.g., `/sdcard/FRCMatchVideo/`, `DCIM/`), sorts video files (`.mp4`, `.mov`) newest-first, skips files already in the SQLite ledger, and auto-pulls new clips created within the recency window (default: **last 45 minutes**) — while still letting crew tap **`Pick Different Clip`** if needed.

---

### 5. Detachable Shuttle SSD Pipeline
- **Hardware:** Rugged IP65 USB 3.2 Gen 2 SSD (e.g., 1 TB SanDisk Extreme Portable or Crucial X9 Pro / X10 Pro), formatted **exFAT**, volume label `FRC_SHUTTLE`, with a root marker file `.frc-shuttle.json` so random flash drives are safely ignored.
- **Cart Side:**
  - `udev` mounts `FRC_SHUTTLE` at `/mnt/shuttle` with `noatime`.
  - Whenever a file commits to the Cart's internal NVMe, the Shuttle Mirror Worker queues an immediate atomic copy to `/mnt/shuttle`.
  - Tapping **`Safely Eject SSD`** on the touchscreen pauses the mirror worker, flushes buffers (`sync`), unmounts `/mnt/shuttle`, powers down the USB block device (`udisksctl power-off`), and flips the UI card to **`PULL SSD NOW`**.
- **Pit Side:**
  - `pit-agent` watches for any mounted volume containing `.frc-shuttle.json` (works on Windows drive letters `D:\`–`Z:\` and Linux `/media/`!).
  - Automatically ingests all bundles not yet present in the Pit archive, verifies hashes, and displays a green **`Safe to Eject Shuttle`** notification in the Pit Dashboard.

---

### 6. Windows 11 Pit Computer Stack (`pit-agent`)
Built first-class for the team's **Windows 11** Pit Computer:
- **Service:** Python background service registered via Windows Task Scheduler (starts automatically at login with zero console popups), serving a local Pit Dashboard at `http://localhost:8090`.
- **Dual Input Sources:**
  1. **Ethernet Cart Sync:** Listens for `_frc-carthub._tcp.local.` via mDNS (`zeroconf`) (or connects directly to `http://10.1.18.250:8080`) on the flat `10.1.18.0/24` wired switch and pulls new bundles into `C:\FRC_MatchData\`.
  2. **Shuttle SSD Sync:** Monitors Windows logical drives (`D:\`–`Z:\`) for `.frc-shuttle.json` and pulls missing bundles immediately on plug-in.
- **Background Post-Processing (Non-Blocking):**
  - **Limelight `.avi` → `.mp4`:** Runs `ffmpeg.exe -i input.avi -c:v libx264 -preset veryfast -crf 23 -movflags +faststart output.mp4` so Limelight footage is 5–10× smaller and streams natively in mobile browsers.
- **Google Shared Drive Sync (`rclone.exe`):**
  - Uses `rclone copy` pointed directly at Team 118's **Google Shared Drive** (`team_drive = <SHARED_DRIVE_ID>` configured once via `rclone config` OAuth2 or Service Account).
  - Enforces a **3-tier upload priority queue**: `.wpilog` + `manifest.json` first → Field Video → Limelight clips.
  - Optional mirror target: `rclone` can simultaneously sync web-ready artifacts to a **Cloudflare R2** bucket if desired for zero-quota video streaming.
- **Local AdvantageScope:** Standard Desktop AdvantageScope + FFmpeg installed on Windows 11; the Pit Dashboard includes a 1-click **"Open Match Folder"** and **"Open `.wpilog` in AdvantageScope"** button for every synced match!

- **Optional Sync Status UI:** If built, kept extremely minimal — only online/offline status, what is synced vs. pending, upload speed, and estimated time to finish. If the pit is offline it simply shows that it cannot sync; queued data uploads automatically when internet returns.

---

### 6b. Mentor Post-Match Debrief & Battery Analytics App (Pit Monitor 2)

> [!NOTE]
> This application is **developed by a mentor, not in this repo**. It is documented here because it is part of the end-to-end workflow and consumes the match bundles this system produces.

**Purpose:** Replace the legacy *Flight Crew & Drive Team Post-Match Debrief* Google Sheet (164 debriefs across 10 events, 22 attributes per match) with an application that also **ingests log data and attaches it to each match entry**.

**Legacy sheet attributes to carry forward (6 domains):**

| Domain | Fields |
| :--- | :--- |
| Identification & Match Context | Robot (e.g., Red / Blue / Dumper), Event, Match # (Q, Replay, R#M#) |
| Electrical & Power | Outgoing Battery #, Outgoing Battery Voltage, Battery Performance |
| Mechanical Subsystems | Drivetrain, Intake, Magazine (USA / Texas), Shooter (USA / Texas) |
| Endgame & Climb | Climb L1, Climb L3, Auto Climb (DNU = Did Not Use) |
| Autonomous & Scoring | Auton, Ferry Shoots, Shots Missed in Auto, Shots Missed in Teleop |
| Controls, Vision & Feedback | Vision, Driver Station, Notes |

**Expanded functionality beyond the sheet:**
- Pre-match entry of battery ID and starting voltage; after the match, the match's log files (`.wpilog`, `.hoot`, DS logs) are attached to that entry automatically from the pit archive.
- Log-derived metrics computed per match (e.g., **battery internal resistance**, min voltage, brownout events, current draw).
- A growing **per-battery database** across the season for battery health/cycle management.
- Goals preserved from the sheet: repair triage, recurring-failure detection, battery management, driver/tactical optimization, multi-event reliability tracking.

**Integration contract (from this repo's side):** the app reads match bundles from the Pit PC local archive (`C:\FRC_MatchData\<Season>_<Event>\<MatchID>\`) using `manifest.json` to locate files. Its own data storage and Drive sync are up to the mentor.

---

### 7. Web / Mobile AdvantageScope Portal (Wix-Compatible Architecture)

Because Team 118's main website is hosted on **Wix** (a managed website builder that does not host custom Docker/Nginx containers directly), the cleanest zero-maintenance architecture uses **Cloudflare Pages + Workers** attached to a subdomain of the Wix domain via a single DNS `CNAME` record.

#### How It Works Technically
1. **Official Web Build (100% Native for Team 118 `.wpilog`!):**
   Mechanical Advantage's `AdvantageScope` repository builds a pure static browser bundle via:
   ```bash
   ASCOPE_DISTRIBUTION=LITE npm install
   ASCOPE_DISTRIBUTION=LITE npm run build
   ```
   `.wpilog` files open natively in AdvantageScope Lite. `.hoot` logs may need conversion to `.wpilog` on the Pit PC (e.g., CTRE `owlet`) before web viewing — TBD. The portal also offers **raw file downloads** so users on any device can load files into other tools.
2. **Match Portal Wrapper (`web-portal/`):**
   Wraps AdvantageScope Lite in a mobile-friendly shell that solves Lite's two browser constraints:
   - **No desktop Video tab in Lite:** Adds a dedicated **Match & Limelight Video** HTML5 `<video>` player tab (and side-by-side desktop view) right next to the **Telemetry (AdvantageScope Lite)** view.
   - **CORS & HTTP Range streaming:** Uses **Cloudflare Pages Functions / Workers** as a thin API layer that lists matches and streams `.wpilog` and `.mp4` files with proper `CORS` and `206 Partial Content` Range headers directly from the team's **Google Shared Drive** (via a read-only Google Cloud Service Account) — or from an optional Cloudflare R2 mirror synced by `rclone`.
3. **Wix Integration (Two Simple Steps):**
   - **Primary (Recommended — Subdomain `CNAME`):** In Wix Domain DNS Settings, add one `CNAME` record pointing `logs` → `<project>.pages.dev` so the app lives natively at `https://logs.<team-domain>` with automatic HTTPS and full mobile viewport responsiveness. Add a link/button in the Wix navigation bar pointing to `https://logs.<team-domain>`.
   - **Optional:** Can also be embedded inside a Wix page via Wix's HTML iframe element if desired (though direct subdomain navigation provides the best mobile UX).
4. **Turnkey Setup Deliverable (`web-portal/SETUP.md`):**
   Everything in `web-portal/` will ship with a **self-contained, step-by-step `SETUP.md` installation guide** covering:
   - Exact prerequisites and build commands (`ASCOPE_DISTRIBUTION=LITE` + portal frontend)
   - Google Cloud read-only Service Account creation & Shared Drive permission grant
   - Cloudflare Pages + Workers deployment commands and environment variables (`.env.example`)
   - Exact Wix DNS `CNAME` record fields and post-deploy verification checklist.
