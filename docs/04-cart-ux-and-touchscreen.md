# 04 — Cart Touchscreen UX & Interaction Design

The Cart Touchscreen is the primary human interface for the entire system. In the chaos between FRC matches — wearing safety glasses, possibly gloves, pushing a 150-lb robot through a crowded hallway — the UI must require **zero thinking and almost zero tapping**.

---

## 1. Core UX Principles

1. **Glanceable from 4 Feet Away (High-Contrast Starfield Theme):** Status is communicated by dark frosted-glass cards over a starfield backdrop, solid gold (`#D4A017`) primary/safe banners, and green/red status lamps rather than noisy color fills:
   - **Neutral Glass (`--glass` / `--raised`):** Idle / Not Connected
   - **Gold Top Cap + Crisp White Progress Bar:** Connected & Actively Transferring (MB/s + ETA) or Limelight Flushing
   - **Solid Gold Banner + Steady Green Status Lamp:** Complete & Verified — **SAFE TO UNPLUG / POWER OFF**
   - **Red Text / Solid Red Cap (`--red`):** Transfer Failed (with 1-tap **Retry** button) or Active Match badge
2. **Auto-First, Manual-Override Always Available:** The happy path requires **0 taps** — plug in the Robot, plug in the Media Tablet (zero taps on the tablet too!), wait for **`SAFE TO POWER OFF`**, unplug. Every card also has a clear secondary button (`Browse Logs`, `Pick Clip`) for edge cases.
3. **Glove-Friendly, Screen-Size-Agnostic Ergonomics:**
   - Responsive flex/grid layout scaling cleanly across **7" to 12" landscape capacitive touchscreens** (`1024×600` up to `1920×1080`).
   - Minimum touch target size: **60×60 px** (primary buttons **72px tall**).
   - High-contrast **Dark Mode** by default (easy to read under bright arena lights without blinding glare).
   - No hover required, zero tiny scrollbars, zero text typing required during normal operation (numeric keypad modal if manually entering a match number). Icon-only status controls additionally show a short description on hover/focus for desktop/mouse use — these are never needed to operate the screen.
4. **Audio Feedback (Optional Small USB Speaker/Buzzer):** Distinct pleasant chime when the **Media Tablet is safe to unplug** and when the **Robot is safe to power off** — crew doesn't even have to stare at the screen while pushing the cart.

---

## 2. Main Hub Dashboard (Home Screen)

95% of competition usage stays right on this single screen:

```text
+--------------------------------------------------------------------------------------------------+
|  EVENT: TXMAN       |  ACTIVE MATCH: [ Q42  ✎ ]   |  PIT: ● Offline       |  DS: ● Connected [⚙] |
+--------------------------------------------------------------------------------------------------+
|                                                                                                  |
|  +----------------------------+  +----------------------------+  +----------------------------+  |
|  |  1. ROBOT & LIMELIGHTS     |  |  2. FIELD VIDEO            |  |  3. PIT & SHUTTLE HANDOFF  |  |
|  |  STATUS: DOWNLOADING...    |  |  STATUS: COMPLETE ✓        |  |  SHUTTLE SSD: SYNCED ✓     |  |
|  |----------------------------|  |----------------------------|  |----------------------------|  |
|  |  ● roboRIO (10.1.18.2)     |  |  Device: Media Tab (ADB)   |  |  [  SHUTTLE SSD: Q42 ✓   ] |  |
|  |    FRC_..._TXMAN_Q42.wpilog|  |  Clip: VID_..._093012.mp4  |  |  Mirrored: 12/12 Matches   |  |
|  |    [████████████░░░]  78%  |  |  Size: 482 MB  (5.1 sec)   |  |  Free: 812 GB              |  |
|  |    9.4 MB/s · ~2s left     |  |                            |  |                            |  |
|  |                            |  |  +----------------------+  |  |  +----------------------+  |  |
|  |  ● LL-Front (10.1.18.11)   |  |  |   ✓ SAFE TO UNPLUG   |  |  |  |  ⏏ EJECT SHUTTLE SSD |  |  |
|  |    recording_0042.avi      |  |  |    GIVE TABLET TO    |  |  |  +----------------------+  |  |
|  |    [█████████░░░░░░]  62%  |  |  |     FLIGHT CREW      |  |  |                            |  |
|  |    18.2 MB/s · ~5s left    |  |  +----------------------+  |  |----------------------------|  |
|  |                            |  |                            |  |  PIT ETHERNET LINK         |  |
|  |  ● LL-Back  (10.1.18.12)   |  |                            |  |  ○ Plug into Pit Ethernet  |  |
|  |    Queued (145 MB)         |  |                            |  |    1 unsynced match (Q42)  |  |
|  |                            |  |                            |  |                            |  |
|  |  [ Browse / Pick Logs... ] |  |  [ Pick Different Clip ]   |  |  DS IP: 10.1.18.5          |  |
|  +----------------------------+  +----------------------------+  +----------------------------+  |
|                                                                                                  |
|  [ ● LIVE HUB ]                 [ ☰ MATCH ARCHIVE (12) ]                 [ 📡 NETWORK / DS ]     |
+--------------------------------------------------------------------------------------------------+
```

### When Robot Offload Finishes
Card 1 highlights with the solid gold **SAFE TO POWER OFF** verdict banner and steady green status lamp:
```text
+----------------------------+
|  1. ROBOT & LIMELIGHTS     |
|  STATUS: COMPLETE ✓        |
|----------------------------|
|  ✓ roboRIO: TXMAN_Q42 (66M)|
|  ✓ LL-Front: 1 clip (180M) |
|  ✓ LL-Back:  1 clip (145M) |
|                            |
|  +----------------------+  |
|  |  ✓ SAFE TO POWER OFF |  |
|  |      THE ROBOT       |  |
|  +----------------------+  |
|                            |
|  [ Browse / Pick Logs... ] |
+----------------------------+
```

---

## 2b. Debrief Devices Card (2–3 Tablets)

Once the match bundle (field video + robot logs + DS logs, as available) is on the Cart, docked debrief tablets pull it automatically (e.g., Windows 11 tablets running `tools/debrief_sync_client.py` and Desktop AdvantageScope). The touchscreen shows per-device status and a ready banner:

```text
+--------------------------------------------------+
|  4. FLIGHT CREW DEBRIEF DEVICES                  |
|--------------------------------------------------|
|  ✓ Debrief 1  Q42 video + logs    READY          |
|  ✓ Debrief 2  Q42 video + logs    READY          |
|  ● Debrief 3  [██████░░░░] 61%    SYNCING...     |
|                                                  |
|  +--------------------------------------------+  |
|  |  ✓ DEBRIEF DEVICES READY — GRAB DEBRIEF 1  |  |
|  +--------------------------------------------+  |
+--------------------------------------------------+
```

- Either all devices receive everything (any device can be grabbed), or the screen names which device has completed verification (`/api/debrief/ack`).

---

## 3. Solving the "Which Log File & Which Match?" Problem

This is one of the trickiest UX problems in FRC data capture. Here is how the Cart Hub makes it seamless using the robot's real WPILib log format:

### A. Automatic Robot Log Selection Logic
When the Team 118 roboRIO connects on `10.1.18.2`:
1. The Cart queries `/U/logs` (and `/home/lvuser/logs`) over SFTP.
2. It parses every `.wpilog` filename using the real WPILib `DataLogManager` naming conventions:
   - **FMS Match Log** (`FRC_YYYYMMDD_HHMMSS_<EVENT>_<P|Q|E><N>.wpilog`, e.g., `FRC_20260329_143001_TXMAN_Q42.wpilog` or `FRC_20260321_195500_TXHOU_E11.wpilog`) → Tagged with Event (`TXMAN`) and Match ID (`Q42`, `E11`, `P6`).
   - **Non-FMS Log** (`FRC_YYYYMMDD_HHMMSS.wpilog`, e.g., `FRC_20260320_140215.wpilog`) → Tagged as **`NO FMS / TEST`** with local timestamp and size.
   - **Boot Stub** (< 50 KB) → Hidden by default in auto-pull (still accessible in `Browse Logs`).
3. **Auto-Pull Rule:**
   - Pulls **all unsynced FMS Match Logs** from today — including **multiple logs for the same match number** (e.g., if the robot rebooted mid-match and generated both `FRC_20260626_213946_TXHOU1_Q23.wpilog` and `FRC_20260626_214023_TXHOU1_Q23.wpilog`, **both** are pulled into `2026_TXHOU1/Q23/robot/` without overwriting!).
   - If *no* new FMS Match Log exists (e.g., practice field or pit test), shows a big 1-tap button on Card 1: **`Download Latest Test Log (09:16 · 67.9 MB)`** — OR if "Auto-Pull Non-FMS Logs" mode is toggled on, pulls the single newest log > 500 KB automatically.

### B. Grouping Anonymous Videos & Limelight Clips with the Right Match
Neither an unlabeled Media Tablet clip (`VID_20260329_093012.mp4`) nor Limelight (`recording_0042.avi`) automatically knows it belongs to **`Q42`**. **Preferred path:** tagged filenames or a `<clip>.match.json` sidecar file label the match directly so the Cart files it immediately. For unlabeled files we use an **Active Match Session** state machine:

```mermaid
stateDiagram-v2
    [*] --> Idle: Cart Boot / Post-Pit Reset
    Idle --> ActiveMatch: FMS Log detected (sets Active = Q42)
    Idle --> ProvisionalSession: Field Video plugged in first (sets Active = PENDING)
    ProvisionalSession --> ActiveMatch: FMS Log arrives within 20 min (auto-merges into Q42!)
    ProvisionalSession --> ManualLabeled: User taps Match Pill & enters Q42
    ActiveMatch --> ActiveMatch: Limelight / Video / Robot files auto-group into Q42
    ActiveMatch --> Idle: New FMS Match detected (starts Q53) or user taps "New Session"
```

- **Key Benefit:** It doesn't matter whether the **Robot** gets plugged in first or the **Media Tablet** gets plugged in first!
  - If Robot plugs in first → Active Match immediately becomes **`Q42`** → video plugged in 30 seconds later lands straight inside `2026_TXMAN/Q42/video/`.
  - If Media Tablet plugs in first → video lands in a provisional session → Robot plugs in 1 minute later with `FRC_..._TXMAN_Q42.wpilog` → Cart automatically renames/merges the provisional session into `2026_TXMAN/Q42/`!
  - And at any moment, tapping **`ACTIVE MATCH: [ Q42 ✎ ]`** in the top bar opens a large touch keypad (**`P` / `Q` / `E`** + big digits **`0–9`**) matching WPILib's exact match types so crew can set or fix the match tag in 2 seconds.

---

## 4. Secondary Screens (Minimal & Focused)

### Screen 2: Browse / Pick Robot Logs Modal (Manual Override)
Opened via **`Browse / Pick Logs...`** on Card 1 when crew needs an older log or specific pit test:
```text
+----------------------------------------------------------------------------------+
|  SELECT ROBOT LOGS  (roboRIO Connected · /U/logs)                        [ ✕ ]   |
+----------------------------------------------------------------------------------+
|  [✓]  TXMAN Q42   FRC_20260329_143001_TXMAN_Q42.wpilog    66.3 MB   ✓ ON CART    |
|  [ ]  NO FMS      FRC_20260320_140215.wpilog              67.9 MB   NEW          |
|  [✓]  TXHOU E11   FRC_20260321_195500_TXHOU_E11.wpilog   243.1 MB   ✓ ON CART    |
|  [✓]  TXHOU1 Q23  FRC_20260626_214023_TXHOU1_Q23.wpilog   56.8 MB   ✓ ON CART    |
|  [✓]  TXHOU1 Q23  FRC_20260626_213946_TXHOU1_Q23.wpilog   18.1 MB   ✓ ON CART    |
|  ------------------------------------------------------------------------------  |
|  [ ] Show tiny boot logs (< 50 KB)                                               |
|                                                                                  |
|                                              [ DOWNLOAD SELECTED (1 · 67.9 MB) ] |
+----------------------------------------------------------------------------------+
```

### Screen 3: Match Archive Tab
Lets pit/flight crew verify at a glance that nothing was missed across the entire competition day:

| Match | Time (Local) | Robot Log(s) | Limelight | Field Video | Shuttle SSD | Pit Synced | Action |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Q53** | 11:56 AM | ✓ (168M) | ✓ (2 clips) | ✓ (482M) | ✓ | ⏳ Pending | `[ Details ]` |
| **Q42** | 09:45 AM | ✓ (66M) | ✓ (2 clips) | ✓ (510M) | ✓ | ✓ Synced | `[ Details ]` |
| **Q23** | 04:43 PM | ✓ (2 files · 75M) | ✓ (2 clips) | ✓ (465M) | ✓ | ✓ Synced | `[ Details ]` |

Tapping `[ Details ]` lets you:
- Reassign a misplaced video or non-FMS log to a different match.
- Re-queue a match to Pit or Shuttle SSD.
- See exact filenames and sizes (including multi-log matches after a reboot).
- Convert a Limelight `.avi` that reached the archive unconverted: the manifest panel flags it with *"Contains .avi clips"*, and the bundle file list offers **`Convert .avi to .mp4`**.

### Screen 4: Shuttle Safe-Eject Overlay
When tapping **`⏏ EJECT SHUTTLE SSD`**:
1. **Syncing State (Gold Top Cap, 1–3s):** *"Finishing final write to Shuttle SSD... DO NOT PULL YET."*
2. **Safe State (Solid Gold Banner + Green Lamp):** Full-card banner **`✓ SAFE TO PULL SHUTTLE SSD — Carry to Pit PC`** (dismisses automatically when USB disconnect is detected!).

### Screen 5: Settings & Diagnostics (Gear Icon — Hold 2s or Tap Pin)
Protected against accidental bumps while pushing the cart:
- Configure Team Number (`118` / `10.1.18.x`), Default Event Code, roboRIO IP (`10.1.18.2`), and Limelight IP list.
- Toggle **Auto-Pull FMS Match Logs**, **Auto-Pull Non-FMS Logs**, **Auto-Pull Limelights**, **Auto-Pull Field Video**, and **Audio Chimes**.
- Live Storage Bars (Cart NVMe free space + Shuttle SSD free space + "Archive/Clean Old Events").
- Live Hardware Diagnostics: Wired NIC link/IP (`10.1.18.250`), Ping roboRIO / Limelights / Pit PC (`10.1.18.240`), Media Adapters status (Authorized Android ADB devices / USB Storage), Restart Backend, Safe Shutdown Cart.

---

## 5. Driver Station Interaction

Because the Cart Hub serves its web app on the Cart LAN (`http://10.1.18.250:8080`), the Driver Station laptop can view live status and pull cached logs from any browser with zero UI install, while `tools/ds_log_pusher.py` automatically uploads new `.dslog` / `.dsevents` files:
- When the DS is plugged into the cart, `tools/ds_log_pusher.py` watches `C:\Users\Public\Documents\FRC\Log Files\` and pushes new **Driver Station logs** (`.dslog`, `.dsevents`) to `POST /api/ds/upload`.
- Bookmark `http://10.1.18.250:8080/ds` on the Driver Station browser.
- Whenever the DS is plugged into the cart, the Drive Team can view the live transfer status and click **`Download Q42 Log to DS`** (pulling directly from the Cart's NVMe cache over Gigabit Ethernet without hitting the roboRIO a second time!).

---

## 6. Boot Behaviour (Kiosk Without a Login)

The cart must survive an unattended power cycle: flip the switch on the cart and the Hub UI must be on screen a minute later, with nobody touching a keyboard.

| Piece | Owner | Behaviour |
| :--- | :--- | :--- |
| `Team118-CartHub` service | WinSW (Automatic) | Starts the web app at boot, **before** anyone logs in. Nothing about the backend needs a session. |
| Windows auto-logon | Winlogon registry | Signs the kiosk account in automatically, so an interactive session exists for a browser to draw into. |
| `Team118-CartKiosk` task | Task Scheduler (`AtLogOn`) | **Explorer mode only:** runs `C:\Team118\launch-kiosk.ps1`, which waits for `/api/health` and opens Edge/Chrome fullscreen at `http://127.0.0.1:8080`. |
| Kiosk shell (taskbar gone) | Per-user `Winlogon\Shell` | Replaces the kiosk account's shell with the launcher, so Explorer - and with it the taskbar, tray, clock and Start menu - never starts. |

Only the middle row is optional infrastructure: without it the cart stops at the Windows sign-in screen, which is what a stock install does after a reboot. Enable it once per cart with:

```powershell
powershell -ExecutionPolicy Bypass -File C:\Team118\current\deploy\enable-cart-kiosk.ps1
```

It prompts for the kiosk account's Windows password, enables `AutoAdminLogon`, removes the lock screen, stops the display timeout from demanding a password again, suppresses Edge first-run/restore prompts, and prints what the next boot will do.

**The taskbar is removed, not auto-hidden.** On a touchscreen, auto-hide is not enough: a swipe from the bottom edge (or a stray tap during a match) brings the taskbar and Start menu back over the Hub. So the default mode replaces the kiosk account's shell with `launch-kiosk.ps1`; when the browser exits the launcher reopens it, and if the browser cannot start at all it launches `explorer.exe` so the cart is recoverable instead of black. In this mode the `Team118-CartKiosk` task is disabled (two launchers would open two windows) and the provisioner skips re-registering it.

- `-KeepTaskbar` keeps Explorer and uses the `AtLogOn` task instead. The task is also registered **without the default 3-day execution limit**, which would otherwise close a cart left running over a weekend.
- The launcher runs the kiosk in its **own Edge profile** (`%LOCALAPPDATA%\Team118Kiosk`) and only ever starts a browser when no kiosk browser is running. Both are load-bearing: launching into an already-running Edge hands the URL to that instance and the launched process exits immediately, so a naive "relaunch when the browser exits" loop adds a new dashboard tab every couple of seconds.
- `-WriteLauncherOnly` rewrites `launch-kiosk.ps1` without touching auto-logon, shell or task settings (and validates the generated script before any of them change).
- `-Revert` restores the normal sign-in screen, the Explorer shell and the kiosk task.

> [!IMPORTANT]
> If the cart ever boots to a blank screen, `Ctrl+Alt+Del` still works (it is handled below the shell): Task Manager > File > Run new task > `explorer.exe`, then re-run the script with `-Revert`. `uninstall.ps1` also clears a dangling kiosk shell automatically, because its launcher file is about to be deleted.

> [!WARNING]
> Auto-logon keeps the Windows password in `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\DefaultPassword`, readable by anyone with local Administrator on that PC. The cart is physically controlled and its kiosk account is an admin account by design (it runs the installer), so this is accepted for the cart only. **Never** use a personal or domain account for the kiosk, and never enable auto-logon on the Pit PC, which holds the Google Drive credentials.

Keep the kiosk account's password free of a scheduled change, and if it is ever changed, re-run the script (auto-logon also silently stops working after a Windows Hello PIN change if the account has no password).
