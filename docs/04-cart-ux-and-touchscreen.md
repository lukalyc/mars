# 04 — Cart Touchscreen UX & Interaction Design

The Cart Touchscreen is the primary human interface for the entire system. In the chaos between FRC matches — wearing safety glasses, possibly gloves, pushing a 150-lb robot through a crowded hallway — the UI must require **zero thinking, zero keyboard input, and almost zero tapping**.

---

## 1. Core UX Principles

1. **Glanceable from 4 Feet Away (High-Contrast Starfield Theme):** Status is communicated by dark frosted-glass cards over a starfield backdrop, solid gold (`#D4A017`) safe/action banners, and green/red status lamps rather than noisy color fills:
   - **Neutral Glass (`--glass` / `--raised`):** Standby / Waiting for link
   - **Active Gold Border + Progress Bar:** Offloading / Copying / Limelight Flushing (MB/s + ETA)
   - **Solid Gold Verdict Plane + Steady Green Status Lamp:** Complete & Verified — **Safe to power off robot** / **Unplug media tablet** / **Grab tablet**
   - **Red Text / Solid Red Cap (`--red`):** Transfer fault or Active Match selector control (`SET MATCH` / `Q42`)
2. **Auto-First, Operator-Driven Routing:** Before a match, the operator taps **`SET MATCH`** to pick `P`/`Q`/`E` + number. After the match, the happy path requires **0 taps** — plug in the Robot, Driver Station, and Field Media device, wait for **`Safe to power off robot`**, unplug. Every card also has clear secondary controls (`Browse roboRIO logs`, `Import video manually`) for edge cases.
3. **Glove-Friendly, Keyboardless Touchscreen Ergonomics:**
   - Responsive flex/grid layout scaling cleanly across **7" to 12" landscape capacitive touchscreens** (`1024×600` up to `1920×1080`).
   - Minimum touch target size: **60×60 px** (primary controls **52–68 px tall**).
   - High-contrast **Dark Mode** by default (easy to read under bright arena lights without blinding glare).
   - No hover required, no double-scrolling outer pages, and **no physical keyboard needed** on the Cart (match entry uses `MatchKeypadModal`, triage uses `StagedTriageModal`, and Cart software updates confirm via a single touchscreen tap while any new Cart config fields are pre-configured from the Pit PC).
4. **Audio Feedback (Optional USB / Integrated Speaker):** Distinct completion chimes when **Media tablet is safe to unplug**, **Robot is safe to power off**, and **Debrief laptop is ready** — crew doesn't have to stare at the screen while pushing the cart.

---

## 2. Main Hub Dashboard (`Live` Tab)

95% of competition usage stays right on the **`Live`** tab (`TopNavBar` + 2-column `LiveView`):

```text
+--------------------------------------------------------------------------------------------------+
| [118] [TXMAN ▾] | ( Live )  [ Archive  12 ]             [USB] [Pit] [DS] | [Chimes] [⚙ •]       |
+--------------------------------------------------------------------------------------------------+
|  (Optional) [!] 2 runs (4 files) ready to sort — Robot safe to power off           [ Sort Now ]  |
|  (Optional) [Auto-matched] FRC_..._140215.wpilog -> Test 04-01 14:02      [Move to Active] [OK]  |
+--------------------------------------------------------------------------------------------------+
|  +----------------------------------------------+  +------------------------------------------+  |
|  | [ Q42 ] Active match · 2026_TXMAN   [✎] 78%  |  |  Field video          [ 482 MB verified ]|  |
|  |         Switch match           9.4 MB/s · ~2s|  |  ✓ Unplug media tablet                     |  |
|  |  +----------------------------------------+  |  |    Android tablet clip saved to cart.    |  |
|  |  |  Hold robot power          [OFFLOADING]|  |  +------------------------------------------+  |
|  |  |  Pulling roboRIO footage — 52 / 66 MB  |  |  [ ↑ Import video manually              > ]  |
|  |  |  [████████████████░░░░░░░░░░░░░░░░░░]  |  +------------------------------------------+  |
|  |  +----------------------------------------+  |  +------------------------------------------+  |
|  +----------------------------------------------+  |  Debrief tablets         1 ready · 1 sync|  |
|  +----------------------------------------------+  |  +------------------------------------+  |  |
|  |  Robot & Limelights          [2 of 3 verif.] |  |  | Debrief 1    [● Q42 ready]         |  |  |
|  |  ✓ roboRIO (10.1.18.2)   66.3 MB  Verified   |  |  | Grab tablet                        |  |  |
|  |  ✓ ll-front (10.1.18.11) 180 MB   Verified   |  |  +------------------------------------+  |  |
|  |  ↓ ll-back (10.1.18.12)  62% · 18.2 MB/s     |  |  | Debrief 2                    61%   |  |  |
|  |  [ 📁 Browse roboRIO logs               > ]  |  |  | Syncing match bundle to tablet…    |  |  |
|  +----------------------------------------------+  +------------------------------------------+  |
+--------------------------------------------------------------------------------------------------+
```

### Top Navigation Bar (`TopNavBar`)
- **Left:** Team `118` wordmark, **Active Event pill** (displays the Pit-inherited event code, e.g., `TXMAN`; tapping opens `EventPickerModal`), and segmented **`Live`** / **`Archive (<count>)`** pill tabs.
- **Right:** Contextual status popovers for **USB Shuttle** (shows mirror progress + **`Eject Shuttle SSD`**), **Pit PC** (shows Online/Offline, pending bundles, and **`Recheck`**), **DS** indicator, **Audio Chimes** toggle, and **System Cog** (shows an active badge dot when a Pit-to-Cart OTA update is ready).

### Cold-Start `UNSET` Match Control & Power Verdict
- **Cold-start `UNSET` state:** On boot, `ActiveMatchSession` starts in `mode = "idle"` with `display_name = "UNSET"` (rendered on the top-left match control as **`SET MATCH`** / `"No active match set"`). There is **no** "Start New Session" button — tapping the red-capped match control at any time opens `MatchKeypadModal` (`P` Practice / `Q` Quals / `E` Elims + digits `0–9`, `CLR`, `DEL`).
- **When Robot Offload Finishes:** The verdict plane switches to solid gold (**`Safe to power off robot`** · **`VERIFIED`**) with steady green status indicator and chime.

### Debrief Devices Card (2–3 ThinkPad X12 Gen 1 Laptops)
Team 118 uses **Lenovo ThinkPad X12 Gen 1** laptops (Windows 11 x86-64) running headless **`debrief-agent`** (`Team118-DebriefAgent`, loopback touch Video Browser at `http://127.0.0.1:8095/`, and independent Desktop AdvantageScope access against `C:\FRC_DebriefData`). Once a real match bundle (field video, robot logs, DS logs, and Cart-transcoded Limelight `.mp4` clips; `Test_*` and `_UNSORTED` are excluded) is ready on the Cart, docked debrief laptops pull it automatically over USB-C Gigabit Ethernet:
- Displays per-device tiles showing live sync `%`, ready status lamp when `/api/debrief/ack` completes (`Grab tablet`), and free-GB disk telemetry.
- When `CartTranscodeWorker` is converting Limelight MJPEG `.avi` → H.264 `.mp4`, the card header reports `Converting <filename> → .mp4`.

---

## 3. Operator-Driven Event, Match & Multi-Run Triage

MARS uses deterministic, offline-first operator routing (The Blue Alliance UI integration is retired; see [TBA Deprecation & Hardware Notes](tba-deprecation-and-hardware-notes.md)).

### A. Pit-Inherited Active Event (`2026_<EventCode>`)
- The **Pit PC** owns the authoritative Active Event name (entered once at load-in, e.g., `Manor` → folder `2026_Manor/`).
- Whenever the Cart docks to Pit Ethernet (`POST /api/event`) or mounts an initialized `FRC_SHUTTLE` drive (`.frc-event.json`), the Cart **unconditionally inherits** the Pit's Active Event (`apply_pit_active_event`).
- Tapping the event pill in `TopNavBar` (or **`Switch Active Event`** in **System & settings**) opens `EventPickerModal` (`"Inherited from Pit PC when connected."`), allowing manual local switching or selecting **`Practice (TEST)`** for off-event shop work.

### B. Automatic Robot Log Inspection & Routing (`RobotLogWorker`)
When the roboRIO connects on `10.1.18.2`, Cart Hub scans `/U/logs`, `/media/sda1/logs`, `/home/lvuser/logs`, `/U/ctre-logs`, `/media/sda1/ctre-logs`, and `/home/lvuser/ctre-logs` over SFTP, skipping boot stubs (`< 50 KB`) unless manually selected, and inspects every `.wpilog` header (`inspect_wpilog`) for enabled duration, Auto, and Teleop segments:

1. **Disabled-Only Runs (`0s` enabled) → `_UNSORTED` Vault:**
   - Automatically parked into `_UNSORTED/<timestamp>/` (`bundle_kind="unsorted"`, `drive_approval="local_only"`).
   - Syncs locally to Pit PC for inspection in the Unsorted Vault, is excluded from Debrief laptops and the main Archive list, and is **never** uploaded to Google Shared Drive unless manually assigned to a match.
2. **Enabled Non-FMS Runs (Pit / Practice Tests) → Local-Only Test Runs (`Test_<stamp>`):**
   - Automatically saved under `2026_<EventCode>/Test_<YYYYMMDD_HHMMSS>/` (`bundle_kind="test"`, `drive_approval="local_only"`) **without clearing or altering the Cart's Active Match**.
   - Surfaces a live arrival banner (`live-arrival-banner`) on the `Live` screen (`<filename> → Test ...`, reason `"Non-FMS test run (local only)"`) with **`Move to Active`**, **`Move`**, and **`OK`** buttons, and appears under the **`Test Runs`** filter in Archive. Never uploaded to Google Drive unless moved to a match.
3. **Single FMS Match Log Matching Active Match → Direct Match Bundle:**
   - If the operator already set `Q42` and a single `..._Q42.wpilog` arrives, it routes directly into `2026_<EventCode>/Q42/robot/` (preserving multiple `.wpilog` files on mid-match reboots without overwriting).
4. **Mismatches, Multiple Missed Runs, or `UNSET` Active Match → `StagedTriageModal`:**
   - Files stay in `_STAGING/INBOX` (`_STAGING_INBOX`) and are grouped into cohesive Run Cards by `group_staged_runs()` — while **`Safe to power off robot`** already turns true because all files are verified on Cart NVMe.

### C. `StagedTriageModal` (Multi-Run & Mismatch Triage)

```mermaid
flowchart TD
    IN["Staged files in _STAGING/INBOX"] --> GRP["group_staged_runs(): cluster .wpilog, .hoot, .dslog, video & Limelight"]
    GRP --> MODAL["StagedTriageModal opens automatically (or via 'Sort Now' banner)"]
    MODAL --> FMS["FMS Match Card: 'Switch to Q42 & Save' / 'Send to Q42'<br/>(+ optional Rescue checkbox for recent Active Match files)"]
    MODAL --> ACT["'Send to Active' / 'Assign…' (MatchKeypadModal)"]
    MODAL --> TST["'Test Run' (local-only Test bundle)"]
    MODAL --> UNS["'Park in Unsorted' / 'Park Remaining in Unsorted & Close' (_UNSORTED Vault)"]
```

- **What `StagedTriageModal` shows per Run Card:**
  - Group title (`Q42 (FMS)`, `Robot Run · 2:15 PM`, `Field Video · 2:16 PM`, `Driver Station · 2:15 PM`, or **`Unstamped Limelight Clips`** when camera clocks are unsynced).
  - FMS badge (`FMS: Q42`), WPILib inspection badge (`Enabled 148s` or `Disabled only`), file count, total size, and expandable per-file checkbox list.
  - **Mismatch Rescue Checkbox:** When a staged FMS run disagrees with the currently selected Active Match (e.g., robot log says `Q42` while Active Match was still `Q41`), a warning card offers *"Also move `<recent files>` from `Q41` → `Q42`"* so video/DS clips that arrived seconds earlier move together cleanly.
- **Non-blocking workflow:** Operators can tap **`Decide Later`** (keeping the persistent **`Sort Now`** warning banner at the top of `Live`) or **`Park Remaining in Unsorted & Close`**.

### D. Grouping Field Video & Limelight Clips
- **Explicit Match Tags:** Tagged filenames (e.g., `TXMAN_Q42_clip.mp4`) or `<clip>.match.json` sidecar files route directly to that match.
- **Unlabeled Clips:** Route to the Active Match if set (`mode === "active"`) and no staged triage is pending; otherwise route into a provisional bundle (`PROV_*`) or `_STAGING_INBOX` for `StagedTriageModal` assignment.

---

## 4. Secondary Screens & Modals

### Screen 2: Browse / Pick Robot Logs (`BrowseLogsModal`) & Manual Video Import (`PickMediaModal`)
Opened via **`Browse roboRIO logs`** or **`Import video manually`** on the `Live` view to manually pull older logs, non-FMS logs, boot stubs (`< 50 KB`), or local/uploaded video files.

### Screen 3: Match Archive Tab (`ArchiveView`) — Split-Pane Scrolling
Viewport-locked (`overflow-hidden`) master-detail split layout designed for touchscreens without nested outer scrollbars:
- **Filter Pills:** **`All (<N>)`**, **`Matches`**, and **`Test Runs (<N>)`**.
- **Independent Pane Overflow Scrolling:** Both the left match list pane and the right selected-match manifest pane measure their own overflow (`useHasOverflow` + `useRubberBand` elastic wheel overscroll in `useSmartScroll.ts`) and activate clean internal scrolling **only** when that pane overflows.
- **Selected Match Manifest & File Modal:** Right pane displays `USB shuttle` and `Pit PC` sync capsules, categorized summary rows (Robot telemetry, CANivore `.hoot`, Driver Station `.dslog`, Limelight clips, Field video), and **`Open <Match> files`**. Inside the detail modal, operators can:
  - Select individual or multiple files to **`Move`** / **`Move selected`** to another match or Test Run.
  - Tap **`Confirm Match`** for `pending_review` bundles or **`Change match label`** (`MatchKeypadModal`).
  - Tap **`Convert .avi to .mp4`** on any unconverted Limelight `.avi` clip (`POST /api/bundles/{id}/transcode`).

### Screen 4: System & Settings Tab (`SystemView`)
Opened from the top-right **gear icon** (no keyboard required):
- **Hardware & Connections:** Live status rows for `roboRIO` (`10.1.18.2`), `Pit PC` (`10.1.18.240` with **`Recheck`** button), `Media tablet` (ADB), `USB shuttle` (`FRC_SHUTTLE` free space), and `FFmpeg transcoder` (shows active `.avi → .mp4` file or readiness), plus **`Run check`** (`GET /api/diagnostics`).
- **Cart NVMe Storage, Event Switcher & `_UNSORTED` Vault:**
  - Storage usage bar (`GB free`).
  - **`Switch Active Event (<CODE>)`** button opening `EventPickerModal`.
  - **`Unsorted vault (<N> files)`** button (`UnsortedVaultModal`, backed by `GET /api/unsorted`), letting pit/cart crew inspect disabled/parked runs, **`Assign`** selected files to a match or Test Run, or **`Delete`** unwanted boot logs.
- **Driver Station Portal Link:** Quick card pointing to `10.1.18.250:8080/ds`.
- **Software Updates (Keyboardless Pit-to-Cart OTA Confirmation):**
  - Displays current version (`v<app_version>`). When connected to Pit Ethernet and Pit advertises a newer signed release (`POST /api/update/notify`), the System cog shows a notification dot and this card shows **`v<version> ready via Pit PC`** with **`Update Cart Now`** (`POST /api/update/request`) and **`Later`** (`POST /api/update/dismiss`).
  - For safety, the Cart **refuses** unconfirmed installs (`409` on `POST /api/update/apply`) until **`Update Cart Now`** is tapped on the Cart touchscreen. Once tapped, Pit pushes the verified release package + any Pit-prepped Cart config overrides over Pit Ethernet, and Cart displays live step progress (`Requested from Pit PC` → `Receiving package` → `Install & restart`) and live installer log output (`/api/update/log`).
  - Includes a 2-step **`Restart Cart Hub`** control (`POST /api/system/restart`).
- **Auto-Ingest Rules & Identity:** Tactile toggle switches for `FMS match logs`, `Non-FMS logs`, `CTRE .hoot logs`, `Limelight clips`, `Convert Limelight to MP4` (`ffmpeg_enabled`), `Field video`, and `Completion chimes`, plus `Team number` (locked), `Default event`, and `roboRIO host`.

---

## 5. Driver Station Interaction

Because the Cart Hub serves its web app on the Cart LAN (`http://10.1.18.250:8080`), the Driver Station laptop can view live status and pull cached logs from any browser with zero UI install, while the 5th MARS role (**Driver Station**, WinSW service **`Team118-DsCompanion`**) runs `tools/ds_log_pusher.py` at `BelowNormal` priority (lean Python venv with no `fastapi`/`uvicorn` and **zero NIC, firewall-IP, or DS gamepad/settings changes**):
- **Automatic dock-gated sync:** Watches `C:\Users\Public\Documents\FIRSTDriverStation\Logs` for **2027 `FIRST_DS_*.wpilog`** logs (and legacy 2026 `.dslog` / `.dsevents` in `C:\Users\Public\Documents\FRC\Log Files\`), staying dormant during matches on the field and uploading automatically to `POST /api/ds/upload` only when docked to the Cart switch.
- **Two Desktop shortcuts for FMS operators (behind the glass):** Provisioning creates **`STOP Team 118 MARS (Emergency)`** (`deploy/ds-emergency-stop.ps1`) and **`START Team 118 MARS (Driver Station)`** (`deploy/ds-start-companion.ps1`) with a zero-UAC fast path (via safe interactive-user service ACL), UAC `-Verb RunAs` fallback (click **Yes** if Windows prompts), `Win32_Process` sweep, and `[CONFIRMED]` status banners (press **Enter** to close) so operators can kill or restart the companion immediately during a match without hunting through Services.
- Bookmark `http://10.1.18.250:8080/ds` on the Driver Station browser.
- Whenever the DS is plugged into the cart, the Drive Team can view match bundles and download cached `.wpilog` / `.hoot` / video files directly from the Cart's NVMe cache over Gigabit Ethernet without hitting the roboRIO a second time.

---

## 6. Boot Behaviour (Kiosk Without a Login)

The cart must survive an unattended power cycle: flip the switch on the cart and the Hub UI must be on screen a minute later, with nobody touching a keyboard.

| Piece | Owner | Behaviour |
| :--- | :--- | :--- |
| `Team118-CartHub` service | WinSW (Automatic) | Starts the web app at boot, **before** anyone logs in. Nothing about the backend needs a session. |
| Windows auto-logon | Winlogon registry | Signs the kiosk account in automatically, so an interactive session exists for a browser to draw into. |
| `Team118-CartKiosk` task | Task Scheduler (`AtLogOn`) | **Explorer mode only:** runs `C:\Team118\launch-kiosk.ps1`, which waits for `/api/health` and opens Edge/Chrome fullscreen at `http://127.0.0.1:8080`. |
| Kiosk shell (taskbar gone) | Per-user `Winlogon\Shell` | Replaces the kiosk account's shell with the launcher, so Explorer — and with it the taskbar, tray, clock and Start menu — never starts. |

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
