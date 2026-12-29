# 03 — Recommended Tech Stack

This stack optimizes for **competition reliability**, **fast transfers**, **low maintenance**, and **approachability for an FRC student software team**. Every component runs offline-first and avoids fragile OS-specific magic.

---

## Summary Matrix

| Layer | Recommended Technology | Rationale |
| :--- | :--- | :--- |
| **Cart Hardware** | **Compact Windows 11 Pro Mini-PC** (x86-64, 16 GB RAM, 512 GB SSD, Single Onboard GbE `10.1.18.250`) + 1080p Capacitive Touchscreen | Single onboard RJ45 eliminates USB NIC failure points. See [07 — Cart Hardware Requirements & Cabling](07-cart-hardware-and-bom.md). |
| **Cart OS & Kiosk** | **Windows 11 Pro** (`install.ps1` + WinSW + Edge `--kiosk`) primary; **Ubuntu 24.04 LTS Server** (`cart-hub/system/` + Cage + Chromium) alternative | Matches the Windows 11 Pit PC ecosystem while keeping Linux kiosk provisioning available in `cart-hub/system/`; Wi-Fi & Bluetooth disabled in BIOS/OS. |
| **Cart Backend Daemon** | **Python 3.12+ (`FastAPI` + `uvicorn` + `asyncio` + `SQLite`)** | Async concurrency handles Robot SFTP, Limelight HTTP, Media USB/SD, FFmpeg transcoding, Shuttle mirroring, and WebSocket UI updates simultaneously. |
| **Cart & Pit Frontend UI** | **React + TypeScript + Vite + Tailwind CSS** | Responsive High-Contrast Starfield UI (`1024×600` to `1920×1080`) with viewport-locked split-pane **Matches** / **Archive** browsers (`useSmartScroll`), `StagedTriageModal`, `EventPickerModal` / `PitEventPickerModal`, `UnsortedVaultModal` / `PitUnsortedVaultModal`, and `PitSettingsModal`; served by FastAPI and accessible from Driver Station (`http://10.1.18.250:8080/ds`). |
| **Robot Log Pull** | **`asyncssh` (SFTP)** over Cart LAN (`lvuser@10.1.18.2`) | Native non-blocking Python SFTP pulling WPILib `.wpilog` and CTRE `.hoot` files from `/U/logs`, `/media/sda1/logs`, `/home/lvuser/logs`, and their `/ctre-logs` counterparts. |
| **Limelight Pull** | **`httpx` (Async HTTP streaming)** to Limelight REST API (`:5801`) | Streams `/recording-list` and `/recording/<file>` directly from all configured Limelights in parallel. |
| **Media Transcoding (Cart Hub)** | **FFmpeg** (`CartTranscodeWorker`, `ffmpeg_enabled: true`) | Transcodes Limelight MJPEG `.avi` → browser/tablet-friendly H.264 (`yuv420p`) `.mp4` right on the Cart Hub (`pit-agent` keeps FFmpeg disabled by default as an opt-in fallback). Per-bundle manual conversion is available via `POST /api/bundles/{id}/transcode` / the Cart archive file list; the Pit dashboard has no transcode UI. |
| **Field Video Ingest** | **Pluggable `MediaIngestAdapter` Layer**: Android Pre-Authorized ADB + Mass Storage/SD + iOS (`libimobiledevice`/`ifuse`) + HTTP Upload | Keeps multiple hardware paths supported cleanly while Android ADB & SD/SSD deliver **zero-tap** operation. |
| **Shuttle SSD** | **Rugged USB 3.2 Gen 2 NVMe SSD** formatted **exFAT**, labeled `FRC_SHUTTLE` | Cross-platform (Cart ↔ Windows 11 Pit PC), high-speed transfers, zero driver setup. |
| **Pit PC Sync Agent** | **Python (`pit-agent` — Windows 11 First-Class)** + local web status dashboard (`http://127.0.0.1:8090`) | Built natively for **Windows 11**: mDNS/HTTP Cart sync, drive-letter `FRC_SHUTTLE` auto-ingest, authoritative Active Event ownership, WinSW service auto-start, Session 0 → active-desktop **AdvantageScope** launcher, and Pit-managed OTA updates (`PitUpdateManager`) pushing signed offline bundles to Cart. |
| **Google Shared Drive Upload** | **`rclone.exe`** (configured with native `team_drive` Shared Drive support) | Resumable uploads of approved match bundles to the team's **Google Shared Drive** with 3-tier priority ordering (`.wpilog` first, field video second, Limelight clips third); local-only `Test_*` and `_UNSORTED` bundles are excluded. |
| **Driver Station Log Ingest** | **`Team118-DsCompanion`** (`-Role DriverStation`, `tools/ds_log_pusher.py`) + `POST /api/ds/upload` over Cart LAN | Lean Python WinSW service (`BelowNormal`, zero `fastapi`/`uvicorn`, zero NIC/FMS edits) doing dock-gated sync of **2027 `FIRST_DS_*.wpilog`** (`C:\Users\Public\Documents\FIRSTDriverStation\Logs`) and legacy 2026 `.dslog` / `.dsevents` (`C:\Users\Public\Documents\FRC\Log Files\`). |
| **Robot `.hoot` Logs** | Same SFTP worker as `.wpilog` (`auto_pull_hoot_logs: true`) | Pulls every available robot log source into `robot/`. |
| **Field Video Match Tagging** | Tagged filenames (`TXMAN_Q42_...mp4`) or `<clip>.match.json` sidecar + operator-set **Active Match** (`P`/`Q`/`E` + `#`) | Lets the Cart Hub file incoming video straight into the matching bundle without TBA schedule lookups; stages ambiguous or `UNSET` runs in `StagedTriageModal`. |
| **Debrief Laptops (`debrief-agent`)** | 2–3 **Lenovo ThinkPad X12 Gen 1** laptops running WinSW `Team118-DebriefAgent` + loopback touch Video Browser (`http://127.0.0.1:8095/`) | Headless match-only Cart sync (`P`/`Q`/`E`, `Test_*` excluded), non-forcing `Event -> Match -> Sources` folder UI with iPhone Photos `-5s`/`+5s` & zoomable timeline, and independent Desktop AdvantageScope access (`C:\FRC_DebriefData`). |
| **Web/Mobile AdvantageScope** | **AdvantageScope Lite (`ASCOPE_DISTRIBUTION=LITE`)** + Match Portal Wrapper on **Cloudflare Pages + Functions**, attached to a **Wix** site via a DNS `CNAME` subdomain (`logs.<your-team-domain>`) | Serverless static + edge deployment compatible with Wix domains, native `.wpilog` playback + HTML5 video player, and self-contained [SETUP.md](../web-portal/SETUP.md) guide. |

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
  - Active Event (`active_event.json`, inherited from Pit PC via `POST /api/event` or Shuttle `.frc-event.json`) and operator-selected Active Match (`UNSET` on boot; no "Start New Session" button).
  - Bidirectional `BundleEditOp` log (`/api/edits`), Shuttle SSD queues, and Pit sync state.
- **Deterministic Staging & Vault APIs:** `_STAGING/INBOX` grouping (`shared/frc_match_core/clustering.py` → `group_staged_runs`) powering `StagedTriageModal`, plus `_UNSORTED` vault listing (`GET /api/unsorted`) in the Cart **System** tab.
- **Network Advertisement:** `zeroconf` advertises `_frc-carthub._tcp.local.` on the Cart Hub's wired interface (`10.1.18.250`) so the Pit PC discovers the cart automatically within 1–2 seconds of plugging in Pit Ethernet (with static `10.1.18.250:8080` direct fallback).
- **Sync & OTA Endpoints:** Exposes a high-speed HTTP bundle API (`GET /api/bundles`, `GET /api/bundles/{id}/files/{path}`) with HTTP Range support so the Pit PC, Ethernet-docked debrief tablets, and Driver Station can pull match bundles at full Gigabit speed (~100 MB/s) over `10.1.18.0/24`, alongside signed Cart OTA endpoints (`/api/update/notify`, `/api/update/request`, `/api/update/apply`, `/api/update/log`).

---

### 3. Robot Log & Limelight Ingestion Workers

#### A. Robot Log Worker (`asyncssh`)
- **Discovery Loop:** Lightweight TCP probe on `10.1.18.2:22` (every 1.5s while disconnected; optional fallback to `roborio-118-frc.local` and USB `172.22.11.2`).
- **Log Locations Scanned (in priority order):**
  1. `/U/logs` and `/media/sda1/logs` (plus `/U/ctre-logs` and `/media/sda1/ctre-logs`) — where WPILib `DataLogManager` and CTRE write when a USB stick is installed in the roboRIO.
  2. `/home/lvuser/logs` (and `/home/lvuser/ctre-logs`) — internal roboRIO fallback.
- **Smart "Latest Match Log" Detection (Calibrated to Real Team 118 Logs):**
  - Targets WPILib `DataLogManager` `.wpilog` files for match identification (UTC timestamps), and also pulls CTRE `.hoot` logs and any other available robot log sources into the same bundle:
    - **With FMS:** `FRC_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog` (e.g., `FRC_20260329_143001_TXMAN_Q42.wpilog`, `FRC_20260321_195500_TXHOU_E11.wpilog`, `FRC_20260409_190741_CODE_P6.wpilog`).
    - **Without FMS:** `FRC_YYYYMMDD_HHMMSS.wpilog` (e.g., `FRC_20260320_140215.wpilog`).
  - Filters out tiny incomplete boot stubs (< 50 KB) unless manually selected. Real match logs are typically **25–245 MB**.
  - Sorts newest-first (prioritizing FMS `.wpilog` files matching the Active Match), skips files already verified in the SQLite ledger, and streams every downloaded `.wpilog` through `shared/frc_match_core/wpilog_inspector.py` (`inspect_wpilog`) to extract DS enabled/auto/teleop/FMS state:
    - **Disabled-only (`0s` enabled) runs** auto-park in `_UNSORTED`.
    - **Enabled non-FMS runs** auto-route to local-only `Test_<stamp>` bundles under the Active Event.
    - **Single FMS run matching Active Match** routes directly to the Active Match bundle (preserving multiple logs sharing a match ID, e.g., after a mid-match reboot).
    - **Multiple runs, FMS mismatches, or `UNSET` Active Match** stay in `_STAGING/INBOX` for `StagedTriageModal` Run Card assignment.
  - **Future-Proofing:** Structured behind a `RobotLogAdapter` interface so adding **WPILib Systemcore** (2027+) later is just a new adapter class.

#### B. Limelight Worker (`httpx`)
- **Configuration:** Configurable list of Limelights in `config.yaml` (e.g., `limelight-front` at `10.1.18.11:5801`, `limelight-back` at `10.1.18.12:5801`, or mDNS `limelight-*.local:5801`).
- **API Integration:**
  1. Polls `GET /recording-list` (with fallback to `GET /videolist`).
  2. **Flush-Stability Check:** Right after a match ends, a Limelight may still be flushing its RAM rewind buffer to disk. If the newest recording's byte size is still increasing across two consecutive 1.5s polls (or within a short post-connect grace window), the worker waits until the size stabilizes before downloading.
  3. Downloads `.avi`, `_manifest.jsonl`, and optional `_bootlog.txt.gz` via `GET /recording/<filename>` concurrently across Limelights — **in parallel** with the roboRIO `.wpilog` SFTP transfer.
  4. **Clock-Skew Resilience:** Because Limelights lack a battery-backed RTC (see [TBA Deprecation & Hardware Notes](tba-deprecation-and-hardware-notes.md)), a single clip with Active Match set routes directly regardless of filename year; multiple or ambiguous clips stage under **Unstamped Limelight Clips** in `StagedTriageModal`.

---

### 4. Hardware-Agnostic, Zero-Tap Field Video Ingest (`MediaIngestAdapter`)

All four ingestion adapters are supported cleanly behind a unified `MediaIngestAdapter` interface, with cross-platform drive scanning on Windows 11 (`D:\`–`Z:\`) and Linux (`udev` / `/media` / `/run/media`).

| Priority | Source Hardware | Linux Driver / Method | Typical Transfer Time (500 MB clip) | Zero-Tap Notes |
| :--- | :--- | :--- | :--- | :--- |
| **1 (Recommended Tablet)** | **Android Tablet via USB-C 3.2** | `udev` + **Pre-Authorized ADB** (`adb pull` + optional Kotlin companion app) | **4 – 12 seconds** | **100% Zero-Tap (Even Screen Off!).** Set screen lock to `None/Swipe`, pre-authorize Cart Hub's persistent RSA key (`~/.android/adbkey`), and disable ADB timeout. |
| **2 (Zero-OS Hardware)** | **GoPro SD Card** or **USB-C Recording SSD** | `udev` + `udisks2` read-only mount + Python copy | **1 – 6 seconds** | **100% Zero-Tap.** Pure block storage — no OS trust layer at all. |
| **3 (Supported Adapter)** | **iPad via USB-C** | `udev` (VID `05ac`) + `libimobiledevice` + `ifuse` (AFC) | **10 – 25 seconds** | Pre-paired in `/var/lib/lockdown`. *Caveat:* Apple's USB Restricted Mode & periodic pairing expiration can occasionally trigger a lockscreen/trust prompt after reboots or OS updates — hence Android or SD/SSD is preferred if strict zero-tap is non-negotiable. |
| **4 (Fallback)** | Any device over Cart Ethernet or local upload | **Import video manually** in the Cart UI (`POST /api/media/upload`) or `/ds` | **5 – 15 seconds** | Instant manual backup if a USB cable is damaged. |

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
- **Operator-Driven Event Ownership (TBA Deprecated):** Pit owns the authoritative Active Event (`active_event.json`, set via `PitEventPickerModal` in `YYYY_<EventCode>` format) and pushes it to Cart over Ethernet (`POST /api/event`) and Shuttle SSD (`.frc-event.json`). TBA modules (`shared/frc_match_core/tba.py`, `pit_agent/tba_client.py`) remain dormant (`tba_enabled: false`) and unwired from both UIs.
- **Dual Input Sources:**
  1. **Ethernet Cart Sync:** Listens for `_frc-carthub._tcp.local.` via mDNS (`zeroconf`) (or connects directly to `http://10.1.18.250:8080`) on the flat `10.1.18.0/24` wired switch, exchanges `BundleEditOp` records, and pulls new match, `Test_*`, and `_UNSORTED` bundles into `C:\FRC_MatchData\`.
  2. **Shuttle SSD Sync:** Monitors Windows logical drives (`D:\`–`Z:\`) for `.frc-shuttle.json` and pulls missing bundles immediately on plug-in.
- **Media Normalization (Cart Hub Primary, Pit Opt-In Fallback):**
  - **Limelight `.avi` → `.mp4`:** Runs `ffmpeg -i input.avi -c:v libx264 -pix_fmt yuv420p -preset veryfast -crf 23 -movflags +faststart output.mp4` on **Cart Hub** (`ffmpeg_enabled: true`) so debrief tablets and web browsers receive playable clips immediately. `pit-agent` leaves `ffmpeg_enabled: false` by default as an opt-in fallback.
  - **Manual per-bundle recovery:** a clip that slipped past the worker can be converted on demand via `POST /api/bundles/{id}/transcode` / the Cart archive file list; the Pit dashboard has no transcode UI.
- **Google Shared Drive Sync (`rclone.exe`):**
  - Uses `rclone copy` pointed at your team's **Google Shared Drive** (`team_drive = <SHARED_DRIVE_ID>` configured once via `rclone config` OAuth2 or Service Account).
  - Enforces a **3-tier upload priority queue**: `.wpilog` + `manifest.json` first → Field Video → Limelight clips. `should_upload_to_drive()` excludes `_STAGING`, `_UNSORTED`, and `local_only` (`Test_*`) bundles unless explicitly approved.
- **Split-Pane Matches Browser & Pit Settings (`pit-agent/dashboard`):**
  - **Matches view (`MatchesView`):** Viewport-locked split-pane browser where the left match list and right inspector scroll independently only on overflow (`useSmartScroll.ts`), with `All` / `Matches` / `Needs Review` / `Test Runs` filter pills and multi-file move/reassign tools.
  - **Pit Settings modal (`PitSettingsModal`):** Per-browser starfield parallax and shooting-stars/satellites toggles (`sky.ts`), AdvantageScope executable path & auto-detect, Cart URL / `rclone` configuration, **Unsorted vault** modal (`PitUnsortedVaultModal`), and Pit Agent restart.
- **Session 0 AdvantageScope Launcher (`pit_agent/launcher.py`):**
  - Detects when `Team118-PitAgent` runs as `LocalSystem` in Windows Session 0 and spawns Desktop AdvantageScope (and Windows Explorer) visibly into the active user's desktop session (`WTSGetActiveConsoleSessionId` / `WTSEnumerateSessionsW` → `WTSQueryUserToken` → `CreateProcessAsUserW` on `winsta0\default`), scanning per-user `AppData\Local\Programs\AdvantageScope` and `C:\Users\Public\wpilib\*\AdvantageScope` installs.
  - Bundle-level launch (`POST /api/matches/{id}/open-advantagescope`) selects `.wpilog` (`robot_log`) first (falling back to largest `.hoot` if no `.wpilog` exists); launch buttons are disabled in the UI whenever `advantagescope_available` is `false`.
- **Pit-Managed OTA Updates (`pit_agent/updater.py` & `shared/frc_match_core/updater.py`):**
  - Checks GitHub Releases (`GET /api/updates`, `POST /api/updates/check` in the top-bar Software Updates popover and **Sync pipeline** tab), verifies SHA-256 + Ed25519 signatures, supports pre-staging Cart settings overrides (`deploy/cart-config-migrations.json`), and pushes offline signed release zips to the connected Cart Hub over Pit Ethernet once confirmed on the Cart touchscreen.
  - Both Pit and Cart escape WinSW's Windows Job Object (via WMI `Win32_Process.Create` / one-shot `schtasks.exe` / `CREATE_BREAKAWAY_FROM_JOB`) and reuse `install.ps1 -UpdateOnly -NonInteractive` from inside the release zip (with `deploy/deploy.ps1` fallback), streaming live progress and log tails back to the UI.

---

### 6b. Windows 11 Debrief Laptop Stack (`debrief-agent`)
Built specifically for **Lenovo ThinkPad X12 Gen 1** flight-crew laptops:
- **Headless Service & Loopback Video Browser:** `Team118-DebriefAgent` (WinSW, boot-start with zero desktop/tray UI) runs `DebriefSyncEngine` silently and serves a loopback-only (`127.0.0.1:8095`) touch Video Browser (`debrief-agent/player/`, zero animated canvas/SVG overhead).
- **Match-Only Two-Phase Sync & Eviction:** Pulls strictly `bundle_kind == "match"` (`P`/`Q`/`E`, `Test_*` and `_UNSORTED` excluded) into `C:\FRC_DebriefData\<YYYY>_<Event>\<Match>\`, ACKs the newest match to Cart immediately before backfilling prior events, skips AdvantageScope-locked logs if disk space drops below `min_free_gb` (`20 GB` floor), and auto-evicts the oldest unlocked match bundle.
- **Unplug Trigger & Touch UX:** Two consecutive Cart reachability misses after docking open only `http://127.0.0.1:8095/` (never auto-loading video) via shared Windows Session 0 browser launch (`shared/frc_match_core/win_session.py`). Drivers tap `Event` → `Match` → grouped sources (`Field Video`, `Limelight Cameras`, `Other Video`) and scrub with Play/Pause, **`-5s` / `+5s`**, single-frame steps (hold to repeat), and iPhone Photos-style **`1×` / `4×` / `10×` `ZoomableTimeline`**. Switching cameras keeps the current moment; tapping **Set match start** once per camera lines them up exactly. Marks are saved per laptop in the browser profile. A marked video also shows match phases with time left and previous/next phase buttons, read from `debrief-agent/player/public/match-schedule.json` (seasons map to `{"name", "seconds"}` entries, including any pause between auto and teleop). **2027 is empty until the manual is released at kickoff.**
- **ThinkPad X12 Gen 1 Power, USB-C NIC & Updates:** `deploy/provision-debrief-win11.ps1` sets plugged-in display/sleep timers to `0`, battery display timeout to **`15` minutes** (`monitor-timeout-dc 15`) with sleep/lid-close/hibernation disabled, auto-heals APIPA USB-C GbE dongles to `10.1.18.245`–`.247`, keeps Wi-Fi toggleable (turn Wi-Fi ON and rerun `install.ps1` → `[1] Update`, then Airplane Mode ON before field use).

---

### 6c. Windows 11 Driver Station Companion (`-Role DriverStation` / `Team118-DsCompanion`)
- **Lean Headless Service:** `deploy/provision-driver-station-win11.ps1` deploys `Team118-DsCompanion` (WinSW, `BelowNormal` CPU priority, `5 sec` stop timeout) running `python -m tools.ds_log_pusher --config C:\ProgramData\Team118\ds-config.yaml` with no `fastapi` or `uvicorn` installed.
- **2027 Dock-Gated Sync:** Watches `C:\Users\Public\Documents\FIRSTDriverStation\Logs` for **2027 `FIRST_DS_*.wpilog`** logs (and legacy 2026 `.dslog`/`.dsevents` in `C:\Users\Public\Documents\FRC\Log Files`), staying dormant while on the field and uploading only when docked to the Cart Hub switch (`10.1.18.250:8080`).
- **Zero NIC/FMS Modification:** Never calls `Set-TeamLanAddress`, modifies Ethernet adapters, writes `network-state.json` / `network-backup.json`, or edits Driver Station gamepad mappings or dashboard settings.
- **Competition Power & Instant Operator Control:** Applies `#106` power/sleep/lock/USB settings (`powercfg /h off`, `monitor-timeout-dc 0`, `CONSOLELOCK` / `NoLockScreen` / `ScreenSaveActive`, USB selective suspend disabled) and grants safe interactive-user service control rights (`(A;;CCLCSWRPWPLORC;;;IU)`) so two Desktop shortcuts work instantly behind the glass at FMS with zero-UAC fast path (and `-Verb RunAs` fallback):
  - **`STOP Team 118 MARS (Emergency)`** (`deploy/ds-emergency-stop.ps1`)
  - **`START Team 118 MARS (Driver Station)`** (`deploy/ds-start-companion.ps1`)

---

### 7. Web / Mobile DogLog Studio Match Portal (Wix-Compatible Architecture)

Because team websites hosted on **Wix** do not run custom server containers directly, the cleanest serverless architecture deploys **Cloudflare Pages + Functions** and attaches it to a subdomain of the Wix domain via a single DNS `CNAME` record.

#### How It Works Technically
1. **Embedded DogLog Studio Viewer:**
   The portal embeds **DogLog Studio** via `@team581/doglog-studio-embed` (`<StudioEmbedFrame>` pointing at `https://doglog.studio/embed/` by default, or an optional self-hosted URL via `VITE_DOGLOG_EMBED_URL`). `.wpilog` and `.wpilogxz` files open natively as `ArrayBuffer` payloads fetched on the same origin, with lockstep `<video>` ↔ telemetry cursor sync in **Split view** and **raw file downloads** for all bundle files.
2. **Match Portal Wrapper (`web-portal/`):**
   Wraps DogLog Studio in a responsive shell:
   - **Match & Limelight Video:** Dedicated HTML5 `<video>` player alongside the telemetry view with offset controls seeded from `title_card_seconds`.
   - **Authenticated Google Shared Drive Streaming:** **Cloudflare Pages Functions** validate a session cookie (`PORTAL_ACCESS_CODE` via `POST /api/auth`) and stream `.wpilog`, `.wpilogxz`, and `.mp4` files with HTTP `206 Partial Content` Range headers directly from **Google Shared Drive** using a read-only Google Cloud Service Account.
3. **Wix Integration (Two Simple Steps):**
   - **Primary (Subdomain `CNAME`):** In Wix Domain DNS Settings, add one `CNAME` record pointing `logs` → `<your-pages-project>.pages.dev` so the app lives at `https://logs.<your-team-domain>` with automatic HTTPS and mobile viewport responsiveness, then add a navigation link in Wix.
   - **Optional:** Can also be embedded inside a Wix page via Wix's HTML iframe element (though direct subdomain navigation provides better mobile UX).
4. **Setup Guide (`web-portal/SETUP.md`):**
   Step-by-step instructions covering prerequisites, DogLog Studio embed configuration, Google Cloud Service Account setup, Cloudflare Pages deployment & WAF rate limiting, and Wix DNS `CNAME` configuration.
