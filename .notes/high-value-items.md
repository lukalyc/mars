# High-Value Overnight & Backlog Items — Team 118 MARS

Documented from the overnight planning session. Items **#2**, **#3**, and **#7** are the active `/goal` targets on branch `feat/overnight-e2e-chaos-docs`.

---

## Active (`/goal` Targets)

### 2. Automated Browser UI Test Suite (Playwright)
- **Status:** `Done` (`e2e/` Playwright + Chromium suite passing 2/2)
- **Why it matters:** All 171+ existing Python tests exercise backends/APIs only; none render or interact with the real Cart Kiosk (`1280×800`) and Pit Dashboard (`1920×1080` / `1280×760`) React apps in a browser.
- **Scope:**
  - Dedicated `e2e/` Playwright + TypeScript suite driving real `CartHubController` & `PitAgentController` instances serving built `dist/` frontends.
  - Pit Dashboard specs: viewport-locked split-pane scrolling with 135+ matches (zero outer `<main>` scroll, right inspector `hig-scroll-locked` vs `hig-scroll-clean` on 18-file overflow), greyed-out vs live-enabled AdvantageScope button via Pit Settings, persisted parallax/sky-events toggles, Pipeline declutter, Event Picker copy, and Unsorted Vault modal.
  - Cart Kiosk specs: cold-start `UNSET` state, Event Picker copy (`Practice (TEST)` / `Off-event robot testing`), `StagedTriageModal` Run Card assignment + park-to-unsorted, Archive split-pane scrolling with 110+ matches, and System Unsorted Vault.

### 3. Chaos, Fault-Injection & 200-Bundle Performance Stress Suite
- **Status:** `Done` (`tests/test_chaos_stress.py` passing 6/6)
- **Why it matters:** Competition environments produce truncated logs, mid-transfer cable yanks, offline Pit/Cart edits, and large event archives.
- **Scope:**
  - Corrupt/truncated `.wpilog` and `.hoot` resilience in `inspect_wpilog()`, `robot_worker.sync_once()`, and `group_staged_runs()`.
  - Concurrent multi-source disconnect & recovery chaos (roboRIO SFTP reset + Limelight HTTP 500 + Shuttle SSD write error + Pit HTTP reset) with zero `.part` leaks and SHA-256 parity.
  - Offline bidirectional Cart↔Pit `edit_log` convergence (moving `_UNSORTED` files on Pit while Cart is away, ensuring Shuttle re-scan never resurrects them).
  - Debrief sync client (`tools/debrief_sync_client.py`) chaos recovery, `_STAGING`/`_UNSORTED` exclusion, and stale file/bundle pruning.
  - 200-bundle (800-file) scale & latency benchmarks on `BundleStore`, Cart `/api/bundles` + `build_live_status()` + `list_staged_runs()`, Pit `/api/matches` + `/api/status`, and persistent `TransferLedger` connection reuse.

### 7. Docs, Operator Quick-Reference & `web-portal` Parity
- **Status:** `Done` (`docs/01`–`08`, `README.md`, `web-portal` parity + CI build verified)
- **Why it matters:** Keep operator/developer documentation and the Cloudflare Pages `web-portal` aligned with PR #18 & PR #19 (`2026_<Event>`, `_UNSORTED`, `_STAGING`, `.hoot` logs, Pit Settings, OTA `install.ps1` reuse).
- **Scope:**
  - Fix `web-portal/functions/api/_lib/gdrive.ts` (`_`-prefixed internal folder filtering, `.hoot`/`.dslog` classification, `staged`/`unsorted` manifest filtering, `MATCH_ORDER` Elims > Quals > Practice > Test, `.wpilog`-only `listAllWpilogPaths`) and `web-portal/src/App.tsx` (`.wpilog`-only AdvantageScope Lite selection + readable `2026_<Event>` formatting).
  - Add `web-portal` build + `test:patch` to `.github/workflows/ci.yml`.
  - Update `README.md` and `docs/01`–`07` for v1.2+ operator-driven routing, Pit Settings, AdvantageScope Session 0 launch, and OTA updates.
  - Create printable 1-page `docs/08-operator-quick-reference.md`.

---

## Backlog (Future Sessions)

### 1. Competition-in-a-Box Simulator & Drill Upgrade
- **Status:** `Backlog`
- **Scope:** Update `tools/competition_sim.py` and `mock-test/FLIGHT-CREW-DRILL-RUNBOOK.md` to exercise the PR #18–19 operator-driven workflow (Pit Active Event, Cart `UNSET` cold start, disabled-only `_UNSORTED` parking, non-FMS Test Runs, `StagedTriageModal` skipped-match catch-up & 5-min mismatch rescue, and Debrief pruning).

### 4. Local Non-Destructive Installer & OTA Smoke Test Harness
- **Status:** `Backlog`
- **Scope:** Package a test release zip (`deploy/build-release.ps1`) and run `install.ps1 -UpdateOnly -NonInteractive -ProgressFile ... -ConfigOverridesJson ...` against an isolated temp `InstallRoot`/`DataRoot` to verify config override merging, AdvantageScope auto-detection, UTF-8 no-BOM YAML output, and `ota-progress-*.json` milestones end-to-end.

### 5. Pit UX Quality-of-Life Features
- **Status:** `Backlog`
- **Scope:** Search/filter input + keyboard navigation (`↑`/`↓`, `Enter` for AdvantageScope, `F` for Folder) in Pit `MatchesView`, plus 1-click `/api/diagnostics/bundle` JSON export in `PitSettingsModal`.

### 6. Security Audit of New Endpoints + Evaluate Open PR #5
- **Status:** `Backlog`
- **Scope:** Audit all PR #18–19 endpoints (`/api/event`, `/api/staging/*`, `/api/unsorted`, `/api/updates/cart-config-overrides`, `PUT /api/config`, `/api/matches/*/open-advantagescope`), expand `tests/test_security_access.py` & `tests/test_security_paths.py`, and evaluate rebasing open PR #5 (`security/pairing-challenge`).
