# 03 — Recommended Tech Stack

This stack optimizes for **competition reliability**, **fast transfers**, **low maintenance**, and **approachability for an FRC student software team**. Every component runs offline-first and avoids fragile OS-specific magic.

---

## Summary Matrix

| Layer | Recommended Technology | Rationale |
| :--- | :--- | :--- |
| **Cart Hardware** | **Compact Windows 11 Pro Mini-PC** (x86-64, 16 GB RAM, 512 GB SSD, Single Onboard GbE `10.1.18.250`) + 1080p Capacitive Touchscreen | Single onboard RJ45 eliminates USB NIC failure points. See [07 — Cart Hardware Requirements & Cabling](07-cart-hardware-and-bom.md). |
| **Cart OS & Kiosk** | **Windows 11 Pro** (`install.ps1` + WinSW + Edge `--kiosk`) primary; **Ubuntu 24.04 LTS Server** (`cart-hub/system/` + Cage + Chromium) alternative | Matches the Windows 11 Pit PC ecosystem while keeping Linux kiosk provisioning available in `cart-hub/system/`; Wi-Fi & Bluetooth disabled in BIOS/OS. |
| **Cart Backend Daemon** | **Python 3.12+ (`FastAPI` + `uvicorn` + `asyncio` + `SQLite`)** | Async concurrency handles Robot SFTP, Limelight HTTP, Media USB/SD, FFmpeg transcoding, Shuttle mirroring, and WebSocket UI updates simultaneously. |
| **Cart & Pit Frontend UI** | **React + TypeScript + Vite + Tailwind CSS** | Responsive touch UI (`1024×600` to `1920×1080`) served by FastAPI over localhost and accessible from the Driver Station browser (`http://10.1.18.250:8080`). |
| **Robot Log Pull** | **`asyncssh` (SFTP)** over Cart LAN (`lvuser@10.1.18.2`) | Native non-blocking Python SFTP pulling WPILib `.wpilog` and CTRE `.hoot` files from `/U/logs`, `/media/sda1/logs`, and `/home/lvuser/logs`. |
| **Limelight Pull** | **`httpx` (Async HTTP streaming)** to Limelight REST API (`:5801`) | Streams `/recording-list` and `/recording/<file>` directly from all configured Limelights in parallel. |
| **Media Transcoding (Cart Hub)** | **FFmpeg** (`CartTranscodeWorker`, `ffmpeg_enabled: true`) | Transcodes Limelight MJPEG `.avi` → browser/tablet-friendly H.264 (`yuv420p`) `.mp4` right on the Cart Hub (`pit-agent` keeps FFmpeg disabled by default as an opt-in fallback). Per-bundle manual conversion is available via `POST /api/bundles/{id}/transcode` / the Cart archive file list; the Pit dashboard has no transcode UI. |
| **Field Video Ingest** | **Pluggable `MediaIngestAdapter` Layer**: Android Pre-Authorized ADB + Mass Storage/SD + iOS (`libimobiledevice`/`ifuse`) + HTTP Upload | Keeps multiple hardware paths supported cleanly while Android ADB & SD/SSD deliver **zero-tap** operation. |
| **Shuttle SSD** | **Rugged USB 3.2 Gen 2 NVMe SSD** formatted **exFAT**, labeled `FRC_SHUTTLE` | Cross-platform (Cart ↔ Windows 11 Pit PC), high-speed transfers, zero driver setup. |
| **Pit PC Sync Agent** | **Python (`pit-agent` — Windows 11 First-Class)** + local web status dashboard (`http://localhost:8090`) | Built natively for **Windows 11**: mDNS/HTTP Cart sync, drive-letter `FRC_SHUTTLE` auto-ingest, WinSW service auto-start, and 1-click AdvantageScope launch. |
| **Google Shared Drive Upload** | **`rclone.exe`** (configured with native `team_drive` Shared Drive support) | Resumable uploads to the team's **Google Shared Drive** with 3-tier priority ordering (`.wpilog` first, field video second, Limelight clips third). |
| **Driver Station Log Ingest** | `tools/ds_log_pusher.py` + `POST /api/ds/upload` over Cart LAN | Watches `C:\Users\Public\Documents\FRC\Log Files\` for `.dslog` / `.dsevents` and pushes them to Cart Hub into the matching bundle. |
| **Robot `.hoot` Logs** | Same SFTP worker as `.wpilog` (`auto_pull_hoot_logs: true`) | Pulls every available robot log source into `robot/`. |
| **Field Video Match Tagging** | Tagged filenames (`TXMAN_Q42_...mp4`) or `<clip>.match.json` sidecar + Active Match Session fallback | Lets the Cart Hub file incoming video straight into the matching bundle without manual re-sorting. |
| **Cart Debrief Devices** | 2–3 Windows 11 x86-64 (via `tools/debrief_sync_client.py`) or Android tablets | Flight crew post-match debrief offline using Desktop AdvantageScope + synced video. |
| **Web/Mobile AdvantageScope** | **AdvantageScope Lite (`ASCOPE_DISTRIBUTION=LITE`)** + Match Portal Wrapper on **Cloudflare Pages + Workers**, attached to a **Wix** site via a DNS `CNAME` subdomain (`logs.<your-team-domain>`) | Serverless static + edge deployment compatible with Wix domains, native `.wpilog` playback + HTML5 video player, and self-contained [SETUP.md](../web-portal/SETUP.md) guide. |

---

## Detailed Component Breakdown

### 1. Cart OS & Kiosk Runtime
- **Primary (Windows 11 Pro):** `install.ps1` and `deploy/provision-cart-win11.ps1` install Cart Hub as an isolated WinSW Windows Service (`Team118-CartHub`), configure static IP `10.1.18.250/24` with no gateway, disable Wi-Fi/Bluetooth adapters, and launch Microsoft Edge in fullscreen `--kiosk` mode against `http://127.0.0.1:8080`.
- **Alternative (Ubuntu 24.04 LTS Server):** `cart-hub/system/install-ubuntu.sh` configures `systemd` services (`carthub-backend.service`, `carthub-kiosk.service` via `cage` + Chromium, and `carthub-rfkill.service`), Netplan, and `udev` rules for headless Linux deployments.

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

All four ingestion adapters are supported cleanly behind a unified `MediaIngestAdapter` interface, with cross-platform drive scanning on Windows 11 (`D:\`–`Z:\`) and Linux (`udev` / `/media` / `/run/media`).

| Priority | Source Hardware | Linux Driver / Method | Typical Transfer Time (500 MB clip) | Zero-Tap Notes |
| :--- | :--- | :--- | :--- | :--- |
| **1 (Recommended Tablet)** | **Android Tablet via USB-C 3.2** | `udev` + **Pre-Authorized ADB** (`adb pull` + optional Kotlin companion app) | **4 – 12 seconds** | **100% Zero-Tap (Even Screen Off!).** Set screen lock to `None/Swipe`, pre-authorize Cart Hub's persistent RSA key (`~/.android/adbkey`), and disable ADB timeout. |
| **2 (Zero-OS Hardware)** | **GoPro SD Card** or **USB-C Recording SSD** | `udev` + `udisks2` read-only mount + Python copy | **1 – 6 seconds** | **100% Zero-Tap.** Pure block storage — no OS trust layer at all. |
| **3 (Supported Adapter)** | **iPad via USB-C** | `udev` (VID `05ac`) + `libimobiledevice` + `ifuse` (AFC) | **10 – 25 seconds** | Pre-paired in `/var/lib/lockdown`. *Caveat:* Apple's USB Restricted Mode & periodic pairing expiration can occasionally trigger a lockscreen/trust prompt after reboots or OS updates — hence Android or SD/SSD is preferred if strict zero-tap is non-negotiable. |
| **4 (Fallback)** | Any device over Cart Ethernet or local upload | Web upload endpoint on Cart UI (`http://10.1.18.250:8080/upload`) | **5 – 15 seconds** | Instant manual backup if a USB cable is damaged. |

> [!NOTE]
> **Match-Labeling Sidecar Convention (`.match.json`):**
> `shared/frc_match_core/parser.py` accepts either a match-tagged filename (such as `TXMAN_Q42_clip.mp4`) or a companion `<clip>.match.json` sidecar containing `event_code`, `match_type`, and `match_number` (or `match_label`). On ingest, Cart Hub files labeled clips straight into the matching bundle and falls back to the Active Match Session for unlabeled clips.

**How only the latest clip is pulled (never the whole gallery):**
- Every adapter scans its configured video folder (e.g., `/sdcard/FRCMatchVideo/`, `DCIM/`), sorts video files (`.mp4`, `.mov`) newest-first, skips files already in the SQLite ledger, and auto-pulls new clips created within the recency window (default: **last 45 minutes**) — while still letting crew tap **`Pick Different Clip`** if needed.

---

### 5. Detachable Shuttle SSD Pipeline
- **Hardware:** Rugged USB 3.2 Gen 2 SSD formatted **exFAT**, volume label `FRC_SHUTTLE`, with a root marker file `.frc-shuttle.json` so unrelated flash drives are safely ignored.
- **Cart Side:**
  - Scans mounted removable volumes (`D:\`–`Z:\` on Windows; `/mnt/shuttle` or `/media` on Linux) for `.frc-shuttle.json`.
  - Whenever a file commits to the Cart's internal NVMe, the Shuttle Mirror Worker queues an immediate atomic copy to `FRC_SHUTTLE`.
  - Tapping **`EJECT SHUTTLE SSD`** on the touchscreen pauses the mirror worker, flushes buffers, dismounts/ejects the volume, and updates the UI to **`SAFE TO PULL`**.
- **Pit Side:**
  - `pit-agent` watches for any mounted volume containing `.frc-shuttle.json` (works on Windows drive letters `D:\`–`Z:\` and Linux `/media/`!).
  - Automatically ingests all bundles not yet present in the Pit archive, verifies hashes, and displays a green **`Safe to Eject Shuttle`** notification in the Pit Dashboard.

---

### 6. Windows 11 Pit Computer Stack (`pit-agent`)
Built first-class for **Windows 11**:
- **Service:** Python background service installed as a **WinSW Windows Service** (`Team118-PitAgent`, with a non-Admin Scheduled Task fallback), serving the Pit Dashboard at `http://127.0.0.1:8090`.
- **Dual Input Sources:**
  1. **Ethernet Cart Sync:** Listens for `_frc-carthub._tcp.local.` via mDNS (`zeroconf`) (or connects directly to `http://10.1.18.250:8080`) on the flat `10.1.18.0/24` wired switch and pulls new bundles into `C:\FRC_MatchData\`.
  2. **Shuttle SSD Sync:** Monitors Windows logical drives (`D:\`–`Z:\`) for `.frc-shuttle.json` and pulls missing bundles immediately on plug-in.
- **Media Normalization (Cart Hub Primary, Pit Opt-In Fallback):**
  - **Limelight `.avi` → `.mp4`:** Runs `ffmpeg -i input.avi -c:v libx264 -pix_fmt yuv420p -preset veryfast -crf 23 -movflags +faststart output.mp4` on **Cart Hub** (`ffmpeg_enabled: true`) so debrief tablets and web browsers receive playable clips immediately. `pit-agent` leaves `ffmpeg_enabled: false` by default as an opt-in fallback.
  - **Manual per-bundle recovery:** a clip that slipped past the worker can be converted on demand via `POST /api/bundles/{id}/transcode` / the Cart archive file list; the Pit dashboard has no transcode UI.
- **Google Shared Drive Sync (`rclone.exe`):**
  - Uses `rclone copy` pointed at your team's **Google Shared Drive** (`team_drive = <SHARED_DRIVE_ID>` configured once via `rclone config` OAuth2 or Service Account).
  - Enforces a **3-tier upload priority queue**: `.wpilog` + `manifest.json` first → Field Video → Limelight clips.
- **Local AdvantageScope:** Standard Desktop AdvantageScope installed on Windows 11; the Pit Dashboard includes 1-click **"Open Match Folder"** and **"Open `.wpilog` in AdvantageScope"** buttons for every synced match, plus live online/offline status, queue depth, and OTA update controls.

---

### 7. Web / Mobile AdvantageScope Portal (Wix-Compatible Architecture)

Because team websites hosted on **Wix** do not run custom server containers directly, the cleanest serverless architecture deploys **Cloudflare Pages + Functions** and attaches it to a subdomain of the Wix domain via a single DNS `CNAME` record.

#### How It Works Technically
1. **Official Web Build:**
   Mechanical Advantage's `AdvantageScope` repository builds a static browser bundle via:
   ```bash
   ASCOPE_DISTRIBUTION=LITE npm install
   ASCOPE_DISTRIBUTION=LITE npm run build
   ```
   `.wpilog` files open natively in AdvantageScope Lite, and the portal offers **raw file downloads** for all bundle files.
2. **Match Portal Wrapper (`web-portal/`):**
   Wraps AdvantageScope Lite in a responsive shell:
   - **Match & Limelight Video:** Dedicated HTML5 `<video>` player alongside the telemetry view.
   - **Authenticated Google Shared Drive Streaming:** **Cloudflare Pages Functions** validate a session cookie (`PORTAL_ACCESS_CODE` via `POST /api/auth`) and stream `.wpilog` and `.mp4` files with HTTP `206 Partial Content` Range headers directly from **Google Shared Drive** using a read-only Google Cloud Service Account.
3. **Wix Integration (Two Simple Steps):**
   - **Primary (Subdomain `CNAME`):** In Wix Domain DNS Settings, add one `CNAME` record pointing `logs` → `<your-pages-project>.pages.dev` so the app lives at `https://logs.<your-team-domain>` with automatic HTTPS and mobile viewport responsiveness, then add a navigation link in Wix.
   - **Optional:** Can also be embedded inside a Wix page via Wix's HTML iframe element (though direct subdomain navigation provides better mobile UX).
4. **Setup Guide (`web-portal/SETUP.md`):**
   Step-by-step instructions covering prerequisites, `ASCOPE_DISTRIBUTION=LITE` build scripts, Google Cloud Service Account setup, Cloudflare Pages deployment & WAF rate limiting, and Wix DNS `CNAME` configuration.
