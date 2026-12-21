# 01 — End-to-End Operational Workflow

This document captures the full operational lifecycle of match data from the moment the match ends to the moment pit crew, flight crew, and team members in the stands are reviewing logs and footage.

---

## 1. Roles & Physical Assets

| Role / Asset | Responsibility in Workflow |
| :--- | :--- |
| **Robot** | Generates **WPILib `.wpilog` files** (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P\|Q\|E><N>.wpilog` on FMS, or `FRC_YYYYMMDD_HHMMSS.wpilog` off-FMS), **CTRE `.hoot` logs**, and any other available onboard log sources, and triggers **Limelight Rewind** footage capture at match end. Must be released for power-off as fast as possible. |
| **Driver Station (DS)** | Detachable laptop carried to the field. Plugs into the cart after the match and sends **Driver Station logs** (`.dslog`, `.dsevents`, and applicable DS telemetry) to the Cart Hub; can also pull cached match logs from the Cart Hub if needed. |
| **Robot Cart ("The Hub")** | Rolling data mediator carrying a compact Windows 11 Pro computing hub (16 GB RAM, 512 GB SSD), touchscreen, wired Gigabit Ethernet switch, detachable Shuttle SSD, and 2–3 docked ThinkPad X12 Gen 1 debrief laptops. Inherits its **Active Event** (`YYYY_<EventCode>`) from the Pit PC when docked, boots with Active Match **`UNSET`**, and lets the operator select the **Active Match** (`P`/`Q`/`E` + `#`) before each match. |
| **Field-Side Media Rig & Lead** | Captures field-side match video (e.g., via a capture card to a tablet, or an SD/USB-C drive) and plugs into the Cart Hub after the match. Optional `<clip>.match.json` sidecar files or tagged filenames let the Cart identify the match immediately on ingest. |
| **Debrief Laptops (`debrief-agent`, 2–3 ThinkPad X12 Gen 1 Units)** | Lenovo ThinkPad X12 Gen 1 Windows 11 laptops docked on the cart over wired USB-C Gigabit Ethernet (`10.1.18.245`–`.247`). Run the headless `Team118-DebriefAgent` background service with zero boot UI, sync **only real match bundles** (`P`/`Q`/`E`, never `Test_*` runs or `_UNSORTED`) into `C:\FRC_DebriefData\<YYYY>_<Event>\<Match>\`, retain at least 1–2 full events with automatic oldest-match eviction above a 20 GB floor, and auto-open the root loopback Video Browser (`http://127.0.0.1:8095/`) upon unplug without auto-loading any video or interfering with AdvantageScope. |
| **Flight Crew** | Places robot on cart, sets/verifies the **Active Match** (`P`/`Q`/`E` + `#`) on the Cart touchscreen, plugs in Robot + DS Ethernet, unplugs robot when the touchscreen shows **`SAFE TO POWER OFF ROBOT`**, resolves any multi-run prompts in `StagedTriageModal` if shown, and grabs any ready Debrief Laptop once its status turns green. |
| **Pit Computer(s) & Crew** | Stationary pit station with **1–2 linked Windows 11 computers** running **Desktop AdvantageScope** (`.wpilog`, `.hoot`, DS logs, and video) and the **Pit Agent** background service. Sets the authoritative **Active Event** (`YYYY_<EventCode>`), provides a split-pane Matches browser, **Pit Settings** modal, **Unsorted Vault**, 1-click **AdvantageScope** launch, **Pit-managed OTA updates** to Cart Hub, and priority uploads to Google Shared Drive whenever pit internet (Wi-Fi/cellular) is available. |
| **Stands / Strategy / Mentors** | View organized match files on **Google Shared Drive** or inspect telemetry + synced video on phones, tablets, or laptops via the hosted **DogLog Studio** web portal (with raw file download options). |
| **Website Deployment** | Hosted on **Cloudflare Pages + Functions** and linked from a team **Wix** site via a DNS `CNAME` subdomain (`logs.<your-team-domain>`). Acts as a bridge between Google Shared Drive and users in the stands. |

---

## 2. Stage-by-Stage Lifecycle

```mermaid
sequenceDiagram
    participant F as Field / Robot
    participant D as Driver Station
    participant M as Field Media Tablet
    participant C as Cart Hub (Touchscreen)
    participant DB as Debrief Laptops (debrief-agent)
    participant P as Pit Computer(s)
    participant G as Google Drive & Web Portal

    Note over P,C: Pit sets Active Event (YYYY_EventCode, e.g. 2026_Manor) -> synced to Cart on dock
    Note over C: Cart boots with Active Match UNSET; operator picks P/Q/E + # before match
    Note over F: Match Buzzer Sounds
    F->>F: Robot triggers Limelight Rewind flush & closes/flushes .wpilog / .hoot
    F->>C: Robot placed on cart + Ethernet plugged in
    D->>C: Driver Station docked + Ethernet plugged in
    M->>C: Field Media Rig plugged into Cart
    par Immediate Parallel Cart Ingestion (Newest-First)
        C->>F: Pull .wpilog, .hoot (newest-first), Limelight Rewind .avi clips
        C->>D: Receive Driver Station logs (.dslog / .dsevents)
        C->>M: Download field-side match video (with match # label if available)
    end
    C->>C: Inspect .wpilog (FMS match vs Active Match & enabled state); auto-route Test_* / _UNSORTED or stage multi-run triage
    C->>C: Transcode Limelight .avi -> H.264 .mp4 & mirror to Shuttle SSD
    F-->>C: Robot logs & Limelight done -> "SAFE TO POWER OFF ROBOT"
    C->>DB: Match-only sync (P/Q/E) to 2-3 ThinkPad X12 Debrief Laptops
    DB-->>C: Debrief sync ACK -> Touchscreen "DEBRIEF DEVICES READY TO UNPLUG"
    Note over DB: Unplug auto-opens root Video Browser (:8095); drivers pick Event -> Match -> Video (AdvantageScope stays independent)

    alt Normal Pit Arrival
        C->>P: Cart docks at Pit -> Plug in Pit Power + Pit Ethernet
        P->>C: Push Active Event & OTA release offers; pull match bundles, Test_* & _UNSORTED
        Note over C: Cart's ferrying job is complete
    else Fast Turnaround (Practice Field / Back-to-Back Match)
        C->>C: Tap "Eject Shuttle SSD" -> Pull USB SSD
        C->>P: Carry Shuttle SSD to Pit PC & plug in
        P->>P: Auto-detect Shuttle SSD & ingest new match bundles
    end

    P->>P: Open .wpilog in Desktop AdvantageScope (Session 0 -> active desktop)
    P->>G: Pit Agent uploads approved match bundles via rclone (never Test_* / _UNSORTED)
    G-->>G: Available in Google Drive & DogLog Studio Portal
```

### Stage 0 — Operator-Driven Event & Match Setup (No TBA Dependency)
MARS v1.2+ uses **deterministic, operator-driven routing** rather than The Blue Alliance schedule lookups (TBA is deprecated and unwired from both UIs; see [TBA Deprecation & Hardware Notes](tba-deprecation-and-hardware-notes.md)):
1. **Pit Owns the Active Event:** Before competition starts, pit crew opens the **Event Picker modal** (`PitEventPickerModal`) on the Pit Dashboard (`PIT · <Event>`) and sets the active event name (e.g., `Manor` → `2026_Manor/`, or `TEST` for practice).
2. **Automatic Cart Inheritance:** Whenever the Cart Hub docks on Pit Ethernet (or mounts a Shuttle SSD carrying `.frc-event.json`), Cart unconditionally inherits the Pit's Active Event (`apply_pit_active_event`).
3. **Pre-Match Cart Selection (`UNSET` → Active Match):** Cart boots into an **`UNSET`** match state (there is no "Start New Session" button). Before or after a match, the Cart operator taps the **Active Match** pill (`SET MATCH` / `Q42`) to choose **`P` / `Q` / `E` + match number** via `MatchKeypadModal`.

### Stage 1 — Match End (On the Field)
1. Match ends (FMS transitions to disabled / match complete).
2. Robot code automatically commands all configured **Limelights** to flush their Rewind buffers to disk (e.g., last 160–180 seconds covering Auto + Teleop + buffer).
3. Robot logging finishes writing the FMS-named **WPILib `.wpilog`** file (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog`, typically **25–245 MB**) and **CTRE `.hoot`** logs.
4. Field-side media rig finishes recording the match clip. Tagged filenames (e.g., `TXMAN_Q42_clip.mp4`) or `<clip>.match.json` sidecar files allow the Cart Hub to identify the match immediately on ingest.

### Stage 2 — Field Exit & Cart Load (Target: < 30 seconds to plug in)
1. Flight crew lifts the robot onto the **Robot Cart** and plugs in a single **Robot Tether Ethernet cable** (into the robot's VH-109 DS port / Ethernet jack).
2. Flight crew docks the **Driver Station laptop** onto the cart and plugs in the **DS Ethernet cable**.
   - Both Robot and DS are now on the Cart's wired LAN (`10.1.18.x`). The Driver Station sends its **Driver Station logs** (`.dslog`, `.dsevents`) to the Cart Hub while remaining able to communicate with the robot if needed.
3. Media Lead plugs the **Field-Side Media Tablet** (Android/Windows) or capture storage into the Cart Hub's front-facing USB-C / SD dock so the Cart PC can download the match video.

### Stage 3 — Transit Back to the Pit, Deterministic Triage & Debrief Distribution
The walk back from the field to the pit is usually **60–180 seconds** — our goal is to complete robot, DS, and camera offload during this window and prepare the debrief devices:
1. **Immediate Newest-First Robot Pull:** Within seconds of Ethernet link-up, the Cart Hub detects the roboRIO and Limelights and downloads **WPILib `.wpilog` logs and CTRE `.hoot` logs** (from `/U/logs`, `/media/sda1/logs`, `/home/lvuser/logs`, and `ctre-logs` counterparts, sorted newest-first and prioritizing files matching the Active Match) alongside **Limelight Rewind `.avi` clips** (waiting briefly if a Limelight flush is still writing).
2. **Automatic Driver Station Log & Field Video Ingest:** When docked, the Driver Station pushes **`.dslog` / `.dsevents`** (`POST /api/ds/upload`), and the Cart downloads field video from the connected tablet/SD/SSD. Tagged filenames or `.match.json` sidecars resolve immediately; unlabeled video and single Limelight clips pair into the operator-set **Active Match** (or stage when Active Match is `UNSET` or a clip already exists).
3. **WPILib Log Inspection & Deterministic Routing:** Every downloaded `.wpilog` is stream-inspected (`inspect_wpilog`) for Driver Station enabled state (`was_enabled`, `enabled_duration_seconds`) and FMS match stamp:
   - **Verified Active Match:** A single FMS-stamped run whose match label matches the Cart's Active Match routes directly into `YYYY_<EventCode>/<MatchID>/`.
   - **Non-FMS Enabled Runs → Local Test Runs:** Enabled runs without an FMS stamp auto-route to `YYYY_<EventCode>/Test_<YYYYMMDD_HHMMSS>/` (`bundle_kind: "test"`, `drive_approval: "local_only"`). They sync to Pit PC and Shuttle SSD for local AdvantageScope inspection, and are **not** uploaded to Google Drive unless explicitly approved.
   - **Non-Enabled Runs → `_UNSORTED` Vault:** Disabled-only (`0s` enabled) boot logs auto-park in `_UNSORTED/<YYYYMMDD_HHMMSS>/` (`bundle_kind: "unsorted"`). They sync to Pit PC and Shuttle SSD, stay hidden from the main match lists, and remain accessible from the **Unsorted vault** in the Cart **System** tab (or Pit Settings / Pipeline) without ever uploading to Google Drive.
   - **Multiple Runs or Mismatches → `StagedTriageModal`:** When multiple runs are pulled at once, an FMS label disagrees with Active Match, or Active Match is `UNSET`, files remain in `_STAGING/INBOX` and the Cart displays a **`Sort Now`** triage banner opening **`StagedTriageModal`** with grouped Run Cards for 1-tap assignment, Active Match switching (with optional rescue of recent files), Test Run saving, or parking into `_UNSORTED`.
4. **Robot Release:** As soon as robot logs and Limelight footage verify on the Cart Hub (even if Run Cards are still waiting in `StagedTriageModal`), the touchscreen shows **`SAFE TO POWER OFF ROBOT`** so the robot can be powered down immediately.
5. **Background Media Normalization (Cart Hub):**
   - `CartTranscodeWorker` transcodes Limelight MJPEG `.avi` clips to H.264 (`yuv420p`) `.mp4` right on the Cart Hub so ThinkPad X12 Gen 1 debrief laptops and mobile browsers receive immediately playable clips. (Pit Agent keeps FFmpeg disabled by default as an opt-in fallback.) Any clip that slips past the worker converts on demand per bundle via `POST /api/bundles/{id}/transcode` / the Cart archive file list; the Pit dashboard has no transcode UI.
6. **Automated Sync to Cart Debrief Laptops (`debrief-agent`, 2–3 ThinkPad X12 Gen 1 Units):**
   - Docked debrief laptops run headless `Team118-DebriefAgent` in Windows Session 0 (auto-configuring `10.1.18.245`–`.247` across any USB-C Ethernet port on the Cart switch).
   - **Match-only sync:** Only real matches (`bundle_kind: "match"`, i.e., `P`/`Q`/`E`) pull onto debrief laptops—`Test_*`, `_STAGING`, and `_UNSORTED` never sync. The newest match syncs first and immediately ACKs `/api/debrief/ack` so the Cart touchscreen turns **`DEBRIEF DEVICES READY TO UNPLUG`** green while older matches backfill asynchronously.
   - **Non-forcing Video Browser & AdvantageScope independence:** Unplugging from Cart opens only the loopback Video Browser (`http://127.0.0.1:8095/`) at the root **Events** folder (`Event` → `Match` → `Field Video` / `Limelight Cameras` / `Other Video`), without auto-loading any video. Playback mirrors iPhone Photos (`-5s`, `Play/Pause`, `+5s`, expandable/zoomable `1×`/`4×`/`10×` timeline scrubber). Drivers can keep Desktop AdvantageScope open independently and manually open `.wpilog` or drag `.mp4` clips from `C:\FRC_DebriefData\<YYYY>_<Event>\<Match>\` whenever needed; low disk space automatically evicts the oldest unlocked match bundle above the 20 GB safety floor.
7. **Simultaneous Shuttle Mirroring:** As each file finishes landing on the Cart Hub's internal SSD, a background mirror worker copies it to the attached **Detachable Shuttle SSD** (excluding transient `_STAGING/INBOX`).

### Stage 4 — Pit Arrival & Handoff (Two Supported Paths)

#### Path A: Normal Pit Docking (Primary)
1. Cart rolls back into the pit.
2. Crew plugs **Pit Power** into the cart (to supply the cart with power) and plugs in the **Pit Ethernet** cable connecting the cart and the pit.
3. The **Pit Computer** automatically detects the Cart Hub over the Pit LAN and transfers **all** data from the cart — log files (`.wpilog`, `.hoot`, DS logs), video files, and Limelight replay files — into local Pit storage at Gigabit speeds (~100 MB/s).
4. Once all data is off the cart and stored locally on the Pit PC, the cart's ferrying job is complete and the cart is out of the equation.

#### Path B: Fast Turnaround / Detachable Shuttle SSD (Fallback)
Used when the cart has zero time to sit in the pit (e.g., rushing directly to the practice field, calibration area, or queuing for a back-to-back playoff match):
1. On the Cart touchscreen, someone taps **`Safely Eject Shuttle SSD`**.
2. Once the screen confirms **`PULL SSD NOW`** (~1–2 seconds), they unplug the rugged USB-C Shuttle SSD and hand it to a pit crew member while the cart rolls away.
3. Pit crew plugs the Shuttle SSD into the **Pit Computer**, which automatically ingests all new match bundles identically to an Ethernet cart sync.

### Stage 5 — Pit Analysis, Cloud Sync & OTA Fleet Updates
1. **Split-Pane Matches Browser & Desktop AdvantageScope**:
   - The **Pit Dashboard** (`http://127.0.0.1:8090`) opens to a viewport-locked split-pane **Matches** browser (`MatchesView`) where the match list and selected match inspector scroll independently on overflow, with quick filters (`All`, `Matches`, `Needs Review`, `Test Runs`) and event filtering.
   - Pit crew opens `.wpilog` telemetry directly in **Desktop AdvantageScope** in 1 click. When invoked at the bundle level, Pit selects `.wpilog` first (falling back to `.hoot` only if no `.wpilog` exists); the button is disabled when AdvantageScope is not detected or configured. Because `Team118-PitAgent` runs as a Windows `LocalSystem` service in Session 0, `pit_agent/launcher.py` spawns AdvantageScope into the active logged-in desktop session via `CreateProcessAsUserW`.
2. **Pit Settings Modal (`PitSettingsModal`)**:
   - Top-bar gear icon opens **Pit Settings**: per-browser starfield parallax and shooting-stars/satellites toggles, AdvantageScope executable path & auto-detect, Cart Hub URL / `rclone` Shared Drive configuration, **Unsorted vault** access (`PitUnsortedVaultModal`), and Pit Agent restart.
3. **External / Companion Pit Tooling**: Any pit-side debrief or battery analytics application can consume the canonical local archive (`C:\FRC_MatchData\<Season>_<Event>\<MatchID>\manifest.json`) asynchronously on a second monitor or linked pit PC.
4. **Google Shared Drive Sync Agent (Offline-Resilient)**:
   - `pit-agent` continuously uploads approved match bundles to the team's **Google Shared Drive** via `rclone` in priority order (`.wpilog` + metadata first, field video second, Limelight clips third), showing online/offline state, queue depth, and per-match upload status in the Pit Dashboard. Local-only **Test Runs** and **`_UNSORTED`** vault bundles are excluded from Drive upload unless explicitly promoted.
   - **Intended Offline Behavior:** If the pit lacks internet (Wi-Fi or cellular) access, files remain queued locally; the moment internet connectivity returns, the Pit PC automatically resumes uploading any pending files.
5. **Pit-Managed OTA Updates (Pit & Cart)**:
   - From the top-bar Software Updates popover or **Sync pipeline** tab, `PitUpdateManager` checks GitHub Releases, downloads and verifies SHA-256 + Ed25519 signatures, updates the Pit PC, and pushes offline signed release bundles to the connected Cart Hub over Pit Ethernet once confirmed on the Cart touchscreen — reusing `install.ps1 -UpdateOnly -NonInteractive` (with `deploy/deploy.ps1` fallback) outside WinSW's job object with live step progress and log streaming.

### Stage 6 — Central Archive (Google Drive) & Stands / Web Viewing
1. **Google Shared Drive**: All robot logs (`.wpilog`, `.hoot`), DS logs, match videos, and Limelight replays live in one organized Shared Drive structure (`<Season>_<Event>/<MatchID>/`).
2. **Hosted DogLog Studio Web Portal**: Deployed on Cloudflare Pages + Functions and attached to a team subdomain (e.g., `logs.<your-team-domain>` via Wix DNS `CNAME`), bridging Google Shared Drive and students, mentors, and scouts in the stands.
   - Displays `.wpilog` / `.wpilogxz` telemetry in **DogLog Studio** (`@team581/doglog-studio-embed`) alongside an HTML5 `<video>` player with lockstep cursor sync for field and Limelight `.mp4` clips on a **phone, tablet, or laptop**.
   - Provides **raw file downloads** for offline analysis.
   - *(Note: Because the portal reads from Google Drive, stands access depends on the pit having internet access to upload; if the pit is offline, stands users wait until the pit reconnects and syncs.)*

---

## 3. Timing Budget (Calibrated to Real Robot Log Sizes)

Based on real competition `.wpilog` files (ranging from **18 MB to 243 MB**, typically **60–185 MB** per match):

| Step | Realistic Target | Notes |
| :--- | :--- | :--- |
| Cart detects Robot & starts download | **< 3 sec** | Fast static-IP link-up + immediate SSH/HTTP probe |
| Pull `.wpilog`, `.hoot`, & robot logs over roboRIO 100Mbps Ethernet | **7 – 30 sec** | Practical roboRIO SFTP throughput ≈ 8–10 MB/s |
| Pull Driver Station logs (`.dslog`/`.dsevents`) | **< 3 sec** | Fast transfer over Cart Gigabit switch |
| Pull Limelight Rewind clips (100–400 MB) | **5 – 25 sec** | Runs **in parallel** with roboRIO pull; plus ~5–15s if still flushing |
| Pull Field Video (300–700 MB for 2.5 min 1080p60) | **2 – 15 sec** | ~2s USB-C SSD, ~6s UHS-I SD, ~4–12s USB 3.2 Android ADB |
| Push matched video + logs to 2–3 ThinkPad X12 Gen 1 Debrief Laptops | **5 – 20 sec** | Automated parallel pull once match bundle is assembled |
| Mirror match bundle to Shuttle SSD (USB 3.2) | **2 – 6 sec** | Runs asynchronously in background |
| Cart → Pit PC sync over Gigabit Ethernet | **5 – 15 sec** | ~1 GB bundle at ~80–100 MB/s |
| Priority 1 upload (`.wpilog` / `.hoot` / DS logs) to Google Drive | **15 – 60 sec** | Depends on venue/cellular uplink (150 MB @ 25–80 Mbps) |

---

## 4. Key Edge Cases Designed For

| Edge Case | How the Workflow Handles It |
| :--- | :--- |
| **Duplicate Match Number (Robot Reboot / Match Replay)** | Real FRC matches can produce multiple `.wpilog` files for the exact same match (e.g., `FRC_20260626_213946_TXHOU1_Q23.wpilog` and `FRC_20260626_214023_TXHOU1_Q23.wpilog` 37 seconds apart). The Cart Hub **never overwrites** by match ID — it preserves original UTC-timestamped filenames and pulls **all** unsynced logs belonging to that match. |
| **Non-FMS Log (Pit Test / Practice Field / Boot Stub)** | Off-FMS logs have no event/match suffix (`FRC_20260320_140215.wpilog`). `inspect_wpilog` checks DS enabled state: **enabled** non-FMS runs auto-route to a local-only Test Run (`YYYY_<Event>/Test_<stamp>/`, synced to Pit, excluded from Drive upload), while **disabled-only (`0s` enabled)** boot runs auto-park in `_UNSORTED` (Pit-synced, hidden in the System tab / Settings Unsorted Vault). |
| **Multiple Runs / FMS Label Mismatch (`StagedTriageModal`)** | If multiple runs arrive in one cycle, Active Match is `UNSET`, or an FMS `.wpilog` disagrees with the operator's Active Match, files stay in `_STAGING/INBOX` and trigger `StagedTriageModal` with grouped Run Cards for 1-tap routing without blocking **`SAFE TO POWER OFF ROBOT`**. |
| **Limelight still flushing when robot lands on cart** | Cart Hub polls `/recording-list` for up to 30s until the new clip's file size stops growing before marking Robot pull complete. If Limelight's RTC clock is skewed, a single clip with Active Match set routes directly; multiple ambiguous clips stage under **Unstamped Limelight Clips** in `StagedTriageModal`. |
| **Match-Labeled vs. Anonymous Field Video** | Tagged filenames (`TXMAN_Q42_...mp4`) or `<clip>.match.json` sidecar files let the Cart Hub file clips straight into the right match bundle. Unlabeled clips (`VID_20260329_143012.mp4`) associate with the operator-set **Active Match** (or stage in `StagedTriageModal` if Active Match is `UNSET` or already has video). |
| **Zero-Tap Media Offload (No Lockscreen/Trust Friction)** | Media rig uses an always-trusted mechanism (**Android tablet with pre-authorized ADB key & no screen lock** or **direct SD/USB-C SSD**), avoiding mobile trust-prompt lockouts during transit. |
| **Debrief Laptop Grabbed Early** | Cart marks a ThinkPad X12 Gen 1 debrief laptop ready on the touchscreen only after `debrief-agent` acknowledges full SHA-256 verification of the newest match via `/api/debrief/ack`. |
| **Cable yanked mid-transfer** | All transfers write to hidden `.part` temp files and atomically rename only after size/hash verification. Reconnecting resumes or retries cleanly without leaving corrupt files. |
| **Duplicate pulls across matches** | Both Cart and Pit maintain a local SQLite transfer ledger (keyed by source device + filename + size + checksum) so already-ingested files are never re-downloaded or duplicated. |
| **Pit offline (No Wi-Fi / Cellular)** | Local AdvantageScope Desktop and the Pit Dashboard work 100% offline. The Google Drive sync queue persists across reboots and auto-resumes whenever pit internet returns. |
