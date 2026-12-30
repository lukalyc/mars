# Team 118 MARS — Competition Operator Quick Reference

**Print this 1-page card and laminate it for Pit, Cart & Debrief operators.**

---

## 1. Load-In Day (Pit Setup — Once Per Event)

1. Power on the **Pit PC**; wait for the Pit Agent dashboard (`http://127.0.0.1:8090`) to open.
2. Click the **Active Event** pill in the header and enter the event code (e.g. `Manor` → saved as `2026_Manor`).
3. Verify **Settings** (gear icon):
   - **AdvantageScope path** is set (if the *Open in AdvantageScope* button is greyed out, configure it here).
   - **Google Drive** auth shows connected (Pit uploads real match bundles automatically when online).
4. Dock the **Cart Hub** once to sync the active event (`2026_Manor`) onto the Cart automatically.

---

## 2. Before Every Match (Cart Operator)

1. On the **Cart Kiosk** touchscreen (`http://127.0.0.1:8080`), look at the top **Active Match** bar (boots into `UNSET` after power-on).
2. Tap **Practice (`P`)**, **Qual (`Q`)**, or **Elim (`E`)**, enter the match number (e.g. `Q42`), and tap **Save match**.
   - *Habit:* Set the match **before** going on the field so all post-match streams land in the right bundle immediately.

---

## 3. After Every Match (Cart Kiosk & Debrief Laptops)

1. Plug in the **Robot Ethernet**, **Driver Station**, and **Field Video** SD card / USB.
2. Wait for the **Safe to Power Off Robot** green indicator before turning off the robot breaker.
   - Cart pulls newest `.wpilog` / `.hoot` first, transcodes Limelight `.avi` → `.mp4`, and inspects `.wpilog` headers.
3. **If a popup appears:**
   - **Staged Triage (`StagedTriageModal`):** Appears if Active Match is `UNSET`, an FMS `.wpilog` disagrees with Active Match, or multiple runs arrived together. Tap **`Switch to <Match> & Save`** / **`Send to Active`** / **`Assign…`**, **`Test Run`**, or **`Park in Unsorted`** (`_UNSORTED`).
4. **Debrief Laptops (ThinkPad X12 Gen 1):** Keep plugged into Cart via **USB-C Gigabit Ethernet + PD** (with **Airplane Mode ON**). Wait until Cart shows green, then **unplug to auto-open** the touchscreen Video Browser (`http://127.0.0.1:8095/`) at the **Events** folder (`Test_*` runs are never synced).
   - Tap `Event` → `Match` → Video Source (`-5s`, `Play/Pause`, `+5s`, or tap/drag up the timeline bar to zoom `4×`/`10×`).
   - Need `.wpilog` telemetry? Leave **AdvantageScope** open and open files manually from Quick Access → **`FRC_DebriefData`** (`C:\FRC_DebriefData\<Event>\<Match>\`).

---

## 4. Returning to the Pit

1. Plug the **Cart Hub** into the Pit Ethernet switch.
2. Sync runs automatically:
   - **Match bundles (`P/Q/E`)** → Synced to Pit **and** queued for Google Drive + Web Portal.
   - **Test runs (`Test_<stamp>`)** (non-FMS enabled runs from pit/practice) → Synced to Pit locally; **never** uploaded to Google Drive unless manually moved to a match.
   - **Unsorted Vault (`_UNSORTED`)** (disabled/parked runs) → Synced to Pit locally; hidden in **Cart System → Unsorted Vault** and **Pit Settings / Pipeline → Unsorted Vault** if you ever need to recover a file.
3. In **Pit → Matches**, click any match to inspect files or launch **AdvantageScope** (both `.wpilog` and CTRE `.hoot` logs open directly in Desktop AdvantageScope; bundle-level launch selects `.wpilog` first and falls back to `.hoot` when no `.wpilog` is present).

---

## 5. Fixing Mistakes & Edge Cases

| Situation | What To Do |
|---|---|
| Wrong match was selected on Cart | Open **Matches / Archive**, select the file(s), and click **Move** (works on both Cart and Pit; moves propagate cleanly without re-syncing old files). |
| Non-FMS pit test ran while `Q42` was set | Auto-saved to a local **`Test_<stamp>`** run — no need to clear your Active Match. |
| "Open in AdvantageScope" button is greyed out | Open **Pit Settings** (gear icon) and set the AdvantageScope executable path. |
| Cart needs a software update at competition | On Pit, download and push the **Cart OTA Update**; tap **`Update Cart Now`** on the Cart touchscreen (no keyboard required). |
| Debrief Laptop needs a software update | Temporarily turn **Wi-Fi ON**, run **Start Menu → Team 118 MARS → Update to Latest Release** (or rerun `install.ps1`), then turn **Airplane Mode ON** before returning to the field. |
| Driver Station log sync needs to stop or restart behind the glass at FMS | Double-click **`STOP Team 118 MARS (Emergency)`** on the DS Desktop to stop it right away (never changes network or DS controller settings). If Windows asks for permission, click **Yes**. After you see **`[CONFIRMED]`**, press **Enter** to close the window. Double-click **`START Team 118 MARS (Driver Station)`** afterwards to resume automatic DS log syncing when docked to the Cart (click **Yes** if asked, then press **Enter** after **`[CONFIRMED]`**). |
