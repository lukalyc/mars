# Agent Guidelines — Team 118 MARS (Match Archive & Robot Sync)

## Git & Commit Discipline
- **Commit work frequently in clean, organized commits.** Group related changes into logical, atomic commits (e.g., separate a performance fix, a feature change, and documentation/agent-config updates) rather than lumping unrelated work into one giant commit.
- Never commit temporary scratch files, build artifacts, secrets, or tokens.
- Verify relevant checks pass before committing:
  - Python lint & tests: `ruff check shared cart-hub pit-agent tools tests` and `pytest -q`
  - Frontend builds (when UI files change): `npm run build` in `cart-hub/frontend` and `pit-agent/dashboard`
  - PowerShell 5.1 syntax (when `.ps1` scripts change): parse with `[System.Management.Automation.Language.Parser]::ParseFile(...)`

## Repo Conventions
- **Windows PowerShell 5.1 compatibility:** All `.ps1` scripts must stay compatible with Windows PowerShell 5.1 and write config/JSON/TOML/YAML files as UTF-8 **without** BOM.
- **Shared Robonauts 118 UI theme:** Keep `pit-agent/dashboard/src/{index.css,sky.ts}`, `cart-hub/frontend/src/{index.css,sky.ts}`, and `.agents/skills/robonauts-118-design/` in sync. Never reintroduce animated SVG CSS backgrounds or `<feGaussianBlur>` filters inside `stars-*.svg` (causes multi-core CPU burn in Firefox).
- **Video pipeline:** Limelight `.avi` → H.264 (`yuv420p`) `.mp4` transcoding runs on **Cart Hub** so driver debrief tablets receive playable `.mp4` clips over Gigabit Ethernet. Keep Pit Agent FFmpeg disabled by default (`ffmpeg_enabled: false`) as an opt-in fallback only.
