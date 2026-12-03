# 07 — Cart Hardware Specification, BOM & Debrief Device Recommendations

This document locks in the **Robot Cart Computing Hub** hardware, specifies all supporting hardware required to complete the cart, and provides concrete recommendations for the **cart-docked flight crew debrief devices**.

*(Note: Cart onboard battery and AC/DC power distribution are engineered separately and are out of scope here, aside from noting the power requirements of each computing component.)*

---

## 1. Confirmed Cart Computing Hub

| Specification | Detail |
| :--- | :--- |
| **Model** | **Lenovo ThinkCentre M80q Tiny (Gen 1)** |
| **Form Factor** | Ultra Small Form Factor (USFF, 1L chassis) — `7.2" × 7.0" × 1.4"` |
| **Processor** | Intel Core i5-10500T (10th Gen, 6-core / 12-thread, 2.3 GHz base, 35W TDP) |
| **Graphics** | Integrated Intel UHD Graphics 630 |
| **Memory** | 16 GB RAM |
| **Storage** | 512 GB SSD |
| **Operating System** | Windows 11 Pro (preinstalled; Ubuntu 24.04 LTS also supported) |
| **Front Ports** | 1× USB-C 3.2 Gen 1, 2× USB-A 3.2 (one Always-On), 3.5 mm audio combo jack |
| **Rear Ports** | 1× Gigabit Ethernet (RJ45), 1× DisplayPort, 1× HDMI, 4× USB-A 3.2 (2× Gen 2, 2× Gen 1), Slim-Tip DC power input |
| **Audio** | Integrated internal speaker (supports basic chimes; optional external speaker for noisy arenas) |
| **Wireless Hardware** | Built-in Wi-Fi & Bluetooth adapter with detachable external antenna |

> [!WARNING]
> **FRC Radio Compliance (Mandatory Setup Step):**
> Do **not** attach the included external Wi-Fi antenna. Disable both **Wi-Fi and Bluetooth in BIOS** and in the OS (or physically remove the internal M.2 wireless module) before taking the cart to competition.

> [!NOTE]
> **Single-NIC Architecture:**
> The Cart Hub uses **only the M80q's single onboard Gigabit Ethernet port** (`10.1.18.250/24`, no gateway) connected to the Cart Gigabit switch. No USB-to-Ethernet adapter is required; the Cart's `PIT UPLINK` bulkhead connects directly to the Cart switch so the Cart and Pit share one flat `10.1.18.0/24` wired LAN. See [02 — Architecture & Networking](02-architecture-and-networking.md) for the 3 operational rules.

---

## 2. Port Allocation Plan (ThinkCentre M80q Tiny)

Every port on the M80q maps cleanly to a dedicated role with zero bus contention and an extra rear USB 3.2 port to spare:

| M80q Port | Connected Hardware | Function |
| :--- | :--- | :--- |
| **Rear RJ45 (Onboard 1GbE)** | Cart Unmanaged Gigabit Switch (`10.1.18.250/24`, no gateway) | Single wired NIC serving Robot (`10.1.18.2`), Limelights (`10.1.18.11+`), Driver Station, Ethernet-docked Debrief Tablets, and Pit PC (`10.1.18.240`) |
| **Rear HDMI** | Cart Touchscreen Display (Video) | Fullscreen Cart Hub Kiosk UI |
| **Rear USB-A 3.2 #1** | Cart Touchscreen Display (USB Touch) | Driverless capacitive touch input |
| **Rear USB-A 3.2 Gen 2 #2** | Self-Powered USB 3.2 Gen 2 Hub *(if using USB debrief tablets / extra USB devices)* | High-speed data + charging for `MEDIA IN` field tablet and USB-docked debrief tablets |
| **Rear USB-A 3.2 Gen 2 #3** | Detachable Shuttle SSD (`FRC_SHUTTLE`) | Dedicated host port for background mirroring |
| **Rear USB-A 3.2 #4** | Spare (or optional USB speaker / SD reader) | Free rear expansion port |
| **Front USB-C / USB-A** | `MEDIA IN` pass-through & maintenance keyboard/mouse | Quick access for field-side camera tablet or troubleshooting |
| **Rear Slim-Tip DC** | Included Lenovo AC Power Adapter | Connected to Cart AC power strip / inverter |

---

## 3. Additional Hardware Required to Complete the Cart

Recommendations prioritize **competition reliability, rugged metal enclosures, driverless compatibility, and reasonable value** (avoiding both fragile bargain accessories and unnecessarily expensive enterprise gear).

### 3.1 Cart Network Switch — **Required**
- **Requirements:** Strictly **unmanaged** Layer-2 Gigabit (`10/100/1000 Mbps`, zero STP/VLAN link-up delay), **all-metal fanless enclosure**, wall/cart mounting keyhole slots.
- **Port Count:**
  - **8-Port (Recommended):** Handles Robot + Driver Station + Cart Hub (onboard RJ45) + `PIT UPLINK` bulkhead + 2–3 Ethernet-docked debrief tablets (if Windows 2-in-1s are chosen) + spare port — all on one switch.
  - **5-Port (Minimum):** Sufficient only if debrief devices sync over USB instead of Ethernet (Robot + DS + Cart Hub + Pit Uplink + 1 spare).
- **Recommended Models:**
  - **NETGEAR GS308** (8-port metal) or **NETGEAR GS108** (ProSAFE metal, lifetime warranty)
  - **TP-Link TL-SG108** (8-port steel housing, fanless)
  - *(5-port equivalents: NETGEAR GS305 / GS105 or TP-Link TL-SG105)*
- **Quantity:** 1 for the Cart (+ 1 matching 5- or 8-port unmanaged metal Gigabit switch for the Pit if the Pit does not already have one).

### 3.2 Cart Touchscreen Display & Mounts — **Required**
- **Requirements:** **10.1"–11.6" 1920×1080 IPS**, **10-point capacitive touch via USB** (plug-and-play HID), **HDMI input**, **metal housing**, **VESA 75×75 mm** threaded mounting holes.
- **Recommended Models:**
  - **Waveshare 11.6" Capacitive Touch Screen LCD (H) with Metal Case** (1080p IPS, toughened glass, 75×75 VESA, HDMI + USB touch) — best balance of screen readability from 4 ft away and rugged enclosure.
  - **Elecrow CrowVision 11.6" FHD IPS Touch Monitor** (metal housing, VESA 75×75, built-in speakers).
- **Mounting Hardware:**
  - **Lenovo ThinkCentre Tiny VESA Mount Bracket** — bolts the M80q rigidly to the cart frame or plate (do not rely on Velcro or zip ties alone).
  - **RAM Mounts (B-Size 1" or C-Size 1.5" Ball + 75×75 VESA Plate)** — locking aluminum mount so the touchscreen stays rigid over arena cable ramps.
- **Quantity:** 1 screen + 1 M80q bracket + 1 screen mount.

### 3.3 Powered USB 3.2 Hub / Tablet Charging Dock — **Required**
Never run multiple tablets off unpowered (bus-powered) USB ports; simultaneous video transfers and tablet charging will cause disconnects. Choose based on the debrief device platform:
- **Path A — USB-Synced Debrief Devices (Android Tablets) + Field Camera Tablet:**
  - **Primary Pick:** **StarTech 7-Port Industrial USB 3.2 Gen 2 (10Gbps) Hub (`HB31C5A2CME`)** — all-metal chassis, surface/DIN mounting brackets, 15kV ESD protection, external power supply with BC 1.2 charging (up to 2.4A/port), full 10 Gbps data.
  - **Prosumer Alternative:** **Sabrent** or **Plugable 7-Port Powered USB 3.2 (10Gbps) Aluminum Hub** with dedicated ≥48W–60W power brick.
- **Path B — Ethernet-Synced Debrief Devices (Windows 2-in-1 Tablets):**
  - **Multi-Port GaN USB-C PD Charger:** **Anker Prime / 747 (150W–200W)** or **UGREEN Nexode 200W** (4+ USB-C ports, powers 3 tablets at 45W+ each simultaneously).
  - **Single-Cable Dock Dongle (1 per tablet):** **USB-C to Gigabit Ethernet + 100W PD Pass-Through Adapter** (e.g., **Plugable USBC-E1000-PD**, **Cable Matters**, or **Anker**). Each tablet plugs in with **one USB-C cable** for both fast charging and 100 MB/s Gigabit Ethernet sync.
  - Plus a smaller powered 4-port USB 3.2 hub (e.g., **StarTech `HB31C2A2CME`**) if extra ports are needed for `MEDIA IN`.

### 3.4 Ruggedized Bulkhead Pass-Through Ports — **Strongly Recommended**
Protect the M80q and switch jacks from daily competition wear by routing all external cables through panel-mount couplers bolted to the cart frame:
- **Ethernet Bulkheads (`ROBOT`, `DRIVER STATION`, `PIT UPLINK`):** **Neutrik NE8FDP** (EtherCON D-series RJ45 feed-through couplers). Standard RJ45 cables plug directly into them; EtherCON shells can be added for locking retention on the Robot tether. **Quantity:** 3 (color-coded Red / Blue / Yellow).
- **USB-C Bulkhead (`MEDIA IN`):** **Cliff / Amphenol / Penn Elcom D-Series USB-C 3.2 (10Gbps) panel-mount feed-through** (uses the exact same 24 mm cutout as Neutrik EtherCON). **Quantity:** 1.
- **USB 3.2 SD Card Reader (Optional backup for GoPro SD card):** **Anker**, **Sabrent**, or **Lexar** USB 3.2 UHS-II SD reader. **Quantity:** 1.

### 3.5 Cables & Strain Relief — **Required**
- **Ethernet Cables (Cat6 Stranded Pure Copper, 24 AWG — never CCA):**
  - **Brands:** **Monoprice (Flexboot / SlimRun Cat6)**, **Cable Matters**, or **StarTech** with snagless molded boots.
  - **Internal Cart Patching:** 4–8× **1–2 ft** Cat6 cables (switch ↔ M80q, switch ↔ bulkheads, switch ↔ Ethernet debrief docks).
  - **External Tethers:** 1× **10–15 ft Red** (Robot tether), 1× **6–10 ft Blue** (Driver Station), 1× **15–25 ft Yellow** (Pit Uplink).
- **USB-C Data Cables (CRITICAL — Must Be Rated 10 Gbps + PD, Not USB 2.0 Charging Cables):**
  - **Brands:** **Cable Matters**, **Anker (10Gbps braided)**, **Plugable**, or **UGREEN**.
  - **Spec:** USB 3.2 Gen 2 (10 Gbps) / USB4, 100W PD, right-angle connector on the tablet end to prevent port damage in the dock.
  - **Quantity:** 1× for `MEDIA IN` + 1× per debrief tablet + 2 spares.
- **Display Cables:** 1× **2–3 ft High-Speed HDMI 2.0** cable + 1× shielded USB touch cable (matching touchscreen port).
- **Optional Audio:** If the M80q's built-in speaker is too quiet in the arena, add a compact USB/3.5mm speaker (**Creative Pebble** or **Anker SoundCore Mini**).

### 3.6 Detachable Shuttle SSD (Optional Fast-Turnaround Fallback)
- **Recommended Models:** **SanDisk Extreme Portable SSD (1 TB)** or **Crucial X9 Pro / X10 Pro (1 TB)** — IP65 rugged housing, USB 3.2 Gen 2 (10 Gbps), formatted **exFAT**, volume label `FRC_SHUTTLE`.
- **Quantity:** 1 (optional, for back-to-back match pit turnaround).

---

## 4. Post-Match Flight Crew Debrief Device Recommendation (2–3 Units on Cart)

These are the **2–3 devices housed on the cart** that automatically receive matched field video + robot/DS logs from the Cart PC and are unplugged by the flight crew for post-match debriefing (offline, with no cart Wi-Fi allowed). Recommendations prioritize **Lenovo hardware** (matching the ThinkCentre M80q Cart PC) and **exclude all Samsung devices** per team policy.

### Platform Comparison

| Criterion | Windows 11 x86-64 Tablet *(Top Pick)* | Android Tablet *(Strong Runner-Up)* | iPad (iPadOS) *(Not Recommended)* |
| :--- | :--- | :--- | :--- |
| **Native AdvantageScope (`.wpilog` + `.hoot` + synced video)** | **Yes — Full Desktop AdvantageScope** | No (requires custom HTML report or WebView app) | No (no standalone desktop app) |
| **Zero-Touch Automated Wired Cart Push** | **Yes** (single USB-C cable via GbE + PD dongle, ~5–10s sync) | **Yes** (USB 3.2 pre-authorized ADB push, ~5–10s sync) | **Poor** (USB Restricted Mode & periodic "Trust This Computer?" lockscreen prompts) |
| **Solves "Viewer App" Open Question?** | **Immediately (Day 1)** — zero custom app to build | Requires building/maintaining a viewer or report generator | Requires building/maintaining an iOS app or fragile workarounds |
| **Offline Battery & Ergonomics** | Good (stays at 100% on PD dock between matches) | Excellent (lightest, instant-on, longest standby) | Excellent |
| **Ecosystem Alignment** | Matches Windows 11 Lenovo Cart PC & Pit PC | Matches planned Android field-camera app | Separate ecosystem |

### Top Recommendation: **Lenovo x86-64 Windows 11 Detachable Tablet**
Choosing an Intel (x86-64) Windows 11 detachable tablet immediately resolves the open question of how flight crew will view both match video and robot telemetry offline: it runs **full Desktop AdvantageScope** natively (opening `.wpilog`, `.hoot`, and synced video together with zero conversion or custom viewer software), while staying inside the team's preferred Lenovo ecosystem.

- **Primary Model (Best Durability & Pit/Hallway Fit): Lenovo ThinkPad X12 Detachable Gen 2 (Intel)**
  - **Recommended Config:** Intel Core Ultra 5 (x86-64), **16 GB RAM**, **256 GB or 512 GB NVMe SSD**, Windows 11 Pro.
  - **Why:** **12.3" 3:2 400-nit anti-reflection Corning Gorilla Glass** touchscreen (cuts arena glare and is easy for 3–4 people to huddle around), **1.67 lbs** tablet weight, MIL-STD-810H ThinkPad durability, **2× USB-C ports** (1× Thunderbolt 4 + 1× USB 3.2 Gen 2 10 Gbps, both with PD 3.0), and 16 GB RAM handles large 200+ MB `.wpilog`/`.hoot` logs + 1080p60 video side-by-side effortlessly.
- **Value Lenovo Step-Down (Brighter Screen, More Modest Cost): Lenovo IdeaPad Duet 5i (Intel)**
  - **Recommended Config:** 12th/13th Gen Intel Core i5 U-series, **16 GB RAM**, **256 GB–512 GB SSD**, Windows 11.
  - **Why:** **12.4" 2.5K 500-nit** display (very bright for arena lighting), **2× full-function USB-C 3.2 Gen 1 (PD 3.0)** ports, ~1.85 lbs tablet-only weight, and full 16 GB RAM performance at a more modest tier than ThinkPad — simply add a rugged protective case since it is consumer-grade rather than MIL-STD.
- **Compact Lenovo Option: Lenovo IdeaPad Duet 3i (Intel N200)**
  - **Recommended Config:** Intel N200 (x86-64), 8 GB RAM, 128–256 GB storage, 11.5" 2K 400-nit screen (~1.53 lbs).
  - **Trade-off:** Lighter and fanless, but 8 GB RAM gives less headroom than 16 GB when opening large match logs alongside video in AdvantageScope.
- *(Note: Regardless of model, **stick strictly to Intel x86-64** — avoid ARM/Snapdragon Windows tablets to guarantee 100% native AdvantageScope and CTRE `.hoot` compatibility.)*
- **Cart Docking & Config Notes:**
  - Connect each tablet to the cart via **one USB-C cable** routed to a **USB-C to Gigabit Ethernet + PD pass-through dongle** plugged into the Cart's 8-port Gigabit switch and multi-port GaN PD charger.
  - Set Windows Power Plan to **"Never sleep while plugged in"** so tablets stay awake in the dock and sync automatically within seconds.
  - Put tablets in **Airplane Mode** at competitions (wired Ethernet still functions normally while Wi-Fi/Bluetooth stay off).

### Strong Runner-Up: **Lenovo USB 3.2 Android Tablet**
Choose this path **only if** the team prioritizes ultra-lightweight pure tablet ergonomics and is comfortable building either an auto-generated offline HTML debrief report (battery voltage graphs + video player) or a lightweight local Android viewer app.
- **Primary Android Pick (Best Value & Huddle Screen): Lenovo Idea Tab Pro**
  - **Why:** **12.7" 3K 144Hz IPS** screen (ideal for a multi-person flight crew huddle), **USB 3.2 Gen 1 (5 Gbps)** for fast zero-tap ADB video transfers (~5–8 seconds per clip even with screen off), and 10,200 mAh battery with 45W fast charging.
- **Step-Up Android Pick: Lenovo Yoga Tab Plus**
  - **Why:** Same **12.7" 3K 144Hz** size and **USB 3.2 Gen 1 (5 Gbps)** transfer speed, with faster Snapdragon silicon and anti-reflection display option.
- **Compact Handheld Android Pick: Lenovo Legion Tab (Gen 3+)**
  - **Why:** 8.8" screen with **dual USB-C ports** (up to USB 3.2 Gen 2 10 Gbps) and **hardware bypass charging** (keeps the battery cool and healthy while plugged into the cart all day). Best only if crew prefers one-handed portability over a larger huddle screen.
- **Critical Warning:** Avoid budget **Lenovo Tab M10 / M11** models for this role — their USB-C ports are capped at **USB 2.0 (480 Mbps)**, bottlenecking multi-tablet video pushes.

### Why iPads Are Not Recommended
While iPads are great media players, iPadOS does not run desktop AdvantageScope, sandboxes file storage, and enforces **USB Restricted Mode** / trust prompts that break hands-free wired syncing from the Cart PC. Either a **Lenovo x86-64 Windows detachable** or a **Lenovo USB 3.2 Android tablet** gives a dramatically smoother competition workflow.

### Required Accessories for All Debrief Devices (2–3 Sets)
- **Rugged Case with Hand Strap & Kickstand:** **UAG**, **OtterBox**, **Gumdrop**, or **Supcase** protective case (hand straps prevent drops during hallway huddles; confirm exact fit for ThinkPad X12 / IdeaPad Duet / Idea Tab Pro).
- **Matte Anti-Glare Tempered Glass Screen Protector:** Cuts overhead arena light reflections (especially helpful on IdeaPad Duet / Idea Tab glossy glass).
- **Physical Labeling:** Clear bold labels (`DEBRIEF 1`, `DEBRIEF 2`, `DEBRIEF 3`) matching the Cart touchscreen indicators.


---

## 5. Physical Cable Flow Diagrams (Single-NIC + Ethernet Windows Debrief Tablets)

These diagrams show the exact port-to-port physical cabling assuming **Single-NIC (`10.1.18.0/24`)** and **3× Lenovo Windows 11 x86-64 Debrief Tablets** docked over single-cable **USB-C (Gigabit Ethernet + Power Delivery)**.

### 5.1 Robot Cart Internal & External Cable Flow

> **Line legend:** Solid arrows (`-->`) = permanent internal cart wiring; dashed arrows (`-.->`) = crew-unpluggable field/debrief cables.

```mermaid
flowchart LR
    subgraph EXT["External Field Devices (Unpluggable)"]
        ROBOT["Robot VH-109 AUX Port<br/>roboRIO 10.1.18.2<br/>Limelights 10.1.18.11+"]
        DS["Driver Station Laptop<br/>10.1.18.5"]
        CAM["Field Camera Rig<br/>GoPro + Capture Card + Tablet"]
    end

    subgraph BULK["Cart Frame Bulkhead Panel"]
        B_ROB["RED Bulkhead<br/>Neutrik RJ45 (ROBOT)"]
        B_DS["BLUE Bulkhead<br/>Neutrik RJ45 (DS)"]
        B_MED["GREEN Bulkhead<br/>USB-C 10Gbps (MEDIA IN)"]
        B_PIT["YELLOW Bulkhead<br/>Neutrik RJ45 (PIT UPLINK)"]
    end

    subgraph CART_INT["Inside Cart Enclosure (Fixed Wiring)"]
        PWR["Cart Power Strip / Inverter<br/>(AC Out)"]
        SW["8-Port Metal Gigabit Switch<br/>(Unmanaged)"]
        M80Q["Lenovo ThinkCentre M80q Tiny<br/>Onboard RJ45: 10.1.18.250<br/>Wi-Fi/BT Disabled"]
        SCREEN["11.6-inch Metal Touchscreen<br/>(VESA Mounted)"]
        SSD["Optional Shuttle SSD<br/>(exFAT, Orange Pocket)"]
        GAN["200W 4-Port GaN<br/>USB-C PD Charger"]

        DONGLE1["USB-C GbE + PD Adapter #1"]
        DONGLE2["USB-C GbE + PD Adapter #2"]
        DONGLE3["USB-C GbE + PD Adapter #3"]
    end

    subgraph DEBRIEF["Cart Debrief Dock (1 USB-C Cable Each)"]
        TAB1["Lenovo Debrief Tablet 1<br/>10.1.18.245 (Airplane Mode)"]
        TAB2["Lenovo Debrief Tablet 2<br/>10.1.18.246 (Airplane Mode)"]
        TAB3["Lenovo Debrief Tablet 3<br/>10.1.18.247 (Airplane Mode)"]
    end

    %% External field cables into bulkheads
    ROBOT -.->|"Red Cat6 (10-15 ft)"| B_ROB
    DS -.->|"Blue Cat6 (6-10 ft)"| B_DS
    CAM -.->|"USB-C 10Gbps Cable"| B_MED

    %% Bulkheads to switch & M80q
    B_ROB -->|"Cat6 (Port 1)"| SW
    B_DS -->|"Cat6 (Port 2)"| SW
    SW <-->|"Cat6 (Port 3)"| M80Q
    SW <-->|"Cat6 (Port 4)"| B_PIT
    B_MED -->|"USB 3.2 Gen 2 (Rear USB-A)"| M80Q

    %% M80q peripherals
    M80Q -->|"HDMI (Video)"| SCREEN
    SCREEN -->|"USB (Touch Input)"| M80Q
    M80Q <-->|"USB 3.2 Gen 2 (Optional)"| SSD

    %% Debrief tablet single-cable merge (Ethernet + PD Power)
    SW -->|"Cat6 (Port 5)"| DONGLE1
    SW -->|"Cat6 (Port 6)"| DONGLE2
    SW -->|"Cat6 (Port 7)"| DONGLE3
    GAN -->|"USB-C PD (65W)"| DONGLE1
    GAN -->|"USB-C PD (65W)"| DONGLE2
    GAN -->|"USB-C PD (65W)"| DONGLE3
    DONGLE1 -.->|"Single USB-C (1GbE + Power)"| TAB1
    DONGLE2 -.->|"Single USB-C (1GbE + Power)"| TAB2
    DONGLE3 -.->|"Single USB-C (1GbE + Power)"| TAB3

    %% AC power feeds
    PWR -->|"Lenovo AC Brick"| M80Q
    PWR -->|"DC Brick"| SW
    PWR -->|"AC Cord"| GAN
    PWR -->|"5V/12V Power"| SCREEN
```

> **Switch Port 8** remains open as a spare diagnostic/programming port.

---

### 5.2 Pit Docking & Cloud Uplink Cable Flow

When the cart rolls back into the pit, crew plugs in **two cables** (Pit Power + Yellow `PIT UPLINK` Ethernet):

```mermaid
flowchart LR
    subgraph CART_DOCK["Robot Cart (Docked at Pit)"]
        CART_PWR["Cart Power Inlet"]
        B_PIT["YELLOW Bulkhead<br/>(PIT UPLINK, Switch Port 4)"]
        M80Q["ThinkCentre M80q<br/>10.1.18.250"]
        M80Q <--> B_PIT
    end

    subgraph PIT["Team Pit (Flat 10.1.18.0/24 Wired LAN — No Router/DHCP)"]
        PIT_WALL["Pit AC Power Strip"]
        PSW["Pit Unmanaged Gigabit Switch<br/>(Local Only)"]
        PIT1["Pit PC #1 (Windows 11)<br/>Wired: 10.1.18.240 (No Gateway)<br/>AdvantageScope + Drive Sync"]
        PIT2["Pit PC #2 (Optional)<br/>Wired: 10.1.18.241 (No Gateway)<br/>Mentor Debrief App"]
        MON1["Monitor 1<br/>AdvantageScope"]
        MON2["Monitor 2<br/>Mentor Debrief & Battery App"]
    end

    subgraph CLOUD["Internet & Stands (Client Uplink Only)"]
        INET["Venue Wi-Fi or Cellular<br/>(Connected on Pit PC Only)"]
        GD["Team Google Shared Drive<br/>(Central Database)"]
        WEB["Team Website Portal<br/>AdvantageScope Lite + Downloads"]
    end

    %% Pit docking connections
    PIT_WALL -.->|"AC Power Extension"| CART_PWR
    B_PIT -.->|"Yellow Cat6 (15-25 ft)"| PSW

    %% Pit local wired links
    PSW <-->|"Cat6"| PIT1
    PSW <-->|"Cat6"| PIT2
    PIT1 -->|"HDMI / DP"| MON1
    PIT2 -->|"HDMI / DP"| MON2

    %% Cloud upload
    PIT1 -.->|"Wi-Fi / Cellular (Auto-Sync)"| INET
    INET --> GD
    GD --> WEB
```

> **Single-PC Pit Variant:** If the pit uses **one** computer driving both monitors, omit `Pit PC #2` and connect both `Monitor 1` (HDMI) and `Monitor 2` (DisplayPort) directly to `Pit PC #1`.
