# Team 118 Mock Test Runbook (Real Testbed + Laptop Cart + Existing Pit PC)

This folder prepares a **zero-risk, offline-capable mock test** of the Team 118 workflow using:
- **Testbed (Real Robot):** Team 118 roboRIO (`10.1.18.2`) + VH-109 radio (`10.1.18.1`)
- **This Laptop (Cart Computer):** `cart-hub` running at **`10.1.18.250:8080`**
- **Existing Pit PC + Pit Switch (Pit Station):** `pit-agent` running at **`10.1.18.240`** (dashboard `http://127.0.0.1:8090`, **Google Drive sync disabled** for this first test)

---

## 1. Before You Start (Hardware Checklist)
1. **Laptop USB-to-Ethernet dongle** plugged into this laptop.
2. **Testbed** powered on and configured for Team 118 (`10.1.18.2` roboRIO, generating WPILib `.wpilog` files into `/U/logs` or `/home/lvuser/logs`).
3. **Existing Pit PC** connected to the **existing Pit Switch** (make sure the Pit Switch is local-only — no router/lab UniFi switch plugged into it during the test!).
4. *(Optional)* **Spare USB flash drive** (for testing the **Detachable Shuttle SSD** workflow).
5. *(Optional)* **Second USB drive or SD card with a sample `.mp4` video** (for testing **Field Video offload**).

---

## 2. Prepare the Existing Pit PC (Takes ~2 Minutes)
1. Copy the entire folder **`releases\pit-pc-mock-bundle\`** from this laptop onto a USB drive and copy it onto the Pit PC Desktop.
2. Find the Pit PC's wired Ethernet adapter name (`Get-NetAdapter` in PowerShell, usually `Ethernet`).
3. Open **PowerShell as Administrator** inside `pit-pc-mock-bundle` on the Pit PC and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup-and-run-pit-pc.ps1 -ConfigureNic "Ethernet"
   ```
   *(After the first run, you don't need Admin or `-ConfigureNic` anymore — just run `.\setup-and-run-pit-pc.ps1`.)*
4. Confirm the Pit Dashboard opens at **`http://127.0.0.1:8090`** and shows **Waiting for Cart Ethernet**.

---

## 3. Start Cart Hub on This Laptop
1. Plug in your **USB-to-Ethernet dongle** and find its adapter name (`Get-NetAdapter` in PowerShell).
2. Open **PowerShell as Administrator** in the repo root and run once to assign static `10.1.18.250/24` (no gateway) and open TCP port `8080` in Windows Firewall:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\start-cart-laptop.ps1 -ConfigureNic "<YourAdapterName>"
   ```
   *(Tip: Add `-Kiosk` to open Edge in fullscreen kiosk mode, or `-ResetData` to clear previous mock runs.)*
3. Confirm the Cart UI opens at **`http://127.0.0.1:8080`**.

---

## 4. Recommended End-to-End Test Scenarios

### Test A — Core Robot Offload & Pit Ethernet Sync (Must-Pass)
1. **Generate a real log:** Enable the testbed briefly (or ensure a `.wpilog` > 10 KB is in `/U/logs` or `/home/lvuser/logs`) and disable so WPILib flushes.
2. **Plug Testbed into Cart (Laptop):** Connect Ethernet from the testbed/cart switch to the laptop's USB-Ethernet dongle.
   - Watch Card 1 turn **Blue (Downloading)** → **Green (`SAFE TO POWER OFF ROBOT`)** + chime.
   - *(Tip: Because the testbed is off-FMS, `auto_pull_non_fms_logs: true` is enabled. You can also tap `ACTIVE MATCH` in the top bar to tag it as `Q42` or test `Browse / Pick Logs`.)*
3. **Unplug Testbed, "Walk" Cart to Pit:** Unplug the testbed Ethernet cable, carry the laptop to the pit, and plug your laptop's Ethernet into the **existing Pit Switch**.
4. **Verify Automatic Pit Ingest:**
   - Within ~2–5 seconds, the **Pit PC Dashboard (`http://127.0.0.1:8090`)** turns green (`Cart Connected`) and pulls the match bundle into `C:\FRC_MatchData_MockTest\`.
   - Click **"Open in AdvantageScope"** on the Pit Dashboard and confirm the `.wpilog` opens cleanly!

### Test B — Field Video Ingest & Match Pairing
1. Put a short `.mp4` clip (modified within the last 60 minutes) onto a USB flash drive or SD card inside a `DCIM` or `FRCMatchVideo` folder, and plug it into the laptop — OR upload a clip from another device/browser via `http://10.1.18.250:8080/upload`.
2. Watch Card 2 turn **Green (`SAFE TO UNPLUG`)** and confirm the video lands inside the same match bundle and syncs incrementally to the Pit PC on next dock.

### Test C — Detachable Shuttle SSD Fast-Turnaround Handoff
1. Plug any spare USB flash drive into this laptop and initialize it once:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\init-shuttle-drive.ps1 -DriveLetter E
   ```
2. Watch Card 3 automatically mirror your match bundle(s) onto the USB drive (`SHUTTLE SSD: SYNCED`).
3. Tap **`EJECT SHUTTLE SSD`** on the Cart UI → wait for **`SAFE TO PULL SHUTTLE SSD`** → unplug the drive.
4. Walk the USB drive over to the **Pit PC** (with the laptop *disconnected* from the Pit Switch) and plug it in → confirm `pit-agent` automatically ingests any new files with zero duplicates!

### Test D — Bonus Competition Stress Tests (Highly Recommended)
- **Mid-Transfer Cable Yank:** Start a pull from the testbed (or Pit sync) and yank the Ethernet cable halfway through. Replug and verify no corrupt `.part` files survive and the file finishes cleanly with valid SHA-256.
- **Driver Station Browser Check:** While the DS laptop is on the cart switch, open `http://10.1.18.250:8080/ds` and confirm you can view live status and download the cached `.wpilog` from the Cart Hub without touching the roboRIO.
- **Simulated Limelight Rewind (Optional without physical Limelight):** Run `conda run -n pit-advantagescope python -m tools.mock_limelight_http --host 127.0.0.1 --port 5801 --simulate-flush-seconds 6 --seed` in a second laptop terminal and add `127.0.0.1:5801` to `limelights:` in `mock-test/cart-mock-config.yaml` to watch the Amber "Limelight Flushing" → Green flow!

---

## 5. Cleanup After Testing
- **On this laptop:** Delete `data\mock_cart_hub` and `logs\mock_cart_hub` (or pass `-ResetData`), and set your USB-Ethernet adapter back to DHCP if desired.
- **On the Pit PC:** Delete `C:\Team118_MockTest` and `C:\FRC_MatchData_MockTest` — nothing permanent (no Windows services or registry changes) was installed!
