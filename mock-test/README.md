# Team 118 Hardware-in-the-Loop Mock Test Runbook

This folder prepares a **zero-risk, offline-capable hardware-in-the-loop test** of the Team 118 workflow using:
- **Testbed (Robot):** Team 118 roboRIO (`10.1.18.2`) + VH-109 radio (`10.1.18.1`)
- **Cart Machine (Windows 11):** `cart-hub` running at **`10.1.18.250:8080`**
- **Pit Machine + Pit Switch (Pit Station):** `pit-agent` running at **`10.1.18.240`** (dashboard `http://127.0.0.1:8090`, **Google Drive sync disabled** in `mock-test/pit-mock-config.yaml`)

---

## 1. Before You Start (Hardware Checklist)
1. **Cart Ethernet adapter** (onboard RJ45 or USB-to-Ethernet dongle) connected to the Cart machine.
2. **Testbed** powered on and configured for Team 118 (`10.1.18.2` roboRIO, generating WPILib `.wpilog` files into `/U/logs` or `/home/lvuser/logs`, plus optional CTRE `.hoot` logs in `/U/ctre-logs` or `/home/lvuser/ctre-logs`).
3. **Pit PC** connected to a **local-only Pit Switch** (ensure no router or external DHCP/lab switch is plugged into it during the test).
4. *(Optional)* **Spare USB flash drive** (for testing the **Detachable Shuttle SSD** workflow).
5. *(Optional)* **Second USB drive or SD card with a sample `.mp4` video** (for testing **Field Video offload**).

---

## 2. Prepare the Pit PC (Takes ~2 Minutes)
1. Copy the `mock-test/` folder and `pit-agent` release zip onto the Pit PC (or run from a local checkout). `setup-and-run-pit-pc.ps1` automatically prefers the release zip's bundled `python\python.exe`.
2. Find the Pit PC's wired Ethernet adapter name (`Get-NetAdapter` in PowerShell, usually `Ethernet`).
3. Open **PowerShell as Administrator** inside your mock bundle directory on the Pit PC and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup-and-run-pit-pc.ps1 -ConfigureNic "Ethernet"
   ```
   *(After the first run, you don't need Admin or `-ConfigureNic` anymore — just run `.\setup-and-run-pit-pc.ps1`.)*
4. Confirm the Pit Dashboard opens at **`http://127.0.0.1:8090`** and shows **Waiting for Cart Ethernet**.

---

## 3. Start Cart Hub on the Cart Machine
1. Connect the Cart machine's wired Ethernet adapter and find its adapter name (`Get-NetAdapter` in PowerShell).
2. Open **PowerShell as Administrator** in the repo root and run once to assign static `10.1.18.250/24` (no gateway) and open TCP port `8080` in Windows Firewall:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\start-cart-laptop.ps1 -ConfigureNic "<YourAdapterName>"
   ```
   *(Tip: Add `-Kiosk` to open Edge in fullscreen kiosk mode, or `-ResetData` to clear previous mock runs.)*
3. Confirm the Cart UI opens at **`http://127.0.0.1:8080`**.

---

## 4. Recommended End-to-End Test Scenarios

### Test A — Core Robot Offload & Pit Ethernet Sync (Must-Pass)
1. **Generate a real log:** Enable the testbed briefly (or ensure a `.wpilog` > 10 KB is in `/U/logs` or `/home/lvuser/logs`, or a `.hoot` in `/U/ctre-logs`) and disable so WPILib flushes.
2. **Plug Testbed into Cart:** Connect Ethernet from the testbed/cart switch to the Cart machine's wired Ethernet adapter.
   - Watch Card 1 show active transfer (gold top cap) → solid gold **`SAFE TO POWER OFF ROBOT`** + green lamp + chime.
   - *(Tip: Enabled non-FMS testbed runs auto-save to `<year>_<Event>/Test_<stamp>` as `Local only`; 0s-enabled disabled bench boots auto-park in `_UNSORTED`; FMS logs route to **Active Match** if set and matching, or open **Staged Triage** (`_STAGING_INBOX`) for 1-tap assignment.)*
3. **Unplug Testbed, Move Cart to Pit:** Unplug the testbed Ethernet cable and connect the Cart machine's Ethernet into the **Pit Switch**.
4. **Verify Automatic Pit Ingest:**
   - Within ~2–5 seconds, the **Pit PC Dashboard (`http://127.0.0.1:8090`)** shows `Cart Connected` with a green status lamp and pulls the match bundle into `C:\FRC_MatchData_MockTest\`.
   - Click **"Open in AdvantageScope"** on the Pit Dashboard and confirm the `.wpilog` (or `.hoot`) opens cleanly!

### Test B — Field Video Ingest & Match Pairing
1. Put a short `.mp4` clip (modified within the last 60 minutes) onto a USB flash drive or SD card inside a `DCIM` or `FRCMatchVideo` folder, and plug it into the Cart machine — OR import a clip from the Cart UI (**Import video manually**, `POST /api/media/upload`).
2. Watch Card 2 switch to **`SAFE TO UNPLUG`** (solid gold banner + green lamp) and confirm the video routes to your **Active Match** (or appears in **Staged Triage** for 1-tap assignment) and syncs incrementally to the Pit PC on next dock.

### Test C — Detachable Shuttle SSD Fast-Turnaround Handoff
1. Plug any spare USB flash drive into the Cart machine and initialize it once:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\init-shuttle-drive.ps1 -DriveLetter E
   ```
2. Watch Card 3 automatically mirror your match bundle(s) onto the USB drive (`SHUTTLE SSD: SYNCED`).
3. Tap **`Eject`** on the Cart Shuttle card → wait for **`Safe to unplug`** → unplug the drive.
4. Move the USB drive over to the **Pit PC** (with the Cart *disconnected* from the Pit Switch) and plug it in → confirm `pit-agent` automatically ingests any new files with zero duplicates!

### Test D — Bonus Competition Stress Tests
- **Mid-Transfer Cable Yank:** Start a pull from the testbed (or Pit sync) and yank the Ethernet cable halfway through. Replug and verify no corrupt `.part` files survive and the file finishes cleanly with valid SHA-256.
- **Driver Station Browser Check:** While the DS laptop is on the cart switch, open `http://10.1.18.250:8080/ds` (`POST /api/ds/upload` for `.dslog`/`.dsevents`) and confirm you can view live status and download the cached `.wpilog` from the Cart Hub without touching the roboRIO.
- **Simulated Limelight Rewind (Optional without physical Limelight):** Run `python -m tools.mock_limelight_http --host 127.0.0.1 --port 5801 --simulate-flush-seconds 6 --seed` in a second terminal and add `127.0.0.1:5801` to `limelights:` in `mock-test/cart-mock-config.yaml` to verify Limelight flush waiting and `.avi` → `.mp4` transcoding.

---

## 5. Cleanup After Testing
- **On the Cart machine:** Delete `data\mock_cart_hub` and `logs\mock_cart_hub` (or pass `-ResetData`), and set your Ethernet adapter back to DHCP if desired.
- **On the Pit PC:** Delete `C:\Team118_MockTest` and `C:\FRC_MatchData_MockTest` — nothing permanent (no Windows services or registry changes) was installed!
