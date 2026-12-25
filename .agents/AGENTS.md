# Agent Guidelines — Team 118 MARS (Match Archive & Robot Sync)

## Git & Commit Discipline
- **Commit work frequently in clean, organized commits.** Group related changes into logical, atomic commits (e.g., separate a performance fix, a feature change, and documentation/agent-config updates) rather than lumping unrelated work into one giant commit.
- Never commit temporary scratch files, build artifacts, secrets, tokens, or `.agents/teamwork/`.
- **Stacked PRs & protected `main`:** When merging stacked PRs, **retarget dependent PRs to `main` (or omit `--delete-branch`) before deleting the base branch**—deleting a PR's base branch causes GitHub to auto-close it and refuse base retargeting. `main` requires PR branches to be up to date (`gh pr update-branch`) with passing CI before merging.
- Verify relevant checks pass before committing:
  - Python lint & tests: `ruff check shared cart-hub/backend pit-agent debrief-agent tools tests e2e` and `pytest shared/tests cart-hub/backend/tests pit-agent/tests debrief-agent/tests tests -q`
  - Frontend & JS checks (when UI/JS files change):
    - `npm run build` in `cart-hub/frontend`, `pit-agent/dashboard`, and `debrief-agent/player`
    - `npm run test:api && npm run build` in `web-portal`
    - `npm run check && npm test` in `field-recorder`
  - Playwright E2E (when UI flows change): `npm --prefix e2e test`
  - PowerShell 5.1 (when `.ps1` scripts change): parse with `[System.Management.Automation.Language.Parser]::ParseFile(...)`, keep pure ASCII + UTF-8 no-BOM, and run `tools/test-lan-policy.ps1` and `tools/test-installer-ota-smoke.ps1`

## Repo Conventions
- **Windows PowerShell 5.1 compatibility:** All `.ps1` scripts must stay compatible with Windows PowerShell 5.1, stay pure ASCII, avoid `Get-Content -Encoding UTF8` (checked by `tests/test_item13_rclone_and_bom.py`), and write config/JSON/TOML/YAML files as UTF-8 **without** BOM.
- **Shared Robonauts 118 UI theme:** Keep `pit-agent/dashboard/src/{index.css,sky.ts}` and `cart-hub/frontend/src/{index.css,sky.ts}` byte-identical (verified with `cmp -s` in CI). Never reintroduce animated SVG CSS backgrounds or `<feGaussianBlur>` filters inside `stars-*.svg` (causes multi-core CPU burn in Firefox).
- **Web Portal (`web-portal/`):** Uses `@team581/doglog-studio-embed` (`<StudioEmbedFrame>`) with same-origin `ArrayBuffer` fetches and optional `VITE_DOGLOG_EMBED_URL`. Do not reintroduce the retired AdvantageScope Lite build/patch scripts (`build-ascope-lite.mjs`, `patch-ascope-lite.mjs`, `test-patch.mjs`) or `/ascope/*` `'wasm-unsafe-eval'` CSP headers.
- **Node roles & installer:** All four roles—`Pit`, `Cart`, `Debrief` (ThinkPad X12 Gen 1, match-only sync), and `FieldRecorder` (`127.0.0.1:1185`)—are provisioned via the centralized `install.ps1`.
- **Video pipeline:** Limelight `.avi` → H.264 (`yuv420p`) `.mp4` transcoding runs on **Cart Hub** so driver debrief tablets receive playable `.mp4` clips over Gigabit Ethernet. Keep Pit Agent FFmpeg disabled by default (`ffmpeg_enabled: false`) as an opt-in fallback only.
- **Docs & repo invariants:** Preserve assertions in `tests/test_item20_cleanup.py` (e.g., `Cloudflare Pages + Functions`, `cart_state.db`/`pit_state.db`, `64-byte`/`.sha256`, no `--no-deps`, and the `BSD 3-Clause` `LICENSE` + README badge/link).
