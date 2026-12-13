# Team 118 MARS · Flight-Crew & Pit-Crew Dress-Rehearsal Runbook

This guide runs the **100% real production Cart Hub and Pit Agent** on your actual Cart and Pit computers while a **3rd laptop** (your dev laptop) runs the **Competition-in-a-Box Simulator** on the lab switch.

---

## 1. Lab Topology & IP Table

Plug all three machines into the lab Ethernet switch:

| Machine | Role | Static IP | Dashboard / Console |
|---|---|---|---|
| **Dev Laptop** | Competition Simulator (Fake TBA + Fake roboRIO + 2× Fake Limelights + Director Console) | `10.1.18.200/24` | `http://127.0.0.1:8099` |
| **Cart PC** | Real Cart Hub + Touchscreen | `10.1.18.250/24` | `http://127.0.0.1:8080` |
| **Pit PC** | Real Pit Agent + AdvantageScope | `10.1.18.240/24` | `http://127.0.0.1:8090` |

*Optional spare USB flash drives:*
- **USB Stick A (Field Camera SD Card):** Any spare FAT32/exFAT flash drive.
- **USB Stick B (Shuttle SSD):** Any spare flash drive initialized once with `.\mock-test\init-shuttle-drive.ps1 -DriveLetter <E>`.

---

## 2. Launch Sequence (Takes ~60 Seconds)

1. **Dev Laptop (Simulator):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\start-competition-sim.ps1 -ConfigureNic "Ethernet" -ResetData
   ```
   Opens **Director Console** at `http://127.0.0.1:8099`.

2. **Cart PC (Real Cart Hub):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\start-cart-drill.ps1 -SimIp "10.1.18.200" -ConfigureNic "Ethernet" -ResetData -Kiosk
   ```

3. **Pit PC (Real Pit Agent):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\start-pit-drill.ps1 -SimIp "10.1.18.200" -ConfigureNic "Ethernet" -ResetData
   ```
   *(Uses local mock Drive `C:\FRC_MockDrive\FRC_MatchData_TEST` so real Google Drive is untouched. Pass `-UseRealDrive` to test real `rclone` uploads to `FRC_MatchData_TEST` on Google Drive.)*

4. **Verify Startup:**
   - Pit PC Pipeline tab shows **TBA & Event Schedule**: `TXSIM (Team 118 Lab Dress Rehearsal)` with 10 Team 118 matches.
   - Cart PC top bar event pill automatically updates to **`TXSIM`**.

---

## 3. Flight-Crew & Pit-Crew Certification Checklist

Select your **USB Stick A** in the Director Console's *Field Video Target* dropdown (or use *Push Directly to Cart HTTP* if you don't have a spare stick).

- [ ] **Drill 1 — Clean Match (`Q1`):**
  1. Click **Run Drill** on *1. Clean Match (Q1)* and toggle **Robot Tether: CONNECTED**.
  2. Cart pulls `Q1` `.wpilog`, `.hoot`, and both Limelight `.avi` clips (and transcodes `.mp4`). Wait for **`Safe to power off robot`**.
  3. Toggle **Robot Tether: OFF**, plug **USB Stick A** into Cart -> **`Just Arrived: Q1 (Auto-matched)`** banner appears.
  4. Connect Cart to Pit -> Pit syncs `Q1`, uploads to `FRC_MatchData_TEST/2026_TXSIM/Q1/`, and **Open in AdvantageScope** opens real Team 118 plot data.
- [ ] **Drill 2 — Late Field Video (`Q1` while `Q9` is active):**
  1. Click **Run Drill** on *2. Late Field Video* with **Robot Tether: CONNECTED**.
  2. Plug **USB Stick A** into Cart while `Q9` is active -> verify the late video lands in **`Q1`**, NOT `Q9`.
- [ ] **Drill 3 — Video Before Robot (`Q14`):**
  1. Run **3a**, plug **USB Stick A** -> video lands in **`PENDING`** (held off Drive on Pit).
  2. Run **3b** -> `Q14` `.wpilog` arrives -> **`PENDING`** auto-merges into **`Q14`** and uploads to Drive.
- [ ] **Drill 4 — Broken Camera Clock:**
  1. Run **4**, plug **USB Stick A** -> Cart flags **`Needs Review`** (never guesses blindly).
  2. Practice **1-tap `Move`** on Cart OR leave it and fix/approve from Pit PC.
- [ ] **Drill 5 — Match Replay (`Q19`):**
  1. Tap **Switch match → `Q19`** on Cart (**Manual Override**), run **5**, pull replay data -> verify both runs stay in **`Q19`**, then tap **`Auto`**.
- [ ] **Drill 6 — Dead Robot (No FMS Log, `Q25`):**
  1. Run **6**, plug **USB Stick A** -> verify Cart suggests **`Q25`** using TBA schedule + 30-min drift offset.
- [ ] **Drill 7 — Pit Test Run (Non-FMS):**
  1. Run **7** -> groups into one **`Test Run`**, syncs to Pit for AdvantageScope, stays **`Local only`** (never auto-uploads to `FRC_MatchData_TEST`).
- [ ] **Drill 8 — Back-to-Back (`Q31` + `Q38`) & Edit Convergence:**
  1. Run **8** -> verify `Q31` and `Q38` separate cleanly.
  2. Move a file on Pit PC -> verify it updates on Cart on next sync, deletes the old copy in `FRC_MatchData_TEST`, and re-plugging **USB Stick B (Shuttle)** does **not** resurrect the moved bundle.
- [ ] **Final Check:** Click **Check Cart & Pit Now** in the Director Console -> all checks **`[PASS]`**!
