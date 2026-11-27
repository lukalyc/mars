# 01 — End-to-End Operational Workflow

This document captures the full operational lifecycle of match data from the moment the match ends to the moment pit crew, flight crew, and team members in the stands are reviewing logs and footage.

> [!NOTE]
> **Scope Boundary — Cart Power:** The Robot Cart's onboard battery and power distribution system are already engineered and are **out of scope** for this documentation. This workflow covers only the computing, networking, data ingestion, UX, and cloud distribution layers.

---

## 1. Roles & Physical Assets

| Role / Asset | Responsibility in Workflow |
| :--- | :--- |
| **Robot** | Generates WPILib `.wpilog` files (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P\|Q\|E><N>.wpilog` on FMS, or `FRC_YYYYMMDD_HHMMSS.wpilog` off-FMS) and triggers Limelight Rewind footage capture at match end. Must be released for power-off as fast as possible. |
| **Driver Station (DS)** | Detachable laptop carried to the field. Plugs into the cart after the match; can pull logs from the Cart Hub if needed without slowing down the robot transfer. |
| **Robot Cart ("The Hub")** | Rolling data mediator carrying an onboard mini-PC, touchscreen, wired Ethernet switch, and detachable Shuttle SSD. |
| **Flight Crew** | Places robot on cart, plugs in Robot + DS Ethernet, unplugs robot when screen turns green, and takes the Field Video Tablet for immediate post-match huddle once released. |
| **Media Lead** | Films field-side match video (e.g., GoPro + Android tablet rig, or SD/SSD capture setup). Plugs the media device into the Cart Hub right after the match — **zero taps required on the tablet** — for rapid offload. |
| **Pit Computer & Crew** | Stationary **Windows 11** PC + monitor in the pit with internet access. Automatically ingests match bundles from the Cart (Ethernet) or Shuttle SSD (USB), opens logs in AdvantageScope, and uploads sorted bundles to the team's **Google Shared Drive**. |
| **Stands / Strategy / Mentors** | View organized match files on the Google Shared Drive or inspect telemetry + video on phones/laptops via the hosted Web AdvantageScope portal (`logs.<team-domain>`). |
| **Website Deployment** | The team's public website is built on **Wix**. The Web AdvantageScope portal ships with a self-contained `SETUP.md` deployment guide to host the app on Cloudflare Pages/Workers and attach it to a subdomain via a single Wix DNS `CNAME` record. |

---

## 2. Stage-by-Stage Lifecycle

```mermaid
sequenceDiagram
    participant F as Field / Robot
    participant C as Cart Hub (Touchscreen)
    participant M as Media Tablet / Rig
    participant D as Driver Station
    participant P as Pit Computer
    participant G as Google Drive & Web Portal

    Note over F: Match Buzzer Sounds
    F->>F: Robot code triggers Limelight Rewind flush & closes/flushes log
    F->>C: Robot placed on cart + Ethernet plugged in
    D->>C: Driver Station docked + Ethernet plugged in
    C->>F: Auto-detect roboRIO & Limelights, pull latest logs & replay clips
    M->>C: Plug in Media Tablet / SD card (zero taps, always trusted)
    C->>M: Auto-pull newest field-side video clip
    M-->>C: Transfer complete -> GREEN "UNPLUG TABLET"
    Note over M: Flight crew takes tablet immediately for film review!
    C->>C: Continuously mirror completed files to Detachable Shuttle SSD
    F-->>C: Logs & Limelight done -> GREEN "SAFE TO POWER OFF ROBOT"
    Note over F: Robot powered off on arrival / ready for pit work
    D-->>C: (Optional) DS pulls match logs from Cart Hub cache

    alt Normal Pit Arrival
        C->>P: Cart docks at Pit -> Plug in Pit Ethernet
        P->>C: Auto-detect Cart on Pit LAN & sync unsynced match bundles
    else Fast Turnaround (Practice Field / Back-to-Back Match)
        C->>C: Tap "Eject Shuttle SSD" -> Pull USB SSD
        C->>P: Carry Shuttle SSD to Pit PC & plug in
        P->>P: Auto-detect Shuttle SSD & ingest new match bundles
    end

    P->>P: Ready for immediate local AdvantageScope review
    P->>G: Priority upload (.wpilog first -> Field Video -> Limelight clips)
    G-->>G: Available in Google Drive & Web AdvantageScope Portal
```

### Stage 1 — Match End (On the Field)
1. Match ends (FMS transitions to disabled / match complete).
2. Robot code automatically commands all configured **Limelights** to flush their Rewind buffers to disk (e.g., last 160–180 seconds covering Auto + Teleop + buffer).
3. WPILib `DataLogManager` finishes writing the FMS-named `.wpilog` file (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog`, typically **25–245 MB** for a full competition match).

### Stage 2 — Field Exit & Cart Load (Target: < 30 seconds to plug in)
1. Flight crew lifts the robot onto the **Robot Cart** and plugs in a single **Robot Tether Ethernet cable** (into the robot's VH-109 DS port / Ethernet jack).
2. Flight crew docks the **Driver Station laptop** onto the cart and plugs in the **DS Ethernet cable**.
   - Both Robot and DS are now on the Cart's wired LAN (`10.1.18.x`), so the DS can still communicate with the robot if needed while the Cart Hub pulls data.
3. Media Lead meets the cart (either exiting the field or at pit entry) and plugs the **Media Tablet / SD card / USB capture drive** into the Cart Hub's front-facing USB-C / SD dock.
   - **Zero-Touch Requirement:** The primary media rig is permanently pre-trusted (no passcode entry, no "Trust This Computer?" dialog, no tapping on the tablet). Plugging the cable in immediately initiates video extraction. All major hardware paths (Android ADB, SD/USB SSD, iPad USB, and HTTP upload) remain supported behind a pluggable adapter layer.

### Stage 3 — Transit Back to the Pit (Data Offload Window)
The walk back from the field to the pit is usually **60–180 seconds** — our goal is to complete *all* robot and camera offload during this walk:
1. **Automatic Robot Pull**: Within 2 seconds of Ethernet link-up, the Cart Hub detects the roboRIO and Limelights, identifies all unsynced match logs + Limelight rewind clips (waiting briefly if a Limelight flush is still writing), and downloads them automatically.
2. **Automatic Field Video Pull**: Upon USB/SD insertion, the Cart Hub pulls only the newly recorded match clip(s) onto its internal NVMe SSD with zero interaction on the tablet.
3. **Rapid Tablet Release**: As soon as the video copy verifies, the touchscreen flashes a bright green **`SAFE TO UNPLUG TABLET`** banner (and plays a chime). The flight crew immediately grabs the tablet to begin their match review huddle.
4. **Simultaneous Shuttle Mirroring**: As each file finishes landing on the Cart Hub's internal SSD, a background mirror worker copies it to the attached **Detachable Shuttle SSD**.
5. **Robot Release**: As soon as both roboRIO logs and Limelight footage verify on the Cart Hub, the touchscreen flashes **`SAFE TO POWER OFF ROBOT`**. The robot is now completely decoupled from the data pipeline and can be powered down for pit maintenance immediately.
6. **Optional Driver Station Copy**: If the Drive Team wants the log directly on the Driver Station laptop, the DS can grab it from the Cart Hub over the cart's Gigabit LAN (`http://10.1.18.50:8080`) without touching the robot again.

### Stage 4 — Pit Arrival & Handoff (Two Supported Paths)

#### Path A: Normal Pit Docking (Primary)
1. Cart rolls into the pit.
2. Crew plugs in the **Pit Ethernet Uplink** cable — connecting the Cart Hub's secondary NIC (`eth-pit`) to the Pit LAN switch.
3. The **Pit Computer** automatically detects the Cart Hub over the Pit LAN and pulls all unsynced match bundles at Gigabit speeds (~100 MB/s — an entire match bundle transfers in **5–15 seconds**).

#### Path B: Fast Turnaround / Detachable Shuttle SSD (Fallback)
Used when the cart has zero time to sit in the pit (e.g., rushing directly to the practice field, calibration area, or queuing for a back-to-back playoff match):
1. On the Cart touchscreen, someone taps **`Safely Eject Shuttle SSD`**.
2. Once the screen confirms **`PULL SSD NOW`** (~1–2 seconds), they unplug the rugged USB-C Shuttle SSD and hand it to a pit crew member while the cart rolls away.
3. Pit crew plugs the Shuttle SSD into the **Pit Computer**.
4. The Pit Computer automatically detects the `FRC_SHUTTLE` volume, ingests all new match bundles identically to an Ethernet cart sync, and displays **`Safe to Remove Shuttle`**.
5. Later, the Shuttle SSD is plugged back into the Cart Hub; the Cart automatically resumes mirroring new matches to it.

### Stage 5 — Pit Analysis & Cloud Distribution
1. **Local Pit AdvantageScope**: The Windows 11 Pit Computer stores every match cleanly under `C:\FRC_MatchData\<Event>\<MatchID>\`. Pit crew can immediately open the `.wpilog` and load the synced field video in **AdvantageScope** on the pit monitor.
2. **Optional Media Normalization (Background on Pit PC)**:
   - Remuxes/transcodes Limelight MJPEG `.avi` → browser-friendly H.264 `.mp4` so phones and web browsers can stream them natively.
   - *(Because Team 118 logs strictly in WPILib `.wpilog` format — no `.hoot` — telemetry logs require zero format conversion and open natively in both Desktop AdvantageScope and browser AdvantageScope Lite!)*
3. **Prioritized Google Shared Drive Upload**: Using `rclone`, the Pit Computer uploads match files to the team's **Google Shared Drive** in priority order so the most critical data reaches the stands first:
   - **Priority 1:** `.wpilog` + `manifest.json`
   - **Priority 2:** Field-side match video (`.mp4`/`.mov`)
   - **Priority 3:** Limelight replay videos & manifests

### Stage 6 — Stands & Web/Mobile Viewing
1. **Google Shared Drive**: Anyone on the team can browse `<Season>_<Event>/<MatchID>/` directly in Google Drive to download files onto their own laptop for full desktop AdvantageScope analysis.
2. **Hosted Web/Mobile AdvantageScope Portal**: Team members on phones, tablets, or Chromebooks open the portal subdomain linked from the team's Wix site (e.g., `logs.<team-domain>`), pick a match from the list, and inspect telemetry graphs/2D field views in **AdvantageScope Lite** alongside an embedded HTML5 player for the field-side and Limelight videos.

---

## 3. Timing Budget (Calibrated to Real Robot Log Sizes)

Based on real competition `.wpilog` files (ranging from **18 MB to 243 MB**, typically **60–185 MB** per match):

| Step | Realistic Target | Notes |
| :--- | :--- | :--- |
| Cart detects Robot & starts download | **< 3 sec** | Fast static-IP link-up + immediate SSH/HTTP probe |
| Pull `.wpilog` (60–243 MB) over roboRIO 100Mbps Ethernet | **7 – 30 sec** | Practical roboRIO SFTP throughput ≈ 8–10 MB/s |
| Pull Limelight Rewind clips (100–400 MB) | **5 – 25 sec** | Runs **in parallel** with roboRIO pull; plus ~5–15s if still flushing |
| Pull Field Video (300–700 MB for 2.5 min 1080p60) | **2 – 15 sec** | ~2s USB-C SSD, ~6s UHS-I SD, ~4–12s USB 3.2 Android ADB |
| Mirror match bundle to Shuttle SSD (USB 3.2) | **2 – 6 sec** | Runs asynchronously in background |
| Cart → Pit PC sync over Gigabit Ethernet | **5 – 15 sec** | ~1 GB bundle at ~80–100 MB/s |
| Priority 1 upload (`.wpilog`) to Google Drive | **15 – 60 sec** | Depends on venue/cellular uplink (150 MB @ 25–80 Mbps) |

---

## 4. Key Edge Cases Designed For

| Edge Case | How the Workflow Handles It |
| :--- | :--- |
| **Duplicate Match Number (Robot Reboot / Match Replay)** | Real FRC matches can produce multiple `.wpilog` files for the exact same match (e.g., `FRC_20260626_213946_TXHOU1_Q23.wpilog` and `FRC_20260626_214023_TXHOU1_Q23.wpilog` 37 seconds apart). The Cart Hub **never overwrites** by match ID — it preserves original UTC-timestamped filenames and pulls **all** unsynced logs belonging to that match. |
| **Non-FMS Log (Pit Test / Practice Field)** | Off-FMS logs have no event/match suffix (`FRC_20260320_140215.wpilog`). The Cart distinguishes them cleanly from FMS logs, stores them under a timestamped session (1-tap renameable on screen), and never mistakes a pit test for a numbered match. |
| **Limelight still flushing when robot lands on cart** | Cart Hub polls `/recording-list` for up to 30s until the new clip's file size stops growing before marking Robot pull complete. |
| **Anonymous video filename (`VID_20260329_143012.mp4`)** | Cart automatically associates incoming field video & Limelight clips with the current **Active Match Session** (set by the latest FMS log or manual tap), with a 1-tap reassignment option. |
| **Zero-Tap Media Offload (No Lockscreen/Trust Friction)** | Media rig uses an always-trusted mechanism (**Android tablet with pre-authorized ADB key & no screen lock** or **direct SD/USB-C SSD**), eliminating iPadOS "Trust This Computer" and USB Restricted Mode failures entirely. |
| **Cable yanked mid-transfer** | All transfers write to hidden `.part` temp files and atomically rename only after size/hash verification. Reconnecting resumes or retries cleanly without leaving corrupt files. |
| **Duplicate pulls across matches** | Both Cart and Pit maintain a local SQLite transfer ledger (keyed by source device + filename + size + checksum) so already-ingested files are never re-downloaded or duplicated. |
| **Flaky venue internet in the pit** | Local Pit AdvantageScope review works 100% offline. The `rclone` upload queue persists across reboots and auto-retries with exponential backoff whenever connectivity returns. |
