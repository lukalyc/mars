# 01 — End-to-End Operational Workflow

This document captures the full operational lifecycle of match data from the moment the match ends to the moment pit crew, flight crew, and team members in the stands are reviewing logs and footage.

---

## 1. Roles & Physical Assets

| Role / Asset | Responsibility in Workflow |
| :--- | :--- |
| **Robot** | Generates **WPILib `.wpilog` files** (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P\|Q\|E><N>.wpilog` on FMS, or `FRC_YYYYMMDD_HHMMSS.wpilog` off-FMS), **CTRE `.hoot` logs**, and any other available onboard log sources, and triggers **Limelight Rewind** footage capture at match end. Must be released for power-off as fast as possible. |
| **Driver Station (DS)** | Detachable laptop carried to the field. Plugs into the cart after the match and sends **Driver Station logs** (`.dslog`, `.dsevents`, and applicable DS telemetry) to the Cart Hub; can also pull cached match logs from the Cart Hub if needed. |
| **Robot Cart ("The Hub")** | Rolling data mediator carrying a compact Windows 11 Pro computing hub (16 GB RAM, 512 GB SSD), touchscreen, wired Gigabit Ethernet switch, detachable Shuttle SSD, and 2–3 docked debrief tablets. |
| **Field-Side Media Rig & Lead** | Captures field-side match video (e.g., via a capture card to a tablet, or an SD/USB-C drive) and plugs into the Cart Hub after the match. Optional `<clip>.match.json` sidecar files or tagged filenames let the Cart identify the match immediately on ingest. |
| **Cart Debrief Devices (2–3 Tablets)** | Two or three Windows 11 or Android tablets docked on the cart over wired Ethernet or USB. Once the Cart Hub finishes ingesting and transcoding the field video, robot logs, and DS logs, it serves that data to the debrief devices so flight crew can review match video and logs offline. |
| **Flight Crew** | Places robot on cart, plugs in Robot + DS Ethernet, unplugs robot when the touchscreen shows **`SAFE TO POWER OFF ROBOT`**, and grabs any ready Debrief Tablet once its status turns green. |
| **Pit Computer(s) & Crew** | Stationary pit station with **1–2 linked Windows 11 computers** running **Desktop AdvantageScope** (`.wpilog`, `.hoot`, DS logs, and video) and the **Pit Agent** background service, which stores data locally and uploads to Google Shared Drive whenever pit internet (Wi-Fi/cellular) is available. |
| **Stands / Strategy / Mentors** | View organized match files on **Google Shared Drive** or inspect telemetry + video on phones, tablets, or laptops via the hosted **AdvantageScope Lite** web portal (with raw file download options). |
| **Website Deployment** | Hosted on **Cloudflare Pages + Workers** and linked from a team **Wix** site via a DNS `CNAME` subdomain (`logs.<your-team-domain>`). Acts as a bridge between Google Shared Drive and users in the stands. |

---

## 2. Stage-by-Stage Lifecycle

```mermaid
sequenceDiagram
    participant F as Field / Robot
    participant D as Driver Station
    participant M as Field Media Tablet
    participant C as Cart Hub (Touchscreen)
    participant DB as Debrief Tablets (2-3x)
    participant P as Pit Computer(s)
    participant G as Google Drive & Web Portal

    Note over F: Match Buzzer Sounds
    F->>F: Robot triggers Limelight Rewind flush & closes/flushes .wpilog / .hoot
    F->>C: Robot placed on cart + Ethernet plugged in
    D->>C: Driver Station docked + Ethernet plugged in
    M->>C: Field Media Rig plugged into Cart
    par Parallel Cart Ingestion
        C->>F: Pull .wpilog, .hoot, Limelight Rewind clips & all robot logs
        C->>D: Receive Driver Station logs (.dslog / .dsevents)
        C->>M: Download field-side match video (with match # label if available)
    end
    C->>C: Transcode Limelight .avi -> H.264 .mp4 & mirror to Shuttle SSD
    F-->>C: Robot logs & Limelight done -> "SAFE TO POWER OFF ROBOT"
    C->>DB: Serve matched video & key logs to 2-3 Debrief Tablets
    DB-->>C: Debrief sync complete -> Touchscreen "DEBRIEF DEVICES READY TO UNPLUG"
    Note over DB: Flight crew grabs any ready tablet for post-match debrief

    alt Normal Pit Arrival
        C->>P: Cart docks at Pit -> Plug in Pit Power + Pit Ethernet
        P->>C: Auto-detect Cart on Pit LAN & transfer all logs, videos, & replays
        Note over C: Cart's ferrying job is complete
    else Fast Turnaround (Practice Field / Back-to-Back Match)
        C->>C: Tap "Eject Shuttle SSD" -> Pull USB SSD
        C->>P: Carry Shuttle SSD to Pit PC & plug in
        P->>P: Auto-detect Shuttle SSD & ingest new match bundles
    end

    P->>P: Open match in Desktop AdvantageScope (.wpilog, .hoot, video)
    P->>G: Pit Agent uploads via rclone to Google Drive (auto-resumes when online)
    G-->>G: Available in Google Drive & AdvantageScope Lite Portal
```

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

### Stage 3 — Transit Back to the Pit & Debrief Device Distribution
The walk back from the field to the pit is usually **60–180 seconds** — our goal is to complete robot, DS, and camera offload during this window and prepare the debrief devices:
1. **Automatic Robot Pull**: Within seconds of Ethernet link-up, the Cart Hub detects the roboRIO and Limelights, and downloads **WPILib `.wpilog` logs, CTRE `.hoot` logs, Limelight rewind video, and any other available robot log sources** (waiting briefly if a Limelight flush is still writing).
2. **Automatic Driver Station Log Ingest**: When the Driver Station is plugged into the cart, the DS/Cart transfers **Driver Station logs** and other applicable DS logs to the Cart Hub.
3. **Automatic Field Video Pull**: Upon tablet/USB/SD insertion, the Cart Hub downloads the newly recorded match clip(s) onto its internal NVMe SSD. If a filename tag or `.match.json` sidecar is present, the Cart PC immediately files it under that match; otherwise it pairs via the Active Match Session.
4. **Robot Release**: As soon as robot logs and Limelight footage verify on the Cart Hub, the touchscreen shows **`SAFE TO POWER OFF ROBOT`**. The robot can be powered down for pit maintenance immediately.
5. **Background Media Normalization (Cart Hub)**:
   - `CartTranscodeWorker` transcodes Limelight MJPEG `.avi` clips to H.264 (`yuv420p`) `.mp4` right on the Cart Hub so debrief tablets and mobile browsers receive immediately playable clips. (Pit Agent keeps FFmpeg disabled by default as an opt-in fallback.) Any clip that slips past the worker converts on demand per bundle via `POST /api/bundles/{id}/transcode` / the Cart archive file list; the Pit dashboard has no transcode UI.
6. **Automated Sync to Cart Debrief Tablets (2–3 Devices)**:
   - Once the Cart Hub has the matched field-side video, robot logs, and DS logs, docked debrief tablets pull the bundle over Gigabit Ethernet (`tools/debrief_sync_client.py` for Windows 11 tablets running Desktop AdvantageScope) or receive USB pushes.
   - When the transfer completes, the Cart touchscreen displays **`DEBRIEF DEVICES READY TO UNPLUG`** with per-device green status lamps.
   - Flight crew takes a debrief tablet into their post-match huddle to review match video and robot logs offline.
7. **Simultaneous Shuttle Mirroring**: As each file finishes landing on the Cart Hub's internal SSD, a background mirror worker copies it to the attached **Detachable Shuttle SSD**.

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

### Stage 5 — Pit Analysis & Cloud Sync
1. **Desktop AdvantageScope**: Pit crew opens `.wpilog`, `.hoot`, DS logs, and synced video directly from the **Pit Dashboard** (`http://127.0.0.1:8090`) in 1 click for technical inspection and debugging.
2. **External / Companion Pit Tooling**: Any pit-side debrief or battery analytics application can consume the canonical local archive (`C:\FRC_MatchData\<Season>_<Event>\<MatchID>\manifest.json`) asynchronously on a second monitor or linked pit PC.
3. **Google Shared Drive Sync Agent (Offline-Resilient)**:
   - `pit-agent` continuously uploads local match data, logs, and videos to the team's **Google Shared Drive** via `rclone` in priority order (`.wpilog` + metadata first, field video second, Limelight clips third), showing online/offline state, queue depth, and per-match upload status in the Pit Dashboard.
   - **Intended Offline Behavior:** If the pit lacks internet (Wi-Fi or cellular) access, files remain queued locally; the moment internet connectivity returns, the Pit PC automatically resumes uploading any pending files.

### Stage 6 — Central Archive (Google Drive) & Stands / Web Viewing
1. **Google Shared Drive**: All robot logs (`.wpilog`, `.hoot`), DS logs, match videos, and Limelight replays live in one organized Shared Drive structure (`<Season>_<Event>/<MatchID>/`).
2. **Hosted AdvantageScope Lite Web Portal**: Deployed on Cloudflare Pages + Workers and attached to a team subdomain (e.g., `logs.<your-team-domain>` via Wix DNS `CNAME`), bridging Google Shared Drive and students, mentors, and scouts in the stands.
   - Displays `.wpilog` telemetry in **AdvantageScope Lite** alongside an HTML5 `<video>` player for field and Limelight `.mp4` clips on a **phone, tablet, or laptop**.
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
| Push matched video + logs to 2–3 Cart Debrief Devices | **5 – 20 sec** | Automated parallel push once match bundle is assembled |
| Mirror match bundle to Shuttle SSD (USB 3.2) | **2 – 6 sec** | Runs asynchronously in background |
| Cart → Pit PC sync over Gigabit Ethernet | **5 – 15 sec** | ~1 GB bundle at ~80–100 MB/s |
| Priority 1 upload (`.wpilog` / `.hoot` / DS logs) to Google Drive | **15 – 60 sec** | Depends on venue/cellular uplink (150 MB @ 25–80 Mbps) |

---

## 4. Key Edge Cases Designed For

| Edge Case | How the Workflow Handles It |
| :--- | :--- |
| **Duplicate Match Number (Robot Reboot / Match Replay)** | Real FRC matches can produce multiple `.wpilog` files for the exact same match (e.g., `FRC_20260626_213946_TXHOU1_Q23.wpilog` and `FRC_20260626_214023_TXHOU1_Q23.wpilog` 37 seconds apart). The Cart Hub **never overwrites** by match ID — it preserves original UTC-timestamped filenames and pulls **all** unsynced logs belonging to that match. |
| **Non-FMS Log (Pit Test / Practice Field)** | Off-FMS logs have no event/match suffix (`FRC_20260320_140215.wpilog`). The Cart distinguishes them cleanly from FMS logs, stores them under a timestamped session (1-tap renameable on screen), and never mistakes a pit test for a numbered match. |
| **Limelight still flushing when robot lands on cart** | Cart Hub polls `/recording-list` for up to 30s until the new clip's file size stops growing before marking Robot pull complete. |
| **Match-Labeled vs. Anonymous Field Video** | Tagged filenames (`TXMAN_Q42_...mp4`) or `<clip>.match.json` sidecar files let the Cart Hub file clips straight into the right match bundle. Unlabeled clips (`VID_20260329_143012.mp4`) automatically associate with the current **Active Match Session** (with a 1-tap reassignment option). |
| **Zero-Tap Media Offload (No Lockscreen/Trust Friction)** | Media rig uses an always-trusted mechanism (**Android tablet with pre-authorized ADB key & no screen lock** or **direct SD/USB-C SSD**), avoiding mobile trust-prompt lockouts during transit. |
| **Debrief Device Grabbed Early** | Cart marks a debrief tablet ready on the touchscreen only after its `DebriefSyncClient` acknowledges full SHA-256 verification via `/api/debrief/ack`. |
| **Cable yanked mid-transfer** | All transfers write to hidden `.part` temp files and atomically rename only after size/hash verification. Reconnecting resumes or retries cleanly without leaving corrupt files. |
| **Duplicate pulls across matches** | Both Cart and Pit maintain a local SQLite transfer ledger (keyed by source device + filename + size + checksum) so already-ingested files are never re-downloaded or duplicated. |
| **Pit offline (No Wi-Fi / Cellular)** | Local AdvantageScope Desktop and the Pit Dashboard work 100% offline. The Google Drive sync queue persists across reboots and auto-resumes whenever pit internet returns. |
