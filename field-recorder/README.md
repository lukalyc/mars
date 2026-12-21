# Robonauts field recorder

Standalone Windows app for recording the field-side GoPro feed. It does not use the internet, MARS Cart Hub, SMB, or the debrief player while recording or exporting. This is the capture side only, not a transfer or playback service.

## Run on Windows

1. Install Node.js 22 or newer and an FFmpeg build with `libx264` and FFprobe before taking the rig offline. Put all three tools on PATH, or set `RECORDER_FFMPEG` and `RECORDER_FFPROBE` to your local executables.
2. Run the camera's clean HDMI feed into a USB capture card, then connect the card to the ThinkPad. For the MISSION 1 Series Media Mod, use its micro-HDMI output and a suitable HDMI cable. If using Volta for power, follow the GoPro instructions for the specific camera/Media Mod/Volta combination and check that the feed stays up while the camera is powered.
3. Double-click `Start-Recorder.cmd`, leave its window open, and use Edge or Chrome at `http://127.0.0.1:1185/`. Enable the camera, allow access, select the HDMI capture card, choose an audio input, and apply the selections. Verify the preview, actual resolution and frame rate, and captured audio. The recorder requests up to 4K60, but the camera, card, and USB link determine what it gets.
4. Start and stop recording, enter the event, season year, match label, and view, and save with or without the one-second title card. Wake Lock is best effort. Optional Insta360 X3 Bluetooth controls are under Settings; they require supported Web Bluetooth and a compatible camera/firmware. X3 pairing is not needed for HDMI capture.

To make a portable **source-only** ZIP, run `powershell -NoProfile -File packaging/Build.ps1`. Extract the whole ZIP first. The same prerequisites must be installed on each target; no executables are bundled.

## Local files and future MARS integration

The launcher stores clips under `%LOCALAPPDATA%\RobonautsFieldRecorder\Footage`; override with `RECORDER_DATA` if needed. Launching `node recorder.mjs` directly defaults to `data/recorder`. The app binds only to loopback. Pending WebM chunks stay under `Pending/` if interrupted or if encoding fails; the same browser profile can reopen a pending recording. Preserve the Pending folder if recovering footage manually.

FFmpeg finalizes to a temporary file under Pending and then atomically renames it to its final MP4 on the same volume. Output is H.264 (`libx264`, `yuv420p`, `+faststart`) with AAC when audio is present. Titled clips with at least 90 seconds of captured video go to `Match Footage/<year - event>/`; other clips go to `Deprioritized Footage/<year - event>/`. Copy only finished MP4 files, not Pending data.

Per clip, the app captures event display name, season year, free-form match label, view, UTC capture-start time, source-video duration, and whether a title card was used. Date/time, match label and view are in the filename, and event/year are in the directory. The save response reports the measured duration and title-card flag. This PR does not add sidecars or automatic Cart Hub integration. A future `<clip>.match.json` should use an explicit MARS event code and match identifier, not infer a code from the display name. For AdvantageScope, the first live frame is at **00:01** for titled clips and **00:00** for untitled clips.

Bench-test the actual camera/card combination, audio, wake behavior, export time, and cable recovery before using it at an event.

Run the synthetic Windows smoke test with `node tests/smoke.mjs` (FFmpeg and FFprobe required). It restarts the loopback server to verify Pending recovery and checks both titled and untitled exports. It does not exercise physical capture hardware.
