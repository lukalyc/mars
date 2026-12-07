# 01 — End-to-End Operational Workflow

This document captures the full operational lifecycle of match data from the moment the match ends to the moment pit crew, flight crew, and team members in the stands are reviewing logs and footage.

> [!NOTE]
> **Scope Boundary — Cart Power:** The Robot Cart's onboard battery and power distribution system are already engineered and are **out of scope** for this documentation. This workflow covers only the computing, networking, data ingestion, UX, and cloud distribution layers.

---

## 1. Roles & Physical Assets

| Role / Asset | Responsibility in Workflow |
| :--- | :--- |
| **Robot** | Generates **WPILib `.wpilog` files** (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P\|Q\|E><N>.wpilog` on FMS, or `FRC_YYYYMMDD_HHMMSS.wpilog` off-FMS), **CTRE `.hoot` logs**, and any other available onboard log sources, and triggers **Limelight Rewind** footage capture at match end. Must be released for power-off as fast as possible. |
| **Driver Station (DS)** | Detachable laptop carried to the field. Plugs into the cart after the match and sends **Driver Station logs** (`.dslog`, `.dsevents`, and applicable DS telemetry) to the Cart Hub; can also pull cached match logs from the Cart Hub if needed. |
| **Robot Cart ("The Hub")** | Rolling data mediator carrying a **Lenovo ThinkCentre M80q Tiny** (Intel Core i5-10500T, 16 GB RAM, 512 GB SSD, Windows 11 Pro), touchscreen, wired Ethernet switch, detachable Shuttle SSD, and 2–3 docked debrief tablets. |
| **Field-Side Media Rig & Lead** | Likely a **GoPro streaming through a video capture card to an Android (or Windows) tablet**. Plugs into the Cart Hub after the match so the Cart PC downloads all match video. A planned **custom Android app** allows labeling the match number/video before or after recording so the Cart PC knows the exact match upon ingestion. |
| **Cart Debrief Devices (2–3 iPads / Tablets)** | Two or three iPads, Android tablets, or similar digital media devices housed on and plugged into the cart. Once the Cart Hub finishes ingesting the field video, robot logs, and DS logs, it automatically pushes that data to these debrief devices so the flight crew can review match video and useful log metrics (e.g., battery voltage). *(The exact viewer app on these devices is still an open question.)* |
| **Flight Crew** | Places robot on cart, plugs in Robot + DS Ethernet, unplugs robot when screen turns green, and grabs any ready Debrief iPad/Tablet once the cart touchscreen notifies that debrief devices are ready to be unplugged. |
| **Pit Computer(s) & Crew** | Stationary pit station with **1–2 linked Windows 11 computers driving two asynchronous monitors** (Monitor 1: **Desktop AdvantageScope** for `.wpilog`, `.hoot`, DS logs, and video; Monitor 2: **Mentor-developed Post-Match Debrief & Battery Analytics App** replacing the team's 22-attribute Google Sheet). Also runs a **minimal Google Drive Sync Agent** that stores data locally and uploads to Google Drive whenever pit internet (Wi-Fi/cellular) is available. |
| **Stands / Strategy / Mentors** | View organized match files on **Google Shared Drive** (central database) or inspect telemetry + video on phones, tablets, or laptops via the hosted **AdvantageScope Lite** web portal on the team's domain (with raw file download options). |
| **Website Deployment** | Hosted on the team's own domain (e.g., Wix main site + Cloudflare Pages/Workers subdomain `logs.<team-domain>`). Acts as a bridge between Google Shared Drive and users in the stands. |

---

## 2. Stage-by-Stage Lifecycle

```mermaid
sequenceDiagram
    participant F as Field / Robot
    participant D as Driver Station
    participant M as Field Media Tablet
    participant C as Cart Hub (Touchscreen)
    participant IP as Debrief iPads (2-3x)
    participant P as Pit Computer(s)
    participant G as Google Drive & Web Portal

    Note over F: Match Buzzer Sounds
    F->>F: Robot triggers Limelight Rewind flush & closes/flushes .wpilog / .hoot
    F->>C: Robot placed on cart + Ethernet plugged in
    D->>C: Driver Station docked + Ethernet plugged in
    M->>C: Field Media Tablet (GoPro + Capture Card) plugged into Cart
    par Parallel Cart Ingestion
        C->>F: Pull .wpilog, .hoot, Limelight Rewind clips & all robot logs
        C->>D: Receive Driver Station logs (.dslog / .dsevents)
        C->>M: Download field-side match video (with match # label if available)
    end
    C->>C: Continuously mirror completed files to Detachable Shuttle SSD
    F-->>C: Robot logs & Limelight done -> GREEN "SAFE TO POWER OFF ROBOT"
    C->>IP: Auto-push matched video & key logs (e.g. battery voltage) to 2-3 Debrief Devices
    IP-->>C: Debrief push complete -> Touchscreen "DEBRIEF DEVICES READY TO UNPLUG"
    Note over IP: Flight crew grabs any ready iPad/tablet for post-match debrief!

    alt Normal Pit Arrival
        C->>P: Cart docks at Pit -> Plug in Pit Power + Pit Ethernet
        P->>C: Auto-detect Cart on Pit LAN & transfer all logs, videos, & replays
        Note over C: Cart's ferrying job is complete!
    else Fast Turnaround (Practice Field / Back-to-Back Match)
        C->>C: Tap "Eject Shuttle SSD" -> Pull USB SSD
        C->>P: Carry Shuttle SSD to Pit PC & plug in
        P->>P: Auto-detect Shuttle SSD & ingest new match bundles
    end

    P->>P: Monitor 1: AdvantageScope (.wpilog, .hoot, video) | Monitor 2: Mentor Debrief App
    P->>G: Minimal Sync Agent uploads to Google Drive (auto-resumes when online)
    G-->>G: Available in Google Drive & Team-Domain AdvantageScope Lite Portal
```

### Stage 1 — Match End (On the Field)
1. Match ends (FMS transitions to disabled / match complete).
2. Robot code automatically commands all configured **Limelights** to flush their Rewind buffers to disk (e.g., last 160–180 seconds covering Auto + Teleop + buffer).
3. Robot logging finishes writing the FMS-named **WPILib `.wpilog`** file (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog`, typically **25–245 MB**) and **CTRE `.hoot`** logs.
4. Field-side media rig (**GoPro streaming through a video capture card to an Android or Windows tablet**) finishes recording the match clip. Using the planned **custom Android app**, the media lead can label the match number/video before or after recording.

### Stage 2 — Field Exit & Cart Load (Target: < 30 seconds to plug in)
1. Flight crew lifts the robot onto the **Robot Cart** and plugs in a single **Robot Tether Ethernet cable** (into the robot's VH-109 DS port / Ethernet jack).
2. Flight crew docks the **Driver Station laptop** onto the cart and plugs in the **DS Ethernet cable**.
   - Both Robot and DS are now on the Cart's wired LAN (`10.1.18.x`). The Driver Station sends its **Driver Station logs** (`.dslog`, `.dsevents`) to the Cart Hub while remaining able to communicate with the robot if needed.
3. Media Lead plugs the **Field-Side Media Tablet** (Android/Windows) or capture storage into the Cart Hub's front-facing USB-C / SD dock so the Cart PC can download the match video.

### Stage 3 — Transit Back to the Pit & Debrief Device Distribution
The walk back from the field to the pit is usually **60–180 seconds** — our goal is to complete robot, DS, and camera offload during this window and prepare the debrief devices:
1. **Automatic Robot Pull**: Within seconds of Ethernet link-up, the Cart Hub detects the roboRIO and Limelights, and downloads **WPILib `.wpilog` logs, CTRE `.hoot` logs, Limelight rewind video, and any other available robot log sources** (waiting briefly if a Limelight flush is still writing).
2. **Automatic Driver Station Log Ingest**: When the Driver Station is plugged into the cart, the DS/Cart transfers **Driver Station logs** and other applicable DS logs to the Cart Hub.
3. **Automatic Field Video Pull**: Upon tablet/USB/SD insertion, the Cart Hub downloads the newly recorded match clip(s) onto its internal NVMe SSD. If labeled by the custom Android app, the Cart PC immediately knows the exact match number; otherwise it pairs via the Active Match Session.
4. **Robot Release**: As soon as robot logs and Limelight footage verify on the Cart Hub, the touchscreen flashes **`SAFE TO POWER OFF ROBOT`**. The robot can be powered down for pit maintenance immediately.
5. **Automated Push to Cart Debrief iPads / Tablets (2–3 Devices)**:
   - Once the Cart Hub has the matched field-side video, robot logs, and DS logs, it **automatically pushes that data to the 2–3 debrief iPads/tablets** plugged into the cart.
   - When the push completes, the Cart touchscreen displays a clear notification indicating that the debrief devices are **ready to be unplugged / taken** (either identifying which device to grab or confirming all devices have the data so any device can be grabbed).
   - Flight crew takes a debrief device into their post-match huddle to review match video and useful log data (e.g., battery voltage). *(Note: The exact viewer application on the debrief iPads/tablets is still an open design question.)*
6. **Simultaneous Shuttle Mirroring**: As each file finishes landing on the Cart Hub's internal SSD, a background mirror worker copies it to the attached **Detachable Shuttle SSD**.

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

### Stage 5 — Pit Analysis (Dual-Monitor Async Workflow) & Cloud Sync
The pit runs **1–2 linked computers** driving **two monitors used asynchronously**:
1. **Monitor 1 — Desktop AdvantageScope**: Pit crew loads `.wpilog`, `.hoot`, DS logs, and video files into AdvantageScope for deep technical inspection and debugging.
2. **Monitor 2 — Mentor-Developed Post-Match Debrief & Battery Analytics App**:
   - A specialized application (developed by a mentor, documented here as part of the system workflow) that replaces the team's legacy 22-attribute **Flight Crew & Drive Team Post-Match Debrief Google Sheet**.
   - Captures structured post-match diagnostics across all 6 domains (Match Context, Electrical/Battery, Mechanical Subsystems, Endgame/Climb, Auton/Scoring, Controls/Vision/Notes) and **associates ingested match log files directly with each match entry** (e.g., linking pre-match battery ID & starting voltage with post-match log-derived metrics like **calculated battery internal resistance** to build a season-long per-battery health database).
3. **Background Media Normalization (Pit PC)**:
   - Remuxes/transcodes Limelight MJPEG `.avi` → browser-friendly H.264 `.mp4` so phones and web browsers can stream them natively.
4. **Google Shared Drive Sync Agent (Offline-Resilient)**:
   - A background sync service on the Pit PC continuously attempts to upload all local match data, logs, and videos to the team's **Google Shared Drive** (our central database), optionally displaying a **barebones status UI** (online/offline state, sync status, upload speed, and estimated time remaining).
   - **Intended Offline Behavior:** If the pit lacks internet (Wi-Fi or cellular) access, files simply remain queued locally and cannot sync yet; the moment internet connectivity returns, the Pit PC automatically resumes syncing any un-uploaded data.

### Stage 6 — Central Database (Google Drive) & Stands / Web Viewing
1. **Google Shared Drive (Central Database)**: All robot logs (`.wpilog`, `.hoot`), DS logs, match videos, and Limelight replays live in one organized Shared Drive structure (`<Season>_<Event>/<MatchID>/`).
2. **Hosted AdvantageScope Lite Web Portal**: Hosted on the team's own domain (e.g., `logs.<team-domain>`), acting as a portal/bridge between Google Shared Drive and students, mentors, and people in the stands with cellular access.
   - Turns `.wpilog`, `.hoot`, and match/Limelight videos into an easily consumable view on a **phone, tablet, or Windows laptop**.
   - Provides **download options** so users on laptops or other devices can download the raw files for full local analysis.
   - *(Note: Because the portal reads from Google Drive, stands access depends on the pit having internet access to upload; if the pit is offline, stands users simply wait until the pit reconnects and syncs.)*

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
| **Match-Labeled vs. Anonymous Field Video** | The planned **custom Android app** allows labeling the match number before or after recording so the Cart PC knows the exact match immediately on ingest. For unlabeled clips (`VID_20260329_143012.mp4`), the Cart automatically associates incoming video with the current **Active Match Session** (with a 1-tap reassignment option). |
| **Zero-Tap Media Offload (No Lockscreen/Trust Friction)** | Media rig uses an always-trusted mechanism (**Android tablet with pre-authorized ADB key & no screen lock** or **direct SD/USB-C SSD**), eliminating iPadOS "Trust This Computer" and USB Restricted Mode failures entirely. |
| **Debrief Device Grabbed Early** | Cart pushes the complete debrief bundle to all 2–3 docked debrief iPads/tablets and only shows the green **"READY TO UNPLUG"** notification once verified, so any ready device can be grabbed safely. |
| **Cable yanked mid-transfer** | All transfers write to hidden `.part` temp files and atomically rename only after size/hash verification. Reconnecting resumes or retries cleanly without leaving corrupt files. |
| **Duplicate pulls across matches** | Both Cart and Pit maintain a local SQLite transfer ledger (keyed by source device + filename + size + checksum) so already-ingested files are never re-downloaded or duplicated. |
| **Pit offline (No Wi-Fi / Cellular)** | Local AdvantageScope Desktop in the pit and the Mentor Post-Match Debrief App work 100% offline. The Google Drive sync queue persists across reboots and auto-resumes whenever pit internet returns; stands users simply wait until the pit reconnects and syncs. |
