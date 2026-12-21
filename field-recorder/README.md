# Robonauts field recorder

Standalone Windows app for recording the field-side GoPro feed. Recording and exporting remain 100% offline-safe and do not depend on the internet, MARS Cart Hub, SMB, or the debrief player. When Cart Hub is reachable over the wired Team 118 LAN (`10.1.18.250:8080`), finished clips automatically push to `POST /api/media/push` with SHA-256 ACK verification.

## Run on Windows

### Recommended: Centralized MARS Installer (`install.ps1`)
Run `install.ps1 -Role FieldRecorder` on the capture ThinkPad. The official release zip bundles `node.exe`, `ffmpeg.exe`, `ffprobe.exe`, and `WinSW` — zero prerequisites required:
```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Role FieldRecorder
```
This provisions `C:\FRC_FieldFootage`, writes `C:\ProgramData\Team118\field-recorder-config.json` (UTF-8 without BOM), applies recording-safe ThinkPad power policy (AC/DC never sleep/hibernate, DC 15-min display timeout, lid Do Nothing, USB selective suspend disabled), registers the `Team118-FieldRecorder` service on `http://127.0.0.1:1185/`, and creates Desktop & Start Menu shortcuts (**Team 118 Field Recorder**, **Team 118 Field Footage**, Update, Reconfigure, Health Check, Uninstall). Optional static IP `10.1.18.248/24` is available during setup while Wi-Fi remains toggleable for updates.

### Standalone / Dev Fallback (`Start-Recorder.cmd`)
1. Install Node.js 22 or newer and an FFmpeg build with `libx264` and FFprobe before taking the rig offline. Put all three tools on `PATH`, place them in `..\bin` / `C:\Team118\current\bin` / `C:\Team118\bin`, or set `RECORDER_FFMPEG` and `RECORDER_FFPROBE` to your local executables.
2. Run the camera's clean HDMI feed into a USB capture card, then connect the card to the ThinkPad. For the MISSION 1 Series Media Mod, use its micro-HDMI output and a suitable HDMI cable. If using Volta for power, follow the GoPro instructions for the specific camera/Media Mod/Volta combination and check that the feed stays up while the camera is powered.
3. Optional Cart Hub sync configuration: copy `config.example.json` to `recorder.config.json` (or override with `RECORDER_CONFIG`, `RECORDER_CART_URL`, and `RECORDER_DEVICE_ID`; `dataDir` and `port` are also supported in the config file when env overrides are absent). If wiring the recorder laptop directly to the Cart Hub switch, assign optional static IP `10.1.18.248/24` (no gateway) so it stays clear of the robot stack and debrief laptops (`.245`–`.247`). Set `cartUrl` to `""` to run strictly disconnected.
4. Double-click `Start-Recorder.cmd`, leave its window open, and use Edge or Chrome at `http://127.0.0.1:1185/`. Enable the camera, allow access, select the HDMI capture card, choose an audio input, and apply the selections. Verify the preview, actual resolution and frame rate, and captured audio. The recorder requests up to 4K60, but the camera, card, and USB link determine what it gets.
5. Start and stop recording, enter the event, season year, match label, and view (or tap **Fill from Cart** when the Cart Hub status bar shows an active event/match), and save with or without the one-second title card. Wake Lock is best effort. Optional Insta360 X3 Bluetooth controls are under Settings; they require supported Web Bluetooth and a compatible camera/firmware. X3 pairing is not needed for HDMI capture.

To make a portable **source-only** ZIP, run `powershell -NoProfile -File packaging/Build.ps1`. Extract the whole ZIP first. The same prerequisites must be installed on each target; no executables are bundled.

## Local files, canonical exports, and MARS integration

The launcher stores clips under `%LOCALAPPDATA%\RobonautsFieldRecorder\Footage`; override with `RECORDER_DATA` if needed. Launching `node recorder.mjs` directly defaults to `data/recorder`. The recorder web server binds only to loopback (`127.0.0.1:1185`). Pending WebM chunks stay under `Pending/` if interrupted or if encoding fails; the same browser profile can reopen a pending recording. Preserve the Pending folder if recovering footage manually.

FFmpeg finalizes to a temporary file under `Pending/` and atomically commits to canonical H.264 (`libx264`, `yuv420p`, `+faststart`) MP4 with AAC when audio is present. Titled clips with at least 90 seconds of captured video go to `Match Footage/<YYYY>_<EventCode>/`; other clips go to `Deprioritized Footage/<YYYY>_<EventCode>/`. Filenames follow:

```text
<YYYYMMDD>_<HHMMSS>_<EventCode>_<MatchLabel>_<view-slug>_<id8>.mp4
<YYYYMMDD>_<HHMMSS>_<EventCode>_<MatchLabel>_<view-slug>_<id8>.match.json
```

The `.match.json` sidecar is written atomically before the MP4 rename so Cart Hub USB/SD ingest (`MassStorageAdapter`) and LAN push never observe a clip without metadata. Sidecar fields (`schema_version: 1`) include `event_code` (populated when configured via `config.eventCode` or **Fill from Cart**, and `null` otherwise so Cart Hub routes into its authoritative Active Event instead of inferring a code from the display name), `event_display_name`, `season_year`, `match_label`, `match_type`, `match_number`, `camera_view`, `view_slug`, `recorded_at_utc`, `duration_seconds`, `title_card_seconds`, `has_audio`, `sha256`, `size_bytes`, `source_app` (`mars-field-recorder`), `source_version`, and `location`. For AdvantageScope, the first live frame is at **00:01** for titled clips (`title_card_seconds: 1.0`) and **00:00** for untitled clips (`0.0`).

When `cartUrl` is configured, `recorder.mjs` polls `GET /api/health` every 3 seconds to show Cart Hub status and active event/match hints. On publish (or when clicking **Sync to Cart**), it streams unsynced MP4 clips as `multipart/form-data` (`device_id`, `expected_sha256`, `metadata`, `file`) to `POST /api/media/push`. A clip is recorded in `.cart-sync-state.json` only after Cart Hub responds `200` with a matching `sha256` ACK; unreachable carts, disconnects, or hash mismatches leave the clip pending locally for retry.

## Testing

Bench-test the actual camera/card combination, audio, wake behavior, export time, and cable recovery before using it at an event.

- Syntax and Cart sync tests (no FFmpeg required): `npm run check && npm test` (runs `tests/cart-sync.test.mjs`)
- Synthetic FFmpeg end-to-end smoke test (FFmpeg and FFprobe required): `npm run test:smoke` (runs `tests/smoke.mjs`). It restarts the loopback server to verify Pending recovery, canonical filenames, `.match.json` sidecars, and titled/untitled H.264/AAC fast-start MP4 exports. It does not exercise physical capture hardware.
