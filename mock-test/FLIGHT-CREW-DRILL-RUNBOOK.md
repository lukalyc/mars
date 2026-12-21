# Team 118 MARS · Flight-Crew & Pit-Crew Dress-Rehearsal Runbook

This guide runs the **100% real production Cart Hub and Pit Agent** on your actual Cart and Pit computers while a **3rd laptop** (your dev laptop) runs the **Competition-in-a-Box Simulator** on the lab switch.

---

## 1. Lab Topology & IP Table

Plug all three machines into the lab Ethernet switch:

| Machine | Role | Static IP | Dashboard / Console |
|---|---|---|---|
| **Dev Laptop** | Competition Simulator (Fake TBA + Fake roboRIO + 2x Fake Limelights + Director Console) | `10.1.18.200/24` | `http://127.0.0.1:8099` |
| **Cart PC** | Real Cart Hub + Touchscreen | `10.1.18.250/24` | `http://127.0.0.1:8080` |
| **Pit PC** | Real Pit Agent + AdvantageScope | `10.1.18.240/24` | `http://127.0.0.1:8090` |
| **Debrief Laptop** *(optional)* | Real `debrief-agent` (ThinkPad X12 Gen 1) | `10.1.18.245/24` | `http://127.0.0.1:8095` |

*Optional spare USB flash drives:*
- **USB Stick A (Field Camera SD Card):** Any spare FAT32/exFAT flash drive.
- **USB Stick B (Shuttle SSD):** Any spare flash drive initialized once with `.\mock-test\init-shuttle-drive.ps1 -DriveLetter <E>`.

---

## 2. Launch Sequence (Takes ~60 Seconds)

1. **Dev Laptop (Simulator):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mock-test\start-competition-sim.ps1 -ConfigureNic "Ethernet" -ResetData
   ```
   Opens **Director Console** at `http://127.0.0.1:8099` (pass `--debrief-url http://127.0.0.1:8095` if running `debrief-agent` on the same machine or reachable URL).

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
   - Pit PC Dashboard shows Active Event **`TXSIM`** (set in `pit-drill.yaml`, with TBA disabled by default for offline-first competition workflow).
   - Cart PC top bar shows Active Event **`TXSIM`** with Active Match **`UNSET`** (unless an operator selects a match).
   - On first dock, confirm **Drill 10 (Pit Active Event Push)** propagates **`TXSIM`** cleanly to Cart Hub (`GET /api/event`).

---

## 3. Flight-Crew & Pit-Crew Certification Checklist

Select your **USB Stick A** in the Director Console's *Field Video Target* dropdown (or use **Push Directly to Cart HTTP (`POST /api/media/push`)** to exercise LAN push with `.match.json` metadata and SHA-256 ACK verification).

- [ ] **Drill 1 — Clean Match (`Q1`):**
  1. Set **Active Match → `Q1`** on Cart, click **Run Drill** on *1. Clean Match (Q1)*, and toggle **Robot Tether: CONNECTED**.
  2. Cart pulls `Q1` `.wpilog`, `.hoot`, and both Limelight `.avi` clips (and transcodes `.mp4`). Wait for **`Safe to power off robot`**.
  3. Toggle **Robot Tether: OFF**, plug **USB Stick A** into Cart -> **`Just Arrived: Q1`** banner appears.
  4. Connect Cart to Pit -> Pit syncs `Q1`, uploads to `FRC_MatchData_TEST/2026_TXSIM/Q1/`, and **Open in AdvantageScope** opens real Team 118 plot data.
- [ ] **Drill 2 — Late Field Video (`Q1` while `Q9` is active):**
  1. Click **Run Drill** on *2. Late Field Video* with **Robot Tether: CONNECTED** and **Active Match → `Q9`**.
  2. Plug **USB Stick A** into Cart while `Q9` is active -> verify Cart holds the late clip in **Staged Triage** (`_STAGING_INBOX`) rather than blindly attaching to `Q9`, then 1-tap assign it to **`Q1`**.
- [ ] **Drill 3 — Video Before Robot (`Q14`):**
  1. With Active Match **`UNSET`**, run **3a**, plug **USB Stick A** -> video lands in **Staged Triage (`_STAGING_INBOX`)** (held off Drive).
  2. Run **3b** -> `Q14` `.wpilog` clusters with the staged video in Staged Triage -> tap **`Assign to Q14`** and verify it uploads to Drive.
- [ ] **Drill 4 — Broken Camera Clock:**
  1. Run **4**, plug **USB Stick A** -> Cart holds the 2020 clip in **Staged Triage** (or tap **`Park Remaining`** to send to **`_UNSORTED` Vault**).
  2. Recover/assign it to a match from Cart or Pit **Unsorted Vault** (testing 2-step delete cancel/confirm on another run).
- [ ] **Drill 5 — Match Replay (`Q19`):**
  1. Keep **Active Match → `Q19`** on Cart (or assign the staged replay Run Card to `Q19` in Staged Triage), run **5**, pull replay data -> verify both runs stay in **`Q19`**.
- [ ] **Drill 6 — Dead Robot (No FMS Log, `Q25`):**
  1. Run **6**, plug **USB Stick A** -> works completely offline with TBA disabled: set Active Match **`Q25`** or assign the staged clip to **`Q25`** in **Staged Triage** (or park in `_UNSORTED`).
- [ ] **Drill 7 — Pit Test Run (Non-FMS) & Disabled Bench Boot (`_UNSORTED`):**
  1. Run **7** -> enabled non-FMS logs auto-save to `2026_TXSIM/Test_<stamp>` (`Local only`), sync to Pit for AdvantageScope, and stay off `FRC_MatchData_TEST` **and Debrief laptops**.
  2. *(Optional)* Run **9** -> 0s-enabled bench boot auto-parks in **`_UNSORTED` Vault** (never uploaded to Drive or synced to Debrief).
- [ ] **Drill 8 — Back-to-Back (`Q31` + `Q38`) & Edit Convergence:**
  1. Run **8** -> verify **Staged Triage** separates `Q31` and `Q38` into two Run Cards -> tap **`Assign`** on each.
  2. Move a file on Pit PC -> verify it updates on Cart on next sync, deletes the old copy in `FRC_MatchData_TEST`, and re-plugging **USB Stick B (Shuttle)** does **not** resurrect the moved bundle.
- [ ] **Drill 10 — Pit Active Event Push:**
  1. Click **Push Active Event from Pit** (or run Drill **10**) -> confirm Cart `GET /api/event` reflects `TXSIM` and clears the `UNSET` event guard.
- [ ] **Drill 11 — Field Recorder Dual-Angle LAN Push (`Q42`):**
  1. Run **11** -> pushes titled `Field-side` and `Full field` MP4 clips with `.match.json` metadata via `POST /api/media/push` and checks the Cart SHA-256 ACK.
  2. Confirm both clips appear under `Q42` (or Staged Triage when Active Match is `UNSET`/mismatched) and carry `title_card_seconds: 1.0`.
- [ ] **Drill 12 — Active-Match Mismatch Rescue (`Q10` vs `Q11`):**
  1. Set **Active Match → `Q10`**, run **12** -> drops a `Q11` FMS `.wpilog` and out-of-window field clip.
  2. Verify **`Q10` is untouched** and the `Q11` files appear in **Staged Triage** for clean 1-tap reassignment to `Q11`.
- [ ] **Debrief Laptop Match-Only & Disconnect Check:**
  1. Dock the Debrief Laptop (`10.1.18.245`) to the Cart switch -> wait for sync completion -> verify real matches (e.g. `Q1`, `Q42` with field video) appear and **zero** `Test_*` or `_UNSORTED` bundles appear.
  2. Unplug Ethernet -> confirm the Video Browser opens to the event/match browser (without auto-loading a clip) and plays clips offline with smooth seeking.
- [ ] **Final Check:** Click **Check Cart & Pit Now** in the Director Console -> all checks **`[PASS]`** (Cart active event, Staged Triage count, Field Recorder LAN push readiness, Drive gate, and optional Debrief match-only filter)!
