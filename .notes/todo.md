# Todo

Aligned staged multi-PR roadmap (backend hardening first, modularization before UI features, approved UX work, cross-app polish, and `v1.5.0` release).

---

## 1. Open Hardware & Investigation Items

- **[hardware] Official USB shuttle drive:** Get a USB drive that will serve as the official one.
- **[investigate] Trial DogLog Studio Desktop + MCP / `wpilog-parser` workflow:** Test DogLog Studio (`doglog.studio`) against local `C:\FRC_MatchData\` `.wpilog` archives (including Studio MCP + `npx skills add jonahsnider/wpilog-parser`) to evaluate whether Team 118 software wants to adopt it alongside/over AdvantageScope. Note: DogLog Studio removed `.hoot` playback (CTRE EULA) and does not open `.dslog`, so AdvantageScope remains needed for those formats.

---

## 2. Staged Multi-PR Roadmap (PRs 1–9)

### PR 1 — `[video][backend]` Video Pipeline Reliability, HW Encoding & Staging Race Fix
- Fix P0 mid-batch `_STAGING_INBOX` false-staging race (`has_unresolved_staged_files()`) + roboRIO error backoff + `BaseException` `.part` cleanup.
- Extend `CartTranscodeWorker` & `MediaIngestWorker` to probe `field_video` clips (keeping Limelight `.avi` additive): skip already-compliant SDR H.264 `.mp4`, transcode HDR/HEVC/non-MP4 clips to canonical BT.709 SDR `.mp4` and replace raw file in-place (`delete_file` edit op only when extension changes, atomic same-path replace otherwise). Gate pending raw files across Debrief, Shuttle, and Pit; preserve `TransferLedger` dedup keys and Field Recorder duplicate-ACK SHA-256; invalidate Web Portal `pathItemCache` on HTTP `416`.
- Add `video_encoder` (`auto | software | qsv | mf`) with self-test encode + `ffprobe` validation and transparent `libx264` fallback in `shared/frc_match_core/video_transcode.py` and `field-recorder/recorder.mjs`.
- Normalize Finals `F1`–`F3` ↔ `E14`–`E16` in `shared/frc_match_core/parser.py` and `field-recorder/recorder.mjs`.
- Fix `load_yaml_dict` UTF-8 BOM handling (`utf-8-sig`) and Pit `manifest.json` Drive-upload completion check.

### PR 2 — `[backend][reliability]` Disk & Runtime Hardening (`ENOSPC` Guards)
- Tiered free-space telemetry and safety-floor write guards (logs/manifests floor separate from video/transcode floor) across Cart Hub, Pit Agent, Shuttle SSD, and Field Recorder (`fs.statfs`), returning HTTP `507` with plain-English messages and preserving partial recordings on mid-match failure.

### PR 3 — `[security][backend]` Security & Pairing Parity (`pairing_token`)
- Streaming-safe HMAC challenge-response verification (O(1) RAM, fixing the `await request.body()` buffering trap on `/api/media/push` and `/api/update/apply`) across Debrief sync, Field Recorder, `tools/ds_log_pusher.py`, and `/ds` browser uploads (pure-JS HMAC-SHA256 + manual multipart body hashing).
- Provision optional shared `pairing_token` across all 4 roles in `install.ps1` and fix PowerShell YAML escaping, missing `ctre-logs` path, and ANSI `Get-Content -Raw` reads.

### PR 4 — `[ci][docs]` CI Coverage, Release Smoke Parity & Docs Housekeeping
- Install `ffmpeg` in Ubuntu CI and run `field-recorder` `npm run test:smoke`.
- Add Playwright E2E specs for `web-portal` and `field-recorder` under `e2e/tests/`.
- Add `FieldRecorder` smoke check to `.github/workflows/release.yml`, add `field-recorder` checks to `tools/cut-release.ps1`, add `web-portal/package.json` to `test_item20_cleanup.py`, and update stale `v1.2+` doc references.

### PR 5 — `[refactor]` Codebase Modularization & Shared UI Dedupe
- Split `cart_hub/app.py`, `cart_hub/state.py`, and `pit_agent/app.py` into focused router/service modules while preserving entrypoints and test monkeypatch contracts.
- Split `web-portal/src/App.tsx` into focused components (keeping `<StudioEmbedFrame>` stable).
- Extract shared Robonauts 118 theme/helpers into local `shared-ui/` with standalone `npm ci && npm run build` compatibility, delete orphaned `stars-*.svg`, and wrap `.hig-tip:hover::after` in `@media (hover: hover) and (pointer: fine)`.

### PR 6 — `[field-recorder][ux]` Field Recorder UX
- Fix P0 title-card crash (`byId('eventCode')` null) when Cart Fill is used.
- Audio on by default & auto-detected (capture card `groupId`/label match, never laptop built-in mic), never gating Start Recording, graceful video-only fallback, no VU meter, no abort on audio drop.
- Safe Cart Hub auto-fill (frozen during recording/draft/focus, manual Fill unconditionally refreshes, `F1`–`F3` display) + offline `+1` match quick-advance button + CSS/UX fixes.

### PR 7 — `[web-portal][ux]` Web Portal UX
- Fix Split View vs tab lock-out & mobile trap; filter `currentFieldVideos` by playability.
- Keep all playable videos visible in Split View with selectable sync camera and per-camera offsets.
- Shareable URL deep linking (`?event=&match=&tab=&split=&cam=&t=&offset=`) preserved across auth + 1-click Copy link at current time, `<video onError>` fallback, and login/search polish.

### PR 8 — `[ux][workflow]` Cross-App Competition Workflow & UX Polish
- Cart: `+1` Next Match & `F1`–`F3` keypad, Debrief video-readiness summary, `MassStorageAdapter` recency warning & recursive scan, `mediaError` Fault badge, `StagedTriageModal` `F1`–`F3` labels, `1024×600` layout fixes, USB overlay dismiss.
- Pit: auto-save `rclone_enabled` toggle, Delete Cancel button, larger file checkboxes, responsive left pane, `Enter` in Cart URL override, clamped Drive fault copy.
- Debrief Player: responsive transport/phase bars, `z-30` error overlay, drag-release double-seek fix, clearer muted toggle, dismissible sync error banner.

### PR 9 — `[release]` Release `v1.5.0`
- Prune completed roadmap items from `.notes/todo.md`, bump all 13 manifests to `1.5.0`, merge release PR, tag `v1.5.0`, watch `.github/workflows/release.yml`, and verify all 4 signed release assets.

---

## 3. Explicit Decisions & Deferred Scope

- **Dormant TBA modules:** Keep `shared/frc_match_core/tba.py`, `pit-agent/pit_agent/tba_client.py`, and `/api/schedule` intact through a full competition season before deciding on removal.
- **Deferred / out of scope for now:** Debrief workflow additions (season phase schedule population/overrides, cross-laptop camera start-marks, dual-angle playback, stylus telestrator/bookmarks), telemetry/hardware UI alerts (`.wpilog` match-health badges, Limelight clip count/auto-prune, UI disk banners/prune), and LAN-served offline fleet OTA.
