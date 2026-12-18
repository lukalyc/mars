# 07 — Cart Hardware Requirements, Cabling & Debrief Endpoints

This document defines the hardware requirements, port allocation, supporting peripherals, and **Lenovo ThinkPad X12 Gen 1** debrief laptop integration for the **Robot Cart Computing Hub**.

---

## 1. Cart Computing Hub Requirements

| Requirement | Specification |
| :--- | :--- |
| **Architecture / OS** | Compact x86-64 PC running **Windows 11 Pro** (Ubuntu 24.04 LTS Server also supported via `cart-hub/system/`) |
| **CPU / Memory** | 6-core x86-64 processor (capable of real-time H.264 FFmpeg transcoding) and **16 GB RAM** |
| **Storage** | **512 GB+ NVMe SSD** (internal match bundle staging and transcoding) |
| **Network Interface** | **1× Onboard Gigabit Ethernet (RJ45)** — single-NIC design eliminates USB Ethernet adapter failure points |
| **Display & Touch I/O** | **1× HDMI** (video out) + **USB-A** (capacitive HID touch input; **headless/keyboardless** in competition via fullscreen kiosk UI) |
| **Data I/O** | **3+ USB 3.2 ports** (Shuttle SSD, `MEDIA IN` field video pass-through, powered USB hub if needed) |
| **Audio** | Integrated speaker or 3.5 mm / USB speaker for completion chimes |
| **Wireless Compliance** | Built-in Wi-Fi & Bluetooth disabled in BIOS and OS (or internal M.2 wireless module removed) |

> [!NOTE]
> **v1.2+ Cart Processing & Keyboardless Operation:**
> - **Limelight H.264 Transcoding on Cart Hub:** `CartTranscodeWorker` (`ffmpeg_enabled: true`) converts Limelight MJPEG `.avi` clips to browser-ready H.264 (`yuv420p`) `.mp4` directly on the Cart Hub so ThinkPad X12 Gen 1 debrief laptops receive playable clips over Gigabit Ethernet immediately (`pit-agent` keeps FFmpeg disabled by default as an opt-in fallback). `install.ps1` installs/resolves `ffmpeg.exe` into `C:\Team118\current\bin` or `C:\ProgramData\Team118\bin` (or WinGet) for the `Team118-CartHub` service.
> - **Headless Touchscreen (No Keyboard Required):** Competition setup, Active Match selection (`MatchKeypadModal`), multi-run triage (`StagedTriageModal`), `_UNSORTED` recovery, and **Pit-to-Cart OTA bundle updates** are 100% touch-driven (`deploy/enable-cart-kiosk.ps1`). When docked at the Pit, the Pit PC downloads and verifies the signed release `.zip` (`.sha256` + Ed25519 `.sig`) and pushes the offline update bundle + any Pit-prepped Cart config overrides (`deploy/cart-config-migrations.json`) over `PIT UPLINK` once confirmed on the Cart touchscreen.

> [!WARNING]
> **FRC Radio Compliance (Mandatory Setup Step):**
> Do **not** attach external Wi-Fi antennas. Disable both **Wi-Fi and Bluetooth in BIOS** and in the OS (`deploy/provision-cart-win11.ps1` disables them on Windows; `carthub-rfkill.service` blocks them on Linux) before taking the cart to competition.

> [!NOTE]
> **Single-NIC Architecture:**
> The Cart Hub uses **only its single onboard Gigabit Ethernet port** (`10.1.18.250/24`, no gateway) connected to the Cart Gigabit switch. The Cart's `PIT UPLINK` bulkhead connects directly to the Cart switch so the Cart and Pit share one flat `10.1.18.0/24` wired LAN. See [02 — Architecture & Networking](02-architecture-and-networking.md) for the 3 operational rules.

---

## 2. Port Allocation Plan

| Hub Port | Connected Hardware | Function |
| :--- | :--- | :--- |
| **Rear RJ45 (Onboard 1GbE)** | Cart Unmanaged Gigabit Switch (`10.1.18.250/24`, no gateway) | Single wired NIC serving Robot (`10.1.18.2`), Limelights (`10.1.18.11+`), Driver Station, Ethernet-docked ThinkPad X12 Gen 1 Debrief Laptops, and Pit PC (`10.1.18.240`) |
| **Rear HDMI** | Cart Touchscreen Display (Video) | Fullscreen Cart Hub Kiosk UI |
| **Rear USB-A 3.2 #1** | Cart Touchscreen Display (USB Touch) | Driverless capacitive touch input |
| **Rear USB-A 3.2 Gen 2 #2** | Self-Powered USB 3.2 Gen 2 Hub *(if using USB-synced devices)* | High-speed data + charging for `MEDIA IN` and USB-docked peripherals |
| **Rear USB-A 3.2 Gen 2 #3** | Detachable Shuttle SSD (`FRC_SHUTTLE`) | Dedicated host port for background mirroring |
| **Front USB-C / USB-A** | `MEDIA IN` pass-through (shop-only maintenance keyboard/mouse if needed) | Quick access for field-side camera media; competition operation and OTA updates require no keyboard |

---

## 3. Supporting Cart Hardware Requirements

### 3.1 Cart Network Switch — **Required**
- **Requirements:** Strictly **unmanaged** Layer-2 Gigabit (`10/100/1000 Mbps`, zero STP/VLAN link-up delay), **metal fanless enclosure**, cart mounting capability.
- **Port Count:**
  - **8-Port (Recommended):** Handles Robot + Driver Station + Cart Hub (onboard RJ45) + `PIT UPLINK` bulkhead + 2–3 Ethernet-docked ThinkPad X12 Gen 1 debrief laptops + spare port on one switch.
  - **5-Port (Minimum):** Sufficient if debrief devices sync over USB instead of Ethernet.
- **Quantity:** 1 for the Cart (+ 1 matching unmanaged metal Gigabit switch for the Pit if the Pit does not already have one).

### 3.2 Cart Touchscreen Display & Mounts — **Required**
- **Requirements:** **10.1"–11.6" 1920×1080 IPS**, **10-point capacitive touch via USB** (plug-and-play HID), **HDMI input**, **metal housing**, **VESA 75×75 mm** mounting holes.
- **Mounting Hardware:** Rigid VESA bracket for the Cart Hub PC and locking aluminum VESA mount for the touchscreen so the assembly stays rigid over arena cable ramps.

### 3.3 Powered USB 3.2 Hub / Debrief Laptop Charging Dock — **Required**
Never run multiple debrief laptops off unpowered (bus-powered) USB ports; simultaneous video transfers and charging cause disconnects. Choose based on the debrief device platform:
- **Path A — USB-Synced Debrief Devices (Android Tablets) + Field Camera Tablet:**
  - Self-powered 10 Gbps USB 3.2 Gen 2 hub with metal chassis, ESD protection, and dedicated external power supply supporting BC 1.2 charging (up to 2.4A/port).
- **Path B — Ethernet-Synced Debrief Laptops (Lenovo ThinkPad X12 Gen 1 — Team Standard):**
  - Multi-port USB-C PD power supply capable of powering 3 ThinkPad X12 Gen 1 laptops simultaneously at 45W+ each.
  - **Single-Cable Dock Dongle (1 per laptop):** USB-C to Gigabit Ethernet + 100W PD pass-through adapter so each ThinkPad X12 Gen 1 plugs in with **one USB-C cable** for both charging and Gigabit Ethernet sync.

### 3.4 Ruggedized Bulkhead Pass-Through Ports — **Strongly Recommended**
Protect the Cart Hub and switch jacks from competition wear by routing external cables through panel-mount couplers bolted to the cart frame:
- **Ethernet Bulkheads (`ROBOT`, `DRIVER STATION`, `PIT UPLINK`):** Panel-mount D-series RJ45 feed-through couplers (color-coded Red / Blue / Yellow).
- **USB-C Bulkhead (`MEDIA IN`):** Panel-mount D-series USB-C 3.2 (10 Gbps) feed-through. **Quantity:** 1.
- **USB 3.2 SD Card Reader (Optional backup for camera SD cards):** USB 3.2 UHS-II SD reader. **Quantity:** 1.

### 3.5 Cables & Strain Relief — **Required**
- **Ethernet Cables (Cat6 Stranded Pure Copper, 24 AWG — never CCA):**
  - **Internal Cart Patching:** 4–8× **1–2 ft** Cat6 cables (switch ↔ Cart Hub, switch ↔ bulkheads, switch ↔ Ethernet debrief docks).
  - **External Tethers:** 1× **10–15 ft Red** (Robot tether), 1× **6–10 ft Blue** (Driver Station), 1× **15–25 ft Yellow** (Pit Uplink).
- **USB-C Data Cables (CRITICAL — Must Be Rated 10 Gbps + PD, Not USB 2.0 Charging Cables):**
  - **Spec:** USB 3.2 Gen 2 (10 Gbps) / USB4, 100W PD, right-angle connector on the laptop end to prevent port damage in the dock.
  - **Quantity:** 1× for `MEDIA IN` + 1× per debrief laptop + spares.
- **Display Cables:** 1× **2–3 ft High-Speed HDMI 2.0** cable + 1× shielded USB touch cable.

### 3.6 Detachable Shuttle SSD (Optional Fast-Turnaround Fallback)
- **Requirements:** Rugged IP65 USB 3.2 Gen 2 (10 Gbps) NVMe SSD formatted **exFAT**, volume label `FRC_SHUTTLE`, initialized with `.frc-shuttle.json` at the root.

---

## 4. Flight Crew Debrief Laptops (2–3 Lenovo ThinkPad X12 Gen 1 Units on Cart)

Team 118 standardizes on **Lenovo ThinkPad X12 Detachable Gen 1 (Windows 11 x86-64)** laptops housed on the cart to receive matched field video + robot/DS logs from the Cart Hub and disconnect for offline post-match debriefing (with **Airplane Mode ON** during competition).

### Platform Comparison

| Criterion | Lenovo ThinkPad X12 Gen 1 *(Team Standard)* | Android USB 3.2 Tablet *(Alternative)* | Locked-Down / USB-2.0 Tablet *(Not Recommended)* |
| :--- | :--- | :--- | :--- |
| **Native AdvantageScope (`.wpilog` + `.hoot` + synced video)** | **Yes — Full Desktop AdvantageScope** | No (requires custom HTML report or WebView viewer) | No |
| **Zero-Touch Automated Wired Cart Sync** | **Yes** (`debrief-agent` `Team118-DebriefAgent` WinSW service + `:8095` Video Browser over single USB-C GbE + PD cable) | **Yes** (USB 3.2 pre-authorized ADB push) | **Poor** (USB Restricted Mode trust prompts or 480 Mbps USB 2.0 bottlenecks) |
| **Offline Battery & Ergonomics** | Stays charged on PD dock between matches (15-min battery display timeout) | Light, instant-on, long standby | Varies |

### Technical Notes by Platform
- **Windows 11 x86-64 Laptops (Primary Team Standard — Lenovo ThinkPad X12 Detachable Gen 1):**
  - Intel **x86-64** architecture with a 12.3" 3:2 anti-glare touchscreen ensures full native compatibility with **Desktop AdvantageScope**, CTRE `.hoot` tooling, and touchscreen Video Browser controls.
  - **Storage Capacity vs. Competition Footprint (`256 GB` / `512 GB` NVMe):** At ~250–350 MB per match bundle (`.wpilog` + `.dslog` + field video + H.264 Limelight clips) and ~120 matches (~30–40 GB) per FRC event, after Windows 11 (~50–60 GB) and a `20 GB` free-space safety floor (`min_free_gb: 20.0`), a **256 GB X12 (~140 GB usable)** holds **~400–550 matches (~4–5 full events)** and a **512 GB X12 (~360 GB usable)** holds **~1,000+ matches (~9–10 events)** — comfortably exceeding the 1–2 event target, with automatic oldest-match eviction if space ever fills.
  - Connect via **one USB-C cable** routed through a **USB-C to Gigabit Ethernet + PD pass-through dongle** (`debrief-agent` auto-assigns `10.1.18.245`–`.247` regardless of which dongle/switch port is plugged in).
  - **ThinkPad X12 OS Power & Radio Settings (`provision-debrief-win11.ps1`):** Plugged in (AC) = **never sleep, hibernate, or turn off display** (`0`); Battery (DC) = **15-minute display timeout** (`monitor-timeout-dc 15`) with sleep, hibernation (`powercfg /h off`), USB selective suspend, and lid-close sleep all disabled. Keep **Airplane Mode ON** (Wi-Fi/Bluetooth off) during matches; toggle Wi-Fi back ON temporarily whenever rerunning `install.ps1` to pull updates.
- **Android USB 3.2 Tablets:**
  - Require **USB 3.2 (5–10 Gbps)** over USB-C (avoid USB 2.0-only models capped at 480 Mbps), pre-authorized ADB key (`~/.android/adbkey`), and a screen lock disabled (`None/Swipe`) for zero-tap pushes.
- **Physical Accessories (All Platforms):**
  - Protective case with hand strap and kickstand, matte anti-glare screen protector, and bold physical labels (`DEBRIEF 1`, `DEBRIEF 2`, `DEBRIEF 3`) matching the Cart touchscreen indicators.

---

## 5. Physical Cable Flow Diagrams (Single-NIC + Ethernet ThinkPad X12 Debrief Laptops)

These diagrams show the port-to-port physical cabling assuming **Single-NIC (`10.1.18.0/24`)** and **3× ThinkPad X12 Gen 1 Debrief Laptops** docked over single-cable **USB-C (Gigabit Ethernet + Power Delivery)**.

### 5.1 Robot Cart Internal & External Cable Flow

> **Line legend:** Solid arrows (`-->`) = permanent internal cart wiring; dashed arrows (`-.->`) = crew-unpluggable field/debrief cables.

```mermaid
flowchart LR
    subgraph EXT["External Field Devices (Unpluggable)"]
        ROBOT["Robot VH-109 AUX Port<br/>roboRIO 10.1.18.2<br/>Limelights 10.1.18.11+"]
        DS["Driver Station Laptop<br/>10.1.18.5"]
        CAM["Field Camera Rig<br/>Capture Device / Storage"]
    end

    subgraph BULK["Cart Frame Bulkhead Panel"]
        B_ROB["RED Bulkhead<br/>Panel RJ45 (ROBOT)"]
        B_DS["BLUE Bulkhead<br/>Panel RJ45 (DS)"]
        B_MED["GREEN Bulkhead<br/>USB-C 10Gbps (MEDIA IN)"]
        B_PIT["YELLOW Bulkhead<br/>Panel RJ45 (PIT UPLINK)"]
    end

    subgraph CART_INT["Inside Cart Enclosure (Fixed Wiring)"]
        PWR["Cart Power Distribution<br/>(AC Out)"]
        SW["8-Port Metal Gigabit Switch<br/>(Unmanaged)"]
        HUB["Cart Computing Hub (Win 11)<br/>Onboard RJ45: 10.1.18.250<br/>Wi-Fi/BT Disabled"]
        SCREEN["11.6-inch Metal Touchscreen<br/>(VESA Mounted)"]
        SSD["Optional Shuttle SSD<br/>(exFAT, Orange Pocket)"]
        GAN["Multi-Port 200W GaN<br/>USB-C PD Charger"]

        DONGLE1["USB-C GbE + PD Adapter #1"]
        DONGLE2["USB-C GbE + PD Adapter #2"]
        DONGLE3["USB-C GbE + PD Adapter #3"]
    end

    subgraph DEBRIEF["Cart Debrief Dock (1 USB-C Cable Each)"]
        TAB1["Debrief Laptop 1 (ThinkPad X12 Gen 1)<br/>10.1.18.245 (Airplane Mode)"]
        TAB2["Debrief Laptop 2 (ThinkPad X12 Gen 1)<br/>10.1.18.246 (Airplane Mode)"]
        TAB3["Debrief Laptop 3 (ThinkPad X12 Gen 1)<br/>10.1.18.247 (Airplane Mode)"]
    end

    %% External field cables into bulkheads
    ROBOT -.->|"Red Cat6 (10-15 ft)"| B_ROB
    DS -.->|"Blue Cat6 (6-10 ft)"| B_DS
    CAM -.->|"USB-C 10Gbps Cable"| B_MED

    %% Bulkheads to switch & Hub
    B_ROB -->|"Cat6 (Port 1)"| SW
    B_DS -->|"Cat6 (Port 2)"| SW
    SW <-->|"Cat6 (Port 3)"| HUB
    SW <-->|"Cat6 (Port 4)"| B_PIT
    B_MED -->|"USB 3.2 Gen 2 (Rear USB-A)"| HUB

    %% Hub peripherals
    HUB -->|"HDMI (Video)"| SCREEN
    SCREEN -->|"USB (Touch Input)"| HUB
    HUB <-->|"USB 3.2 Gen 2 (Optional)"| SSD

    %% Debrief laptop single-cable merge (Ethernet + PD Power)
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
    PWR -->|"DC Brick"| HUB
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
        HUB["Cart Computing Hub<br/>10.1.18.250"]
        HUB <--> B_PIT
    end

    subgraph PIT["Team Pit (10.1.18.0/24 Wired LAN + Optional Shared LAN Uplink)"]
        PIT_WALL["Pit AC Power Strip"]
        PSW["Pit Unmanaged Gigabit Switch<br/>(Cart + Pit PCs + Optional LAN Uplink)"]
        PIT1["Pit PC #1 (Windows 11)<br/>Wired: 10.1.18.240 (+ Pinned/DHCP LAN if Uplinked)<br/>AdvantageScope + Drive Sync"]
        PIT2["Pit PC #2 (Optional)<br/>Wired: 10.1.18.241 (+ Pinned/DHCP LAN if Uplinked)"]
        MON1["Monitor 1<br/>AdvantageScope"]
        MON2["Monitor 2<br/>Secondary Pit Display"]
    end

    subgraph CLOUD["Internet & Stands (Pit Uplink)"]
        INET["Pit Internet Uplink<br/>(Shared Wired LAN or Wi-Fi / Cellular)"]
        GD["Team Google Shared Drive<br/>(Central Archive)"]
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
    PSW -.->|"Shared Wired Uplink (Optional)"| INET
    PIT1 -.->|"Or Wi-Fi / Cellular (Auto-Sync)"| INET
    INET --> GD
    GD --> WEB
```

> **Single-PC Pit Variant & Shared-NIC Uplink:** If the pit uses **one** computer driving two monitors, omit `Pit PC #2` and connect both `Monitor 1` (HDMI) and `Monitor 2` (DisplayPort) directly to `Pit PC #1`. When the Pit Ethernet switch also carries venue/lab internet on that same wired cable, `deploy/lan-address.ps1` (`Set-TeamLanAddress`) keeps the gateway and DNS active (`pinned` / `alias` mode) so `rclone` uploads and Pit-to-Cart OTA release downloads continue working alongside `10.1.18.250` Cart sync and offline Cart bundle pushes.
