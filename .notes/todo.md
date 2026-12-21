# Todo

Sorted by **reasoning & effort required** (easiest/quickest first, full architectural rethink last), and within each tier by **urgency / system impact** (highest-impact & most actionable at the top, purely cosmetic at the bottom).

---

## 1. Quick Wins (Low Reasoning, Small Changes)

- **[hardware] Official USB shuttle drive:** Get a USB drive that will serve as the official one.
- **[visual] Format playoff finals labels (`E14`–`E16` → `F1`–`F3`):** *(Implemented on `feat/2027-systemcore-ux-and-doglog-portal`)* Display 2023+ playoff finals `E14`, `E15`, `E16` as `F1`, `F2`, `F3` in Cart Hub, Pit Dashboard, Debrief Player, and `web-portal` UIs while keeping canonical `E14`/`E15`/`E16` folder names, filenames, and manifest IDs on disk.
- **[investigate] Trial DogLog Studio Desktop + MCP / `wpilog-parser` workflow:** Test DogLog Studio (`doglog.studio`) against local `C:\FRC_MatchData\` `.wpilog` archives (including Studio MCP + `npx skills add jonahsnider/wpilog-parser`) to evaluate whether Team 118 software wants to adopt it alongside/over AdvantageScope. Note: DogLog Studio removed `.hoot` playback (CTRE EULA) and does not open `.dslog`, so AdvantageScope remains needed for those formats.

---

## 2. Moderate Effort (Focused Debugging or Scoped Feature Work)

- **[features] 2027 SystemCore SFTP & log-discovery parity (`robot_worker.py`):** *(Implemented on `feat/2027-systemcore-ux-and-doglog-portal`)* Mirror `jonahsnider/doglog`'s MIT-licensed `studio/src-tauri/robot-sftp/src/lib.rs` conventions in `cart-hub/backend/cart_hub/workers/robot_worker.py`: fallback SSH login `("systemcore", "systemcore")` after `("lvuser", "")`, scan `/U/logs`, `/u/logs`, `/home/lvuser/logs`, `/home/systemcore/logs` with symlink canonicalization dedup, skip undated temp files (`FRC_TBD_*.wpilog`), and support `.wpilogxz` logs.
- **[features] 2027 WPILib `ControlWord` & SystemCore DS entries (`wpilog_inspector.py`):** *(Implemented on `feat/2027-systemcore-ux-and-doglog-portal`)* Mirror `jonahsnider/doglog`'s `studio/src/data/driver-station.ts` coverage in `shared/frc_match_core/wpilog_inspector.py` (`/AdvantageKit/DriverStation/*`, WPILib 2027 `ControlWord` struct/bitfields, and `/Systemcore/Netcomm/Control/ControlData`) so PR #18's streaming run inspection stays compatible with 2027 robot logs.
- **[features] Add optional "Open in DogLog Studio" launcher on Pit PC:** *(Implemented on `feat/2027-systemcore-ux-and-doglog-portal`)* Added DogLog Studio executable auto-detection/path setting and a 1-click launch action alongside Desktop AdvantageScope in `pit-agent/pit_agent/launcher.py`, `MatchesView.tsx`, and `PitSettingsModal.tsx`.

---

## 3. Heavy Lifting (Complex Debugging, Multi-System Integration, or Workflow Design)

- **[features] Remove AdvantageScope Lite from `web-portal/` and embed `@team581/doglog-studio-embed`:** *(Implemented on `feat/2027-systemcore-ux-and-doglog-portal`)* Removed the patched AdvantageScope Lite build pipeline (`web-portal/scripts/build-ascope-lite.mjs`, `patch-ascope-lite.mjs`, `test-patch.mjs`) and embedded DogLog Studio (`<StudioEmbedFrame>`) in `web-portal/src/App.tsx` with lockstep Field/Limelight `<video>` ↔ telemetry timeline sync (`setPlayback`, `cursorControl`), `.wpilogxz` support, and optional `VITE_DOGLOG_EMBED_URL` override for self-hosting.

---

## 4. Architectural Rethink (Full Feature / System Redesign)

*(All current architectural rethink items have been implemented in `feat/match-sorting-tba`; see Done / Fixed below.)*

---

## Merged to Main (Pending Field Verification)

- **[deployment] Log `rclone_path` + queued count at startup:** Log one line at startup with the resolved `rclone_path` + queued count so that `/api/status` after a reboot is self-evident. *(Merged to `main` — [PR #12](https://github.com/lukalyc/mars/pull/12), `fix/rclone-diagnostics-and-startup-logging`)*
- **[deployment] Add `-AtStartup` trigger to scheduled-task fallback:** Give the scheduled-task fallback an `-AtStartup` trigger so headless boxes work without a login. *(Merged to `main` — [PR #11](https://github.com/lukalyc/mars/pull/11), `deploy/installer-startup-rclone-pit-autolaunch-ascope`)*
- **[bugs] Fix Cart Hub idle text when no robot is connected:** In the cart hub dashboard, when no robot is connected, it shows `"limelight-front (10.1.18.11) Scanning recordings..."`. Since no robot is connected, the text should be `"Waiting for robot tether"` and the status should be `"idle"`. *(Merged to `main` — [PR #13](https://github.com/lukalyc/mars/pull/13), `fix/cart-idle-text-and-pit-pipeline-layout`)*
- **[deployment] Re-probe `rclone_available` & standardize rclone install path:** Make `rclone_available` re-probe on a timer (or expose `POST /api/diagnostics/recheck`) so that installing rclone doesn't require a service restart to clear the badge, and have the provisioner install rclone to `C:\ProgramData\Team118\rclone` + set `rclone_executable` to that absolute path instead of relying on a user-scope PATH entry. *(Merged to `main` — [PR #12](https://github.com/lukalyc/mars/pull/12), `fix/rclone-diagnostics-and-startup-logging` & [PR #11](https://github.com/lukalyc/mars/pull/11), `deploy/installer-startup-rclone-pit-autolaunch-ascope`)*
- **[deployment] Auto-launch or quick-access Pit dashboard:** Ensure the pit computer auto-launches the software, or provides a quick way to activate or navigate to the pit dashboard. *(Merged to `main` — [PR #11](https://github.com/lukalyc/mars/pull/11), `deploy/installer-startup-rclone-pit-autolaunch-ascope`)*
- **[features] Installer AdvantageScope check & custom path prompt:** Have installer check if AdvantageScope is installed and warn if not, and allow the user to enter the directory where AdvantageScope is installed if they choose to. *(Merged to `main` — [PR #11](https://github.com/lukalyc/mars/pull/11), `deploy/installer-startup-rclone-pit-autolaunch-ascope`)*
- **[visual] Fill empty space on Pit pipeline tab:** After the pit transcode card, icon, and overlay UI were removed from the PIT pipeline tab, there is now empty space in the area it once took up. The Software & Cart updates card should move and take up this new empty space. *(Merged to `main` — [PR #13](https://github.com/lukalyc/mars/pull/13), `fix/cart-idle-text-and-pit-pipeline-layout`)*

- **[bugs] Fix Cart computer pit-connection indicator + add manual recheck:** The cart computer, even when unplugged from the pit computer, never notices it is unplugged and reports the pit connection as online; it also has no button for manually rechecking the connection. Also seen cases where cart computer randomly shows it's not connected to the pit even when it is. Seems like the cart computer pit connection indicator is simply broken. *(Merged to `main` — [PR #9](https://github.com/lukalyc/mars/pull/9), `fix/cart-pit-connectivity-and-usb`)*
- **[bugs] Fix Pit computer >1 min delay detecting cart plug/unplug + "Sync Now" button:** It takes more than a minute for the pit computer to notice the cart is plugged in or unplugged. The Sync Now button on the pit computer seems to have no effect on how long it takes for the pit to see the cart computer. *(Merged to `main` — [PR #9](https://github.com/lukalyc/mars/pull/9), `fix/cart-pit-connectivity-and-usb`)*
- **[bugs] Wire up real Google Shared Drive sync status:** `FRC_MatchData` is empty, but clicking the Google Shared Drive sync icon in the top bar shows a dropdown with a frozen `"Uploading P15_field.mp4 to Shared Drive"` message at 72%. Even with files, the same `"Uploading P15_field.mp4 to Shared Drive"` message is shown. Probably not wired up correctly. *(Merged to `main` — [PR #10](https://github.com/lukalyc/mars/pull/10), `fix/drive-sync-status-and-restart-ui`)*
- **[deployment] Bundle `ffmpeg` + `adb` via `-BinDir` to replace winget installs:** *(Merged to `main` — [PR #7](https://github.com/lukalyc/mars/pull/7), `deploy/bundle-tools-and-optional-kiosk`)*
  - `ffmpeg` and `adb` are not found on PATH even after the install script downloaded them with winget.
  - After installation, the winget items gave a warning that they were only installed at local user scope (may be misremembering, but a warning was shown after the winget installs).
  - Bundle `ffmpeg` + `adb` into the release zip via `-BinDir` to avoid winget installs.
- **[deployment] Audit installer networking configuration for stability:** The networking configuration in the installer is suspicious, even though it works. Needs a review on the implementation to verify stability. *(Merged to `main` — [PR #8](https://github.com/lukalyc/mars/pull/8), `fix/installer-networking-stability`)*
- **[bugs] Fix USB icon flashing during simulation:** The USB icon behaves oddly during simulated testing. During simulation, USB icon and associated `"Safe to remove shuttle"` UI in the pit pipeline tab states `"USB ready to remove"`, but at about 10 second intervals, flashes the `"syncing with USB shuttle"` icon for about 0.5 seconds. *(Merged to `main` — [PR #9](https://github.com/lukalyc/mars/pull/9), `fix/cart-pit-connectivity-and-usb`)*
- **[features] Restart Pit Agent / Cart Hub from UI:** Add a way to restart the pit agent / cart hub from the UI. *(Merged to `main` — [PR #10](https://github.com/lukalyc/mars/pull/10), `fix/drive-sync-status-and-restart-ui`)*
- **[deployment] Optional kiosk setup in Cart install script:** Make the cart install script also install the kiosk and all of that (keep the kiosk install and setup optional). *(Merged to `main` — [PR #7](https://github.com/lukalyc/mars/pull/7), `deploy/bundle-tools-and-optional-kiosk`)*

---

## Done / Fixed (Reference)

- **[visual] Clean up event picker copy:** Changed `"Practice / Shop"` to `"Practice"` and `"Off-event robot testing & shop runs"` to `"Off-event robot testing"`, with no `"no keyboard"` copy.
- **[bugs] Fix v1.2.0 AdvantageScope launch failure + installer auto-detect on update:** Added Windows Session 0 interactive desktop launch (`WTSGetActiveConsoleSessionId` + `WTSQueryUserToken` + `CreateProcessAsUserW`), all-user-profile discovery, largest `.wpilog`/`.hoot` selection + per-file launch, and `install.ps1` / `provision-pit-win11.ps1` update-only auto-detection.
- **[bugs] Cart Hub always inherits Active Event from Pit PC:** `apply_pit_active_event()` unconditionally inherits Pit's Active Event whenever connected.
- **[visual] Pit Matches tab (and Cart Archive) viewport-locked split-pane scrolling:** Removed outer page scroll on Matches/Archive; left list scrolls independently with rubber-banding on overflow; right inspector only scrolls when overflowing.
- **[features] Add Settings menu to Pit Agent UI:** Added `PitSettingsModal` (parallax toggle, sky events toggle in synced `sky.ts`, AdvantageScope path + auto-detect, Cart URL + rclone config, Unsorted Vault & Restart shortcuts) and decluttered `PipelineView`.
- **[bugs] Fix Pit & Cart software update hang + live progress/log console + reuse `install.ps1` + Pit-prepped Cart config handoff:** Escaped WinSW Job Object via WMI `Win32_Process.Create` / Scheduled Task fallback, reused `install.ps1 -UpdateOnly -NonInteractive` with `-ProgressFile` & `-ConfigOverridesJson`, added live 0–100% progress bar + installer log console, and added Pit-prepped Cart config handoff (`deploy/cart-config-migrations.json`).

- **[visual]** Add descriptions shown when hovering over icons on the web page.
  - Fixed: every icon-only status control (both top bars, the log/media/keypad dialogs and the bundle detail sheet) now shows a short state-specific hover/focus description via new shared `.hig-tip` classes ("Cart disconnected.", "USB shuttle safe to unplug.", ...), with `aria-label`s unchanged.
- **[visual]** Some weird text appears in the pipeline pit agent. AI looking text stating something like
  - Fixed (interpreted, since this note is truncated): removed the fabricated progress values (hardcoded 64% / 72 / "~12s left", default "P15_field.mp4") and the prose-y copy ("Limelight rewind clips are transcoded to .mp4 on the Cart PC...", "Pit checks GitHub Releases over internet and pushes..."), so the pipeline now only renders real status fields - tell me the exact string if a different one was meant.
- **[visual]** In the Browse roboRIO logs dialog, when the roboRIO is not present, it shows the error `{"detail":"roboRIO unavailable: "}` instead of clean error text ("No RIO found/connected").
  - Fixed: `GET /api/robot/logs` now logs the exception and returns a clean 503 ("No roboRIO found. Connect the robot over Ethernet and retry."), and the dialog parses `detail` into an error tile with a hint line and a Retry button instead of printing raw JSON.
- **[visual]** In the Browse roboRIO logs dialog, clicking the refresh button in the top right corner makes the button start shaking, spasming, and growing. Clicking the hide/show boot stubs button shows the same spasming and shaking behavior. The copy selected button does not do this.
  - Fixed: was already resolved by `b966a33` (the press spring integrates in <=4 ms sub-steps instead of one 32 ms Euler step); verified stable at 16/32/120/250 ms frames, under touch input and 6-20x CPU throttle, and locked in with `tests/test_spring_stability.py`.
- **[visual]** When installing pit/cart updates, add status lines showing progress.
  - Fixed: both surfaces now show step lines - pit "Download package -> Verify signature -> Push to Cart -> Install / Cart install & restart" (derived from `state` + `cart_update_state`) and cart "Requested from Pit PC -> Receiving package -> Install & restart" - with a single error line (no spinner, no invented step) on failure.
- **[visual]** When manually selecting roboRIO logs and clicking copy, the popup for selecting logs should hide so the user can see the download status; currently the popup stays open while the files are downloaded.
  - Fixed: the log browser now closes before the copy request is sent so the live robot card shows progress, and a failed copy raises a dismissible error banner with "Browse logs" as the recovery path.
- **[visual]** When uploading a WPIlog with no match, it uploads with the name "TEST_1909" and the text expands past the pill UI. The text should be formatted more cleanly, and there should be an option to categorize an unmatched file or to override a given item's associated match number.
  - Fixed: unmatched logs are now named `MM-DD HH:MM` (e.g. "03-20 14:02", filename-sanitised), the pill grows to 140 px and truncates instead of spilling, unmatched rows read "No FMS", and the bundle detail view explains the state and offers "Assign to match" (or "Change match label" for matched bundles).
- **[visual]** Limelight to MP4 transcode still is in pit UI, even though it happens exclusively on Cart. UI for this should be removed, and moved to a dedicated "Convert .avi to .mp4" if .avi somehow makes it past the cart without being converted.
  - Fixed: the pit transcode card, icon, overlay, types and demo data are gone, and a "Convert .avi to .mp4" action in the cart's bundle file list (backed by new `POST /api/bundles/{id}/transcode`, policy kept in `CartTranscodeWorker`) handles clips that reach the archive unconverted, signposted from the archive panel.
- **[design] Rethink automatic match & data-source sorting + Drive confirmation:**
  - Fixed: replaced arrival-time routing with timeline-based matching anchored by FMS `.wpilog` windows + capture timestamps (`extract_capture_timestamp`, `decide_file_bundle`), added `verified` / `auto` / `needs_review` confidence levels, a Live "Just Arrived" confirmation/one-tap `Move` banner on Cart, per-file `Move` + bidirectional Cart↔Pit `edit_log` convergence (including Drive cleanup and Shuttle non-resurrection), and Option A Google Drive gating (high-confidence FMS matches auto-upload while `needs_review` and `local_only` wait for approval).
- **[features] Sync and categorize non-FMS logs:**
  - Fixed: non-FMS `.wpilog`, `.hoot`, Limelight, and DS files from the same test window group into `test` bundles (`local_only`), sync to Pit for AdvantageScope immediately, and stay off Google Drive unless assigned to a match or explicitly approved.
- **[features] Auto-detect active match & event on Cart from FMS logs + TBA schedule:**
  - Fixed: Pit Agent polls The Blue Alliance v3 (`TbaScheduleWorker`) to auto-select the active event by date and syncs Team 118's match schedule down to Cart (over Ethernet and `.frc-schedule.json` on Shuttle SSD), while FMS `.wpilog` logs also auto-update Cart's active event and match windows.
- **[features] Switch active event without a keyboard:**
  - Fixed: tapping the event pill in the Cart top bar (or System view) opens a touch-friendly `EventPickerModal` listing TBA season events and `Practice / Shop (TEST)` with zero keyboard required.
- **[bugs] Fix ghost `2026_TXHOU Q25` directory/manifest on Pit during hardware sync:**
  - Fixed: `set_manual_match` no longer writes empty 0-file folders on disk, `prune_empty_bundles()` cleans up legacy empty folders at startup, and Cart/Pit/Shuttle sync skip 0-file bundles.
- **[investigate] Set up mock testing with Cart software & production Pit software:**
  - Fixed: built `tools/competition_sim.py` (Fake TBA v3 + Mock roboRIO SFTP serving re-stamped real `.wpilog`s + 2× Mock Limelight + FFmpeg/synthetic field video + Director Web Console with 8 scripted drills + live verification), `local:` mock Drive support (`FRC_MatchData_TEST`) in `CloudUploadWorker`, turnkey PowerShell 5.1 drill scripts (`mock-test/start-{competition-sim,cart-drill,pit-drill}.ps1`), and `mock-test/FLIGHT-CREW-DRILL-RUNBOOK.md`.
