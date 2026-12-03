# 02 — System Architecture, Networking & Storage Design

Networking is the single biggest source of hidden bugs in FRC pit/cart systems. This document defines a clean, competition-safe network topology, ruggedized data bulkhead ports, and the canonical file bundle schema calibrated to real robot logs.

*(Note: Cart battery & power architecture are already solved and intentionally excluded from this spec.)*

---

## 1. FRC Competition Networking Rules & Constraints

> [!WARNING]
> **FIRST Robotics Competition Rule — NO Wireless Access Points:**
> Teams are strictly prohibited from operating Wi-Fi routers, access points, or wireless hotspots on the cart or in the pit during competitions. Every device-to-device link in the Cart and Pit layers **MUST be wired Ethernet or USB**. (All built-in Wi-Fi and Bluetooth radios on the Cart Hub mini-PC should be hardware/kernel disabled via `rfkill` / BIOS at competitions.)

---

## 2. Single-NIC Flat Cart & Pit Network Topology (`10.1.18.0/24`)

To minimize hardware failure points (no USB-to-Ethernet adapter) and keep networking easy for students to understand and troubleshoot at competition, the Cart Hub uses **only its single onboard Gigabit Ethernet port**. The Cart Switch and Pit Switch share a single flat wired Layer-2 subnet: **Team 118's `10.1.18.0/24`**.

- **Why this works cleanly:** Pit internet arrives on the Pit PC(s) via **Wi-Fi or cellular**, leaving the Pit wired Ethernet switch purely local (no router or DHCP server). Every static cart/pit device is placed in the **`.240`–`.250` range** with **no default gateway**, staying completely clear of both robot infrastructure (`.1`–`.19`) and the standard FRC/lab DHCP pool (`.20`–`.199`), while never hijacking the Pit PC's internet connection.

```mermaid
flowchart TB
    subgraph Cart["Robot Cart (10.1.18.0/24)"]
        direction TB
        R["Team 118 Robot (VH-109 AUX Port)<br/>roboRIO: 10.1.18.2<br/>Limelights: 10.1.18.11+"]
        DS["Driver Station Laptop<br/>10.1.18.5 (or DHCP)"]
        SW["8-Port Gigabit Unmanaged Switch"]
        HUB["Cart Computing Hub<br/>Lenovo ThinkCentre M80q Tiny (Win 11 Pro)<br/>Onboard GbE: 10.1.18.250/24 (No Gateway)"]
        R --- SW
        DS --- SW
        SW --- HUB
        TS["Touchscreen Display<br/>(HDMI + USB Touch)"] --- HUB
        MEDIA["Front USB-C / SD Dock<br/>(Field Camera Tablet)"] --- HUB
        SSD["Detachable Shuttle SSD<br/>(USB 3.2 Gen 2 — exFAT)"] --- HUB
        DEB["2-3 Debrief Tablets<br/>(Ethernet + PD via Switch, or USB via Hub)"] --- SW
    end

    subgraph PitLAN["Pit Local Wired Switch (10.1.18.0/24 — No Router/DHCP)"]
        PSW["Pit Unmanaged Gigabit Switch"]
        PITPC1["Pit PC #1 (AdvantageScope + Sync)<br/>Wired: 10.1.18.240/24 (No Gateway)"]
        PITPC2["Pit PC #2 (Optional — Debrief App)<br/>Wired: 10.1.18.241/24 (No Gateway)"]
        WAN["Venue Wi-Fi / Cellular<br/>(Client Uplink Only)"]
        PSW --- PITPC1
        PSW --- PITPC2
        PITPC1 -.->|"Wi-Fi / Cellular"| WAN
    end

    SW -.->|"Pit Uplink Bulkhead RJ45<br/>(Plugged in when docked)"| PSW
```

### Cart Debrief Device Dock
The cart houses **2–3 debrief devices** plugged into the cart over wired connections (no Wi-Fi):
- **If Windows 11 x86-64 detachable tablets (recommended):** Each tablet connects via a single USB-C cable through a USB-C Gigabit Ethernet + PD adapter into the Cart's **8-port Gigabit switch** (`10.1.18.245`–`.247`, static, no gateway) and pulls matched bundles from `http://10.1.18.250:8080`.
- **If USB 3.2 Android tablets:** Each tablet connects to the Cart Hub's powered USB 3.2 hub for pre-authorized ADB push. *(Viewer app remains an open question if choosing Android.)*

### Pit Internet & Pit Computers
- The pit has **1–2 linked Windows computers** (two monitors used asynchronously: AdvantageScope + Mentor Debrief App) connected to a purely local unmanaged Pit Gigabit Switch.
- The pit gets internet via **venue Wi-Fi or cellular** directly on the Pit PC, used only as a client uplink for Google Drive sync (the pit never runs its own access point/hotspot). If there is no internet, nothing uploads — this is intended — and sync resumes automatically when connectivity returns.
- Cart docking = **pit power** (charges/powers the cart) + **one Pit Ethernet cable** linking the Cart Switch to the Pit Switch. After handoff, the cart is out of the data path.

### Static Address Map (`10.1.18.0/24`)

All wired cart/pit infrastructure lives in `.240`–`.250` (outside `.1`–`.19` robot stack and `.20`–`.199` DHCP pool) with **no default gateway**:

| Device | Interface | IP Configuration | Purpose |
| :--- | :--- | :--- | :--- |
| **Robot Radio (VH-109)** | On-robot | `10.1.18.1/24` | Standard Team 118 robot radio |
| **roboRIO** | On-robot | `10.1.18.2/24` | `.wpilog` and `.hoot` SFTP source |
| **Driver Station Laptop** | Wired Ethernet | `10.1.18.5/24` (or DHCP) | Robot control + DS log upload to Cart Hub |
| **Limelights / Coprocessors** | On-robot | `10.1.18.6`–`.19/24` | Limelight Rewind HTTP source (`:5801`) |
| **Cart Computing Hub (M80q)** | Onboard Gigabit RJ45 (single NIC) | Static `10.1.18.250/24` (**no gateway**) | Pulls robot/DS/media data; serves bundles to Pit PC & debrief devices |
| **Pit PC #1** | Wired Gigabit RJ45 | Static `10.1.18.240/24` (**no gateway**) | Pulls bundles from Cart Hub (`10.1.18.250`); internet routes out Wi-Fi/cellular |
| **Pit PC #2 (if used)** | Wired Gigabit RJ45 | Static `10.1.18.241/24` (**no gateway**) | Linked pit station (Monitor 2 / Debrief App) |
| **Debrief Tablets (if Ethernet)** | USB-C GbE + PD dock | Static `10.1.18.245`–`.247/24` (**no gateway**) | Pulls matched bundle from Cart Hub for flight crew debrief |
| **Cart Wi-Fi / BT** | Built-in Intel radio | **Leave antenna off; disable in BIOS & OS** | Guaranteed FRC competition radio compliance |

### Three Operational Rules for Single-NIC Simplicity
Because the Cart Switch and Pit Switch share one Layer-2 broadcast domain when docked, follow these three simple rules:
1. **Keep the Pit Switch purely local (no router / no venue Ethernet on the Pit Switch):** Internet connects to the Pit PC via Wi-Fi/cellular (or a separate NIC on the Pit PC if wired venue internet is ever used). Never bridge a powered-on VH-109 robot radio onto the Robonauts lab UniFi switch (`10.1.18.4`).
2. **Never plug two `10.1.18.2` robots onto the combined switch at the same time:** Unplug the competition robot from the cart before plugging the cart into the Pit Switch if a practice robot or `10.1.18.2` test bench is also connected to that Pit Switch.
3. **Never assign a default gateway on the wired `10.1.18.240+` NICs:** Leaving the default gateway blank on the Pit PC wired NIC guarantees Windows always routes Google Drive traffic over Wi-Fi/cellular and ignores any DHCP broadcasts.

> [!TIP]
> **Bonus Benefit:** Because the Pit PC and Cart Switch share `10.1.18.0/24`, pit crew can also reach the roboRIO (`10.1.18.2`) or Limelight web interfaces (`10.1.18.11+`) directly from the Pit PC over the Pit Uplink cable whenever the robot is on the cart — no second tether needed.

---

## 3. Ruggedized Data Bulkhead Ports

Never let flight crew plug cables directly into the delicate motherboard ports of the mini-PC. Expose color-coded, panel-mount pass-through couplers on the cart frame:
- **`ROBOT`** — EtherCON / rugged RJ45 (**Red**), wired internally to the Cart 8-port Gigabit switch
- **`DRIVER STATION`** — RJ45 (**Blue**), wired internally to the Cart 8-port Gigabit switch
- **`PIT UPLINK`** — RJ45 (**Yellow**), wired internally to the Cart 8-port Gigabit switch (links Cart Switch ↔ Pit Switch)
- **`MEDIA IN`** — Recessed panel-mount USB-C 10Gbps + SD card slot (**Green**), wired to Cart Hub USB 3.2
- **`SHUTTLE SSD`** — Dedicated protective pocket with short right-angle USB-C tether (**Orange**), wired to Cart Hub USB 3.2

---

## 4. Real Robot Log Naming & Canonical Match Bundle Format

### Real WPILib Log Naming Conventions (Verified Against Competition Logs)
Real logs coming off the robot follow WPILib's exact `DataLogManager` format (timestamps are in **UTC**):

| Log Type | Filename Pattern | Real Examples |
| :--- | :--- | :--- |
| **FMS Qualification** | `FRC_<YYYYMMDD>_<HHMMSS>_<EVENT>_Q<N>.wpilog` | `FRC_20260329_143001_TXMAN_Q42.wpilog` (66 MB)<br/>`FRC_20260308_154742_TXCLE_Q2.wpilog` (188 MB) |
| **FMS Elimination** | `FRC_<YYYYMMDD>_<HHMMSS>_<EVENT>_E<N>.wpilog` | `FRC_20260321_195500_TXHOU_E11.wpilog` (243 MB)<br/>`FRC_20260404_175724_TXCL2_E1.wpilog` (39 MB) |
| **FMS Practice** | `FRC_<YYYYMMDD>_<HHMMSS>_<EVENT>_P<N>.wpilog` | `FRC_20260409_190741_CODE_P6.wpilog` (153 MB)<br/>`FRC_20260409_205939_CODE_P16.wpilog` (150 MB) |
| **No FMS (Pit / Practice Field)** | `FRC_<YYYYMMDD>_<HHMMSS>.wpilog` | `FRC_20260320_140215.wpilog` (68 MB)<br/>`FRC_20260317_040214.wpilog` (125 MB) |
| **Duplicate Match (Reboot / Replay)** | Same `<EVENT>_<TYPE><N>`, different `<HHMMSS>` | `FRC_20260626_213946_TXHOU1_Q23.wpilog` (18 MB)<br/>`FRC_20260626_214023_TXHOU1_Q23.wpilog` (57 MB) |

*(The Cart pulls **every available log source**: WPILib `.wpilog`, CTRE `.hoot` logs, Limelight Rewind video, and Driver Station logs (`.dslog` / `.dsevents`). The regex below applies to `.wpilog` match identification; `.hoot` and DS logs are grouped into the same match bundle via timestamp and the Active Match Session.)*

**Parser Specification:**
```regex
^FRC_(?P<date>\d{8})_(?P<time>\d{6})(?:_(?P<event>[A-Za-z0-9]+)_(?P<match_type>[PQE])(?P<match_num>\d+))?\.wpilog$
```
- Event codes are variable-length alphanumeric (e.g., `TXCLE`, `TXHOU`, `TXCL2`, `TXHOU1`, `CODE`).
- Match types are strictly `P` (Practice), `Q` (Qualification), and `E` (Elimination), with integer match numbers (sorted numerically so `Q2` precedes `Q12`).
- **Multi-Log Per Match Rule:** Because robot reboots or replays produce multiple files with the exact same `<EVENT>_<MATCH>` (like `TXHOU1_Q23`), every bundle's `robot/` folder holds **an array of logs preserving their exact original filenames** — never overwriting an earlier file.

### Canonical Directory Layout
Every layer of the system (Cart NVMe, Detachable Shuttle SSD, Pit PC Archive, Google Drive, and Web Portal) uses the **exact same folder structure and manifest schema**:

```text
<root>/
├── 2026_TXMAN/                                 # Year + Event code (from FMS log)
│   └── Q42/                                    # Canonical Match ID (P6, Q2, Q42, E11)
│       ├── manifest.json                       # Single source of truth for bundle metadata & hashes
│       ├── robot/
│       │   ├── FRC_20260329_143001_TXMAN_Q42.wpilog
│       │   └── rio_2026-03-29_14-30-01.hoot        # CTRE Phoenix log
│       ├── driverstation/
│       │   ├── 2026_03_29 09_30_01 Sun.dslog
│       │   └── 2026_03_29 09_30_01 Sun.dsevents
│       ├── limelight/
│       │   ├── limelight-front/
│       │   │   ├── recording_0042.avi          # Raw Limelight rewind capture
│       │   │   ├── recording_0042.mp4          # (Added by Pit PC post-processor for web/mobile)
│       │   │   └── recording_0042_manifest.jsonl
│       │   └── limelight-back/
│       │       └── recording_0042.avi
│       └── video/
│           └── field_TXMAN_Q42_20260329_143012.mp4
├── 2026_TXHOU1/
│   └── Q23/                                    # Example: robot reboot produced TWO logs for Q23
│       ├── manifest.json
│       └── robot/
│           ├── FRC_20260626_213946_TXHOU1_Q23.wpilog
│           └── FRC_20260626_214023_TXHOU1_Q23.wpilog
└── UNMATCHED/                                  # Off-FMS pit/practice logs (1-tap reassignable via UI)
    └── 20260320_140215/
        ├── manifest.json
        └── robot/
            └── FRC_20260320_140215.wpilog
```

### `manifest.json` Schema

```json
{
  "schema_version": 1,
  "bundle_id": "2026_TXMAN_Q42",
  "event_code": "TXMAN",
  "season_year": 2026,
  "match_type": "Q",
  "match_number": 42,
  "display_name": "Q42",
  "created_at": "2026-03-29T14:30:01Z",
  "updated_at": "2026-03-29T14:48:12Z",
  "files": [
    {
      "relative_path": "robot/FRC_20260329_143001_TXMAN_Q42.wpilog",
      "category": "robot_log",
      "source_device": "roborio-10.1.18.2",
      "original_filename": "FRC_20260329_143001_TXMAN_Q42.wpilog",
      "size_bytes": 66307692,
      "sha256": "9f86d081884c7d659a2feaa0c55ad015...",
      "ingested_at": "2026-03-29T14:46:10Z"
    },
    {
      "relative_path": "video/field_TXMAN_Q42_20260329_143012.mp4",
      "category": "field_video",
      "source_device": "android-media-tab-01",
      "original_filename": "VID_20260329_093012.mp4",
      "size_bytes": 491283910,
      "sha256": "e3b0c44298fc1c149afbf4c8996fb924...",
      "ingested_at": "2026-03-29T14:46:45Z"
    }
  ],
  "sync_state": {
    "cart_nvme": "complete",
    "shuttle_ssd": "complete",
    "debrief_devices": "complete",
    "pit_pc": "pending",
    "google_drive": "pending"
  }
}
```

---

## 5. Atomic Transfer & Deduplication Guarantee

To guarantee that yanking a cable, powering off the robot early, or pulling the Shuttle SSD never leaves half-written corrupt files:

1. **Staging Suffix:** Every incoming copy writes to `.<filename>.part` on the destination disk.
2. **Verification:** On completion, the receiver verifies byte count (and computes streaming SHA-256 while writing — zero second read pass!).
3. **Atomic Promote:** Once verified, `os.replace(".<filename>.part", "<filename>")` atomically commits the file, followed by an atomic update to `manifest.json` and the local SQLite transfer ledger (`state.db`).
4. **Idempotent Sync:** When the Pit PC connects to the Cart (or mounts `FRC_SHUTTLE`), it compares `manifest.json` file lists and hashes against its own local archive and pulls **only missing or updated files**. Partial transfers are cleaned up automatically on startup.
