# 02 — System Architecture, Networking & Storage Design

Networking is the single biggest source of hidden bugs in FRC pit/cart systems. This document defines a clean, competition-safe network topology, ruggedized data bulkhead ports, and the canonical file bundle schema calibrated to robot logs.

---

## 1. FRC Competition Networking Rules & Constraints

> [!WARNING]
> **FIRST Robotics Competition Rule — NO Wireless Access Points:**
> Teams are strictly prohibited from operating Wi-Fi routers, access points, or wireless hotspots on the cart or in the pit during competitions. Every device-to-device link in the Cart and Pit layers **MUST be wired Ethernet or USB**. Disable all built-in Wi-Fi and Bluetooth adapters on the Cart Hub PC in BIOS/OS (`deploy/provision-cart-win11.ps1` disables them in Windows, and `carthub-rfkill.service` enforces `rfkill` on Linux).

---

## 2. Single-NIC Flat Cart & Pit Network Topology (`10.1.18.0/24`)

To minimize hardware failure points (no USB-to-Ethernet adapter) and keep networking easy for students to understand and troubleshoot at competition, the Cart Hub uses **only its single onboard Gigabit Ethernet port**. The Cart Switch and Pit Switch share a single flat wired Layer-2 subnet: **Team 118's `10.1.18.0/24`**.

- **Why this works cleanly:** every static cart/pit device is placed in the **`.240`–`.250` range**, staying completely clear of both robot infrastructure (`.1`–`.19`) and the standard FRC/lab DHCP pool (`.20`–`.199`). The pit switch *may* also carry an uplink (lab or venue internet) on the same wire, in which case one NIC holds both the team address and the DHCP LAN address — see **“How the installer keeps the internet alive”** below for how that is reconciled.

```mermaid
flowchart TB
    subgraph Cart["Robot Cart (10.1.18.0/24)"]
        direction TB
        R["Team 118 Robot (VH-109 AUX Port)<br/>roboRIO: 10.1.18.2<br/>Limelights: 10.1.18.11+"]
        DS["Driver Station Laptop<br/>10.1.18.5 (or DHCP)"]
        SW["8-Port Gigabit Unmanaged Switch"]
        HUB["Cart Computing Hub<br/>Windows 11 Pro Mini-PC (or Ubuntu Linux)<br/>Onboard GbE: 10.1.18.250/24 (No Gateway)"]
        R --- SW
        DS --- SW
        SW --- HUB
        TS["Touchscreen Display<br/>(HDMI + USB Touch)"] --- HUB
        MEDIA["Front USB-C / SD Dock<br/>(Field Camera Tablet)"] --- HUB
        SSD["Detachable Shuttle SSD<br/>(USB 3.2 Gen 2 — exFAT)"] --- HUB
        DEB["2-3 ThinkPad X12 Gen 1 Debrief Laptops<br/>(USB-C GbE + PD via Switch: 10.1.18.245-.247)"] --- SW
    end

    subgraph PitLAN["Pit Wired Switch (10.1.18.0/24 + Optional Shared LAN Uplink)"]
        PSW["Pit Unmanaged Gigabit Switch"]
        PITPC1["Pit PC #1 (AdvantageScope + Sync)<br/>Wired: 10.1.18.240/24 (+ Pinned/DHCP LAN if Uplinked)"]
        PITPC2["Pit PC #2 (Optional)<br/>Wired: 10.1.18.241/24 (+ Pinned/DHCP LAN if Uplinked)"]
        WAN["Pit Internet Uplink<br/>(Shared Wired LAN or Wi-Fi / Cellular)"]
        PSW --- PITPC1
        PSW --- PITPC2
        PSW -.->|"Shared Wired Uplink (Optional)"| WAN
        PITPC1 -.->|"Or Wi-Fi / Cellular"| WAN
    end

    SW -.->|"Pit Uplink Bulkhead RJ45<br/>(Plugged in when docked)"| PSW
```

### Cart Debrief Device Dock (`debrief-agent`)
The cart houses **2–3 Flight Crew Debrief Laptops (Lenovo ThinkPad X12 Gen 1)** plugged into the cart over wired USB-C Gigabit Ethernet + PD (with **Airplane Mode ON** during competition, while keeping Wi-Fi toggleable for updates):
- **Headless Sync & Loopback Video Browser (`debrief-agent`):** Each ThinkPad runs headless `Team118-DebriefAgent` as a boot-start WinSW service (`install.ps1 -Role Debrief`), serving a loopback-only touch Video Browser at `http://127.0.0.1:8095/`. When docked, `ensure_usb_ethernet_static_ip()` automatically assigns static `10.1.18.245`–`.247/24` (no gateway) to any newly enumerated APIPA USB Ethernet dongle regardless of which Cart switch port is used, pulls **only real match bundles** (`P`/`Q`/`E` from `/api/bundles?role=debrief`, excluding `Test_*` and `_UNSORTED`) into `C:\FRC_DebriefData\<YYYY>_<Event>\<Match>\`, and ACKs the newest match to `/api/debrief/ack` immediately before backfilling older matches.
- **Retention & Oldest-Match Eviction:** Keeps the entire active event plus as many prior events as fit above `min_free_gb` (`20 GB` floor; `15 GB` on `<=160 GB` drives) — roughly **400–550 matches (4–5 full events)** on a **256 GB NVMe** X12 or **1,000+ matches (9–10 events)** on a **512 GB NVMe** X12 (~250–350 MB/match) — automatically evicting the oldest unlocked match bundle (prior events first, never deleting a `.wpilog` open in AdvantageScope) whenever free space runs low.
- **Non-Forcing Review & AdvantageScope:** Unplugging auto-opens only `http://127.0.0.1:8095/` (Events folder list, zero auto-loaded video), while Desktop AdvantageScope stays completely un-automated against the pinned `C:\FRC_DebriefData` Explorer Quick Access folder.
- **If USB 3.2 Android tablets are used instead:** Each tablet connects to the Cart Hub's powered USB 3.2 hub for pre-authorized ADB sync.

### Pit Internet & Pit Computers
- The pit has **1–2 linked Windows computers** connected to a pit Gigabit Switch.
- **One wired NIC carries both networks.** The same cable that reaches the Cart also reaches the pit's internet uplink, so the Pit NIC holds the team address **and** the LAN (DHCP) address at once. There is no second NIC and no requirement for Wi-Fi.
- Cart docking = **pit power** (charges/powers the cart) + **one Pit Ethernet cable** linking the Cart Switch to the Pit Switch. After handoff, the cart is out of the data path.
- If there is no internet, nothing uploads — this is intended — and sync resumes automatically when connectivity returns.

#### How the installer keeps the internet alive (`deploy/lan-address.ps1`)

The documented "keep DHCP and add 10.TE.AM.x as a secondary address" approach only works on Windows builds that leave DHCP enabled when a manual address appears. **Verified on Windows 11 10.0.26300:** adding a manual IPv4 address to a DHCP adapter immediately sets `Dhcp=Disabled`, releases the lease, drops the default route and clears the DNS servers, and re-enabling DHCP wipes the manual address again. A real Pit install lost its internet this way and `rclone` failed with `lookup www.googleapis.com: no such host`.

`Set-TeamLanAddress` (used by both provisioners) therefore measures instead of assuming:

| Step | Action | Result reported |
| :--- | :--- | :--- |
| 1 | Add `10.TE.AM.x/24` to the adapter | — |
| 2 | Verify default route + gateway ping + a **cache-bypassing** DNS query | mode `alias` when DHCP survived |
| 3 | If DHCP was disabled, re-enable it and renew the lease, then re-add the team address | mode `repaired` |
| 4 | If the OS will not hold both, pin the LAN lease (same IP, mask, gateway, DNS) as static and keep the team address | mode `pinned` |
| 5 | If the internet still does not come back, roll the adapter back to DHCP | mode `rolled-back` + the step fails loudly |

- **`pinned` is the normal outcome on current Windows 11**, so DHCP ends up off on the Pit/Cart NIC: the LAN address becomes static at the value the lease last provided. **Reserve that address for the PC in the DHCP server** so it can never be handed to another device.
- The decision is recorded in `C:\ProgramData\Team118\network-state.json`; `deploy/diagnose-link.ps1` prints it and `deploy/verify-node.ps1` reports the internet route, the DNS answer and the mode on every health check.
- Reverting is always `netsh interface ipv4 set address name="<adapter>" source=dhcp` (followed by `ipconfig /renew`), which `deploy/uninstall.ps1` does automatically from `network-backup.json`.

### Static Address Map (`10.1.18.0/24`)

All wired cart/pit infrastructure lives in `.240`–`.250` (outside `.1`–`.19` robot stack and `.20`–`.199` DHCP pool). The team address itself never carries a default gateway; what the *adapter* does with the gateway depends on whether the same NIC also carries the internet (see §2 above):

| Device | Interface | IP Configuration | Purpose |
| :--- | :--- | :--- | :--- |
| **Robot Radio (VH-109)** | On-robot | `10.1.18.1/24` | Standard Team 118 robot radio |
| **roboRIO** | On-robot | `10.1.18.2/24` | `.wpilog` and `.hoot` SFTP source |
| **Driver Station Laptop** | Wired Ethernet | `10.1.18.5/24` (or DHCP) | Robot control + DS log upload to Cart Hub |
| **Limelights / Coprocessors** | On-robot | `10.1.18.6`–`.19/24` | Limelight Rewind HTTP source (`:5801`) |
| **Cart Computing Hub** | Onboard Gigabit RJ45 (single NIC) | Static `10.1.18.250/24` (**no gateway**, unless this NIC also carries the internet — then `pinned`) | Pulls robot/DS/media data; transcodes `.avi`; serves bundles to Pit PC & debrief devices |
| **Pit PC #1** | Wired Gigabit RJ45 | Static `10.1.18.240/24` (**no gateway** on the team address; `pinned` when the same NIC carries the internet) | Pulls bundles from Cart Hub (`10.1.18.250`); internet on the same NIC when the pit switch has an uplink |
| **Pit PC #2 (if used)** | Wired Gigabit RJ45 | Static `10.1.18.241/24` (**no gateway**) | Secondary pit station on the local wired LAN |
| **Debrief Laptops (ThinkPad X12 Gen 1)** | USB-C GbE + PD dock | Static `10.1.18.245`–`.247/24` (**no gateway**, auto-assigned by `debrief-agent`) | Headless match-only sync from Cart Hub (`:8080`) + loopback Video Browser (`127.0.0.1:8095`) |
| **Field Recorder Laptop (optional)** | Wired Ethernet or USB-C GbE | Static `10.1.18.248/24` (**no gateway**, optional) | Standalone GoPro HDMI recorder (`field-recorder/`); exports canonical MP4 + `.match.json` and streams to `POST /api/media/push` with SHA-256 ACK |
| **Cart Wi-Fi / BT** | Built-in wireless adapter | **Remove antenna; disable in BIOS & OS** | Guaranteed FRC competition radio compliance |

### Three Operational Rules for Single-NIC Simplicity
Because the Cart Switch and Pit Switch share one Layer-2 broadcast domain when docked, follow these three simple rules:
1. **A powered-on VH-109 robot radio never shares a switch with DHCP or external traffic:** the Pit switch may carry the pit's internet uplink (and the shared Pit NIC relies on it), but never bridge the robot radio onto a switch that carries a DHCP server or venue internet.
2. **Never plug two `10.1.18.2` robots onto the combined switch at the same time:** Unplug the competition robot from the cart before plugging the cart into the Pit Switch if a practice robot or `10.1.18.2` test bench is also connected to that Pit Switch.
3. **The team address itself never carries a gateway; the adapter's LAN identity does.** `10.TE.AM.240+` is added as a gateway-less secondary address. On a wire that also provides DHCP (the pit switch with an uplink), Windows pins the LAN lease as static so both addresses coexist — that pinned configuration *does* keep the DHCP gateway and DNS servers on the NIC, deliberately, so uploads keep working. On a purely local wire nothing is pinned and the adapter has no gateway at all.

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

*(The Cart pulls **every available log source** newest-first: WPILib `.wpilog`, CTRE `.hoot` logs, Limelight Rewind video, and Driver Station logs (`.dslog` / `.dsevents`). The regex below parses `.wpilog` FMS labels, while `shared/frc_match_core/wpilog_inspector.py` (`inspect_wpilog`) stream-inspects DS enabled/auto/teleop/FMS state. TBA schedule matching is deprecated and unwired from the UI — see [TBA Deprecation & Hardware Notes](tba-deprecation-and-hardware-notes.md).)*

**Parser Specification:**
```regex
^FRC_(?P<date>\d{8})_(?P<time>\d{6})(?:_(?P<event>[A-Za-z0-9]+)_(?P<match_type>[PQE])(?P<match_num>\d+))?\.wpilog$
```
- Event codes are variable-length alphanumeric (e.g., `TXCLE`, `TXHOU`, `TXCL2`, `TXHOU1`, `CODE`).
- Match types are strictly `P` (Practice), `Q` (Qualification), and `E` (Elimination), with integer match numbers (sorted numerically so `Q2` precedes `Q12`).
- **Operator-Driven Event & Match Routing:** The Pit PC owns the authoritative **Active Event** (`active_event.json`, e.g., `2026_Manor`) and pushes it down to the Cart Hub on Ethernet connect (`POST /api/event`) and via Shuttle SSD (`.frc-event.json`). Cart Hub boots with Active Match `UNSET` (no "Start New Session" button); the operator sets Active Match (`P`/`Q`/`E` + `#`) before each match.
- **Inspection & Triage Rules:**
  - Single FMS-stamped `.wpilog` matching the Active Match routes directly to `<Season>_<Event>/<MatchID>/`.
  - Enabled non-FMS runs auto-route to `<Season>_<Event>/Test_<YYYYMMDD_HHMMSS>/` (`bundle_kind: "test"`, `drive_approval: "local_only"` — Pit-synced, not Drive-uploaded).
  - Non-enabled (`0s` enabled) runs auto-park in `_UNSORTED/<YYYYMMDD_HHMMSS>/` (`bundle_kind: "unsorted"`, `drive_approval: "local_only"` — Pit-synced, accessible via the Unsorted Vault, never Drive-uploaded).
  - Multiple runs, FMS mismatches, or `UNSET` Active Match remain in `_STAGING/INBOX/` for operator resolution in `StagedTriageModal` (never synced to Pit, Shuttle, or Drive).
- **Multi-Log Per Match Rule:** Because robot reboots or replays produce multiple files with the exact same `<EVENT>_<MATCH>` (like `TXHOU1_Q23`), every bundle's `robot/` folder holds **an array of logs preserving their exact original filenames** — never overwriting an earlier file.

### Canonical Directory Layout
Every synced layer of the system (Cart NVMe, Detachable Shuttle SSD, Pit PC Archive, and Google Drive for approved match bundles) uses the **exact same folder structure and manifest schema**:

```text
<root>/
├── 2026_Manor/                                 # Year + Pit-configured Active Event (YYYY_<EventCode>)
│   ├── Q42/                                    # Canonical Match ID (P6, Q2, Q42, E11)
│   │   ├── manifest.json                       # Single source of truth for bundle metadata & hashes
│   │   ├── robot/
│   │   │   ├── FRC_20260329_143001_TXMAN_Q42.wpilog
│   │   │   └── rio_2026-03-29_14-30-01.hoot        # CTRE Phoenix log
│   │   ├── driverstation/
│   │   │   ├── 2026_03_29 09_30_01 Sun.dslog
│   │   │   └── 2026_03_29 09_30_01 Sun.dsevents
│   │   ├── limelight/
│   │   │   ├── limelight-front/
│   │   │   │   ├── recording_0042.avi          # Raw Limelight rewind capture
│   │   │   │   ├── recording_0042.mp4          # Transcoded H.264 clip (Cart Hub FFmpeg)
│   │   │   │   └── recording_0042_manifest.jsonl
│   │   │   └── limelight-back/
│   │   │       └── recording_0042.avi
│   │   └── video/
│   │       └── field_Manor_Q42_20260329_143012.mp4
│   └── Test_20260320_140215/                   # Enabled non-FMS run (local_only; Pit-synced, not Drive-uploaded)
│       ├── manifest.json
│       └── robot/
│           └── FRC_20260320_140215.wpilog
├── 2026_TXHOU1/
│   └── Q23/                                    # Example: robot reboot produced TWO logs for Q23
│       ├── manifest.json
│       └── robot/
│           ├── FRC_20260626_213946_TXHOU1_Q23.wpilog
│           └── FRC_20260626_214023_TXHOU1_Q23.wpilog
├── _UNSORTED/                                  # Disabled-only (0s enabled) & parked files (Pit-synced, Vault-only)
│   └── 20260320_091500/
│       ├── manifest.json
│       └── robot/
│           └── FRC_20260320_091500.wpilog
└── _STAGING/                                   # Cart-local transient triage inbox (StagedTriageModal; never synced)
    └── INBOX/
```

### `manifest.json` Schema

```json
{
  "schema_version": 1,
  "bundle_id": "2026_Manor_Q42",
  "event_code": "Manor",
  "season_year": 2026,
  "match_type": "Q",
  "match_number": 42,
  "display_name": "Q42",
  "event_dir": "2026_Manor",
  "match_dir": "Q42",
  "bundle_kind": "match",
  "drive_approval": "auto",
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
      "ingested_at": "2026-03-29T14:46:10Z",
      "sort_confidence": "verified",
      "sort_reason": "Active match (Q42)",
      "wpilog_was_enabled": true,
      "wpilog_enabled_seconds": 152.4,
      "fms_match_label": "Q42",
      "fms_event_code": "TXMAN"
    },
    {
      "relative_path": "video/field_Manor_Q42_20260329_143012.mp4",
      "category": "field_video",
      "source_device": "android-media-tab-01",
      "original_filename": "VID_20260329_093012.mp4",
      "size_bytes": 491283910,
      "sha256": "e3b0c44298fc1c149afbf4c8996fb924...",
      "ingested_at": "2026-03-29T14:46:45Z",
      "sort_confidence": "verified",
      "sort_reason": "Active match (Q42)"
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

## 5. Atomic Transfer, Deduplication & Edit Replication

To guarantee that yanking a cable, powering off the robot early, or pulling the Shuttle SSD never leaves half-written corrupt files:

1. **Staging Suffix:** Every incoming copy writes to a unique hidden `.part` file (`.<filename>.<id>.part`) on the destination disk.
2. **Verification:** On completion, the receiver verifies byte count (and computes streaming SHA-256 while writing — zero second read pass!).
3. **Atomic Promote:** Once verified, `os.replace(".<filename>.<id>.part", "<filename>")` atomically commits the file, followed by an atomic update to `manifest.json` and the local SQLite transfer ledger (`cart_state.db` on Cart Hub; `pit_state.db` on Pit Agent).
4. **Idempotent Sync & Edit Replication:** When the Pit PC connects to the Cart (or mounts `FRC_SHUTTLE`), it exchanges idempotent `BundleEditOp` records (`GET`/`POST /api/edits`) so file moves, bundle reassignments, deletions, and Drive approvals converge across Cart NVMe, Shuttle SSD, and Pit PC. It then compares `manifest.json` file lists and hashes against its own local archive and pulls **only missing or updated files** (including `Test_*` and `_UNSORTED` bundles, while skipping transient `_STAGING/INBOX`). Partial transfers are cleaned up automatically on startup.
5. **Field Recorder Push & Sidecars:** `field-recorder/` writes `<clip>.match.json` (`schema_version: 1` with `event_code`, `match_type`, `match_number`, `camera_view`, `title_card_seconds`, `duration_seconds`, and `sha256`) atomically before committing each MP4, enabling both USB/SD ingest (`Match Footage/<YYYY>_<EventCode>/`) and LAN push (`POST /api/media/push`) with SHA-256 ACK verification.
