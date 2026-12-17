# Team 118 MARS — Competition Operator Quick Reference

**Print this 1-page card and laminate it for Pit & Cart operators.**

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
2. Tap **Practice (`P`)**, **Qual (`Q`)**, or **Elim (`E`)**, enter the match number (e.g. `Q42`), and tap **Set Match**.
   - *Habit:* Set the match **before** going on the field so all post-match streams land in the right bundle immediately.

---

## 3. After Every Match (Cart Kiosk)

1. Plug in the **Robot Ethernet**, **Driver Station**, and **Field Video** SD card / USB.
2. Wait for the **Safe to Power Off Robot** green indicator before turning off the robot breaker.
   - Cart pulls newest `.wpilog` / `.hoot` first, transcodes Limelight `.avi` → `.mp4`, and inspects `.wpilog` headers.
3. **If a popup appears:**
   - **Match Mismatch Warning:** The `.wpilog` FMS stamp disagrees with your selected Active Match. Tap **Switch to FMS Match** (recommended) or **Keep Current**.
   - **Multiple Runs / Staged Triage:** You skipped a previous plug-in cycle and multiple runs arrived. Select each grouped timestamp run and tap **Assign to Match** (e.g. `Q40`, `Q42`) or **Park in Unsorted** (`_UNSORTED`).
4. **Debrief Tablets:** Plug into the **Cart Gigabit Switch** via wired Ethernet / USB-C Ethernet (`10.1.18.0/24`; Wi-Fi & Bluetooth are disabled on the Cart per FRC rules) to stream H.264 `.mp4` field & Limelight video right at the field.

---

## 4. Returning to the Pit

1. Plug the **Cart Hub** into the Pit Ethernet switch.
2. Sync runs automatically:
   - **Match bundles (`P/Q/E`)** → Synced to Pit **and** queued for Google Drive + Web Portal.
   - **Test runs (`Test_<stamp>`)** (non-FMS enabled runs from pit/practice) → Synced to Pit locally; **never** uploaded to Google Drive unless manually moved to a match.
   - **Unsorted Vault (`_UNSORTED`)** (disabled/parked runs) → Synced to Pit locally; hidden in **System → Unsorted Vault** if you ever need to recover a file.
3. In **Pit → Matches**, click any match to inspect files or launch **AdvantageScope** (`.wpilog` opens directly; `.hoot` stays in the bundle for CTRE Tuner X).

---

## 5. Fixing Mistakes & Edge Cases

| Situation | What To Do |
|---|---|
| Wrong match was selected on Cart | Open **Matches / Archive**, select the file(s), and click **Move to Match** (works on both Cart and Pit; moves propagate cleanly without re-syncing old files). |
| Non-FMS pit test ran while `Q42` was set | Auto-saved to a local **`Test_<stamp>`** run — no need to clear your Active Match. |
| "Open in AdvantageScope" button is greyed out | Open **Pit Settings** (gear icon) and set the AdvantageScope executable path. |
| Cart needs a software update at competition | On Pit, trigger the **Cart OTA Update**; confirm on the Cart touchscreen (no keyboard required). |
