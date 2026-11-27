# 02 — System Architecture, Networking & Storage Design

Networking is the single biggest source of hidden bugs in FRC pit/cart systems. This document defines a clean, competition-safe network topology, ruggedized data bulkhead ports, and the canonical file bundle schema calibrated to real robot logs.

*(Note: Cart battery & power architecture are already solved and intentionally excluded from this spec.)*

---

## 1. FRC Competition Networking Rules & Constraints

> [!WARNING]
> **FIRST Robotics Competition Rule — NO Wireless Access Points:**
> Teams are strictly prohibited from operating Wi-Fi routers, access points, or wireless hotspots on the cart or in the pit during competitions. Every device-to-device link in the Cart and Pit layers **MUST be wired Ethernet or USB**. (All built-in Wi-Fi and Bluetooth radios on the Cart Hub mini-PC should be hardware/kernel disabled via `rfkill` / BIOS at competitions.)

---

## 2. Dual-NIC Cart Network Topology (Recommended)

A naive setup bridges the Cart switch directly into the Pit switch. **Do not do this.** Bridging exposes the Team 118 Robot & Driver Station subnet (`10.1.18.x`) directly to the Pit network, risking:
- DHCP server collisions between the Pit router and the robot radio (VH-109).
- IP conflicts if a second/practice robot or test bench (`10.1.18.2`) is powered on in the pit.
- Broadcast traffic or Windows firewall profile resets on the Driver Station laptop.

Instead, the Cart Hub uses **two isolated Ethernet interfaces** (with Linux IP forwarding **disabled**):

```mermaid
flowchart TB
    subgraph Cart["Robot Cart"]
        direction TB
        subgraph CartLAN["Cart Robot LAN (10.1.18.0/24 — Isolated)"]
            R["Team 118 Robot (VH-109 DS Port)<br/>roboRIO: 10.1.18.2<br/>Limelights: 10.1.18.11+"]
            DS["Driver Station Laptop<br/>10.1.18.5 (or DHCP)"]
            SW["5-Port Gigabit Unmanaged Switch"]
            R --- SW
            DS --- SW
        end

        HUB["Cart Computing Hub (Ubuntu 24.04)<br/>NIC 1 (eth-robot): 10.1.18.50/24<br/>NIC 2 (eth-pit): DHCP / 192.168.50.10"]
        SW ---|"NIC 1"| HUB
        TS["Touchscreen Display<br/>(HDMI + USB Touch)"] --- HUB
        MEDIA["Front USB-C / SD Dock<br/>(Android / SD / SSD / iPad)"] --- HUB
        SSD["Detachable Shuttle SSD<br/>(USB 3.2 Gen 2 — exFAT)"] --- HUB
    end

    subgraph PitLAN["Pit Local Network (192.168.50.0/24)"]
        PSW["Pit Switch / Wired Router (Wi-Fi OFF)"]
        PITPC["Windows 11 Pit PC<br/>192.168.50.20"]
        WAN["Venue Wired Internet / Approved Uplink"]
        PSW --- PITPC
        PSW --- WAN
    end

    HUB -.->|"NIC 2: Pit Bulkhead RJ45<br/>(Plugged in when docked)"| PSW
```

### Interface Configuration on the Cart Hub

| Interface | Hardware | IP Configuration | Purpose |
| :--- | :--- | :--- | :--- |
| **`eth-robot`** (NIC 1) | Onboard Gigabit Ethernet | Static `10.1.18.50/24` (no default gateway!) | Connects to Cart 5-port Gigabit switch alongside Robot DS tether & Driver Station laptop. Reaches roboRIO (`10.1.18.2`) and Limelights (`10.1.18.11+`) immediately with zero DHCP delay. |
| **`eth-pit`** (NIC 2) | Second onboard GbE or rugged USB-C 2.5GbE adapter | DHCP client (with fallback static/link-local `169.254.x.x` + mDNS `cart-hub.local`) | Connects to Pit bulkhead RJ45 port when cart docks at the pit. Used exclusively for Cart ↔ Pit match bundle sync and SSH maintenance. |
| **Wi-Fi / BT** | Built-in radio | **Disabled (`rfkill block all`)** | Guaranteed FRC competition radio compliance. |

### Why Static `10.1.18.50` on `eth-robot` Works Seamlessly
- **No Gateway Conflict:** Because `eth-robot` has no default route, it never hijacks internet traffic when `eth-pit` is connected.
- **No FRC Address Collision:** Standard Team 118 FRC assignments use `.1` (VH-109 Radio), `.2` (roboRIO), `.5` (Driver Station), `.6`–`.19` (coprocessors/Limelights/cameras), and `.20`–`.49` (often DHCP pool). Static `.50` stays completely clear.
- **Instant Discovery:** As soon as the Robot Ethernet cable clicks into the cart switch, `eth-robot` already has its IP — no waiting 5–15 seconds for DHCP negotiation.
- **Optional VH-109 Secondary IP:** You can optionally add a secondary IP (`192.168.69.50/24`) on `eth-robot` if you ever want the Cart Hub to query VH-109 radio diagnostics (`192.168.69.1`).
- **Driver Station Compatibility:** Because the Cart switch is just a plain unmanaged Layer-2 Gigabit switch, plugging the Robot's VH-109 DS port and the Driver Station laptop into the same switch works identically to a direct tether — the DS connects to `10.1.18.2` normally AND can open `http://10.1.18.50:8080` to grab cached logs from the Cart Hub!

> [!NOTE]
> **If the Pit PC ever needs direct Ethernet access to the Robot:** Don't bridge the Cart Hub — simply plug a separate Pit tether cable directly into the Cart's 5-port switch when needed for robot programming, keeping the automated data pipeline completely isolated on `eth-pit`.

---

## 3. Ruggedized Data Bulkhead Ports

Never let flight crew plug cables directly into the delicate motherboard ports of the mini-PC. Expose color-coded, panel-mount pass-through couplers on the cart frame:
- **`ROBOT`** — EtherCON / rugged RJ45 (**Red**), wired internally to the Cart 5-port switch
- **`DRIVER STATION`** — RJ45 (**Blue**), wired internally to the Cart 5-port switch
- **`PIT UPLINK`** — RJ45 (**Yellow**), wired internally to `eth-pit` (NIC 2)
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

*(Team 118 logs strictly via WPILib `DataLogManager` `.wpilog` — no AdvantageKit and no CTRE `.hoot` files.)*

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
│       │   └── FRC_20260329_143001_TXMAN_Q42.wpilog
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
