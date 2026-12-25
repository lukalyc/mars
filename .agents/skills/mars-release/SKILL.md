---
name: mars-release
description: >-
  Cut, verify, tag, and publish an official Team 118 MARS GitHub Release.
  Use when the user asks to cut a new release, bump the MARS version, or
  publish a tagged Windows 11 release package.
---

# Cutting a Team 118 MARS Release

## Steps

1. **Sync `main` and check recent history:**
   - `git checkout main && git pull --ff-only`
   - `git fetch origin --tags && git log --oneline $(git tag --sort=-v:refname | head -n 1)..origin/main`
   - Check open PRs (`gh pr list -R lukalyc/mars --state open`) and recent `main` CI status (`gh run list -R lukalyc/mars --branch main --limit 3`).
   - Confirm the target SemVer version `X.Y.Z` (matching `tools/cut-release.ps1` conventions).

2. **Create a version-bump branch (`release/vX.Y.Z`):**
   - `git checkout -b release/vX.Y.Z`
   - Bump all **13** manifests (mirroring `tools/cut-release.ps1`), writing UTF-8 without BOM:
     - `shared/pyproject.toml`, `cart-hub/backend/pyproject.toml`, `pit-agent/pyproject.toml`, `debrief-agent/pyproject.toml`
     - `cart-hub/frontend/package.json`, `pit-agent/dashboard/package.json`, `debrief-agent/player/package.json`, `field-recorder/package.json`, `web-portal/package.json`
     - `cart-hub/backend/cart_hub/__init__.py`, `pit-agent/pit_agent/__init__.py`, `debrief-agent/debrief_agent/__init__.py`
     - `deploy/build-release.ps1` (`[string]$Version = "X.Y.Z"`)

3. **Verify and open the release PR:**
   - Run `pytest tests/test_item16_ci_release.py -q` to validate manifest parity and workflow invariants.
   - Commit with message `Release vX.Y.Z`, push `release/vX.Y.Z`, and open a PR against `main` summarizing merged PRs since the previous tag.
   - Wait for all CI checks to pass: `gh pr checks <N> -R lukalyc/mars --watch --interval 15`.

4. **Merge, tag, and watch the release workflow:**
   - Merge into `main`: `gh pr merge <N> -R lukalyc/mars --squash --delete-branch`.
   - Sync `main`, create annotated tag `vX.Y.Z`, and push it (separate from `gh`):
     - `git checkout main && git pull --ff-only`
     - `git tag -a vX.Y.Z -m "Team 118 MARS vX.Y.Z" && git push origin vX.Y.Z`
   - Find and watch the triggered `.github/workflows/release.yml` run:
     - `gh run list -R lukalyc/mars --workflow release.yml --limit 3`
     - `gh run watch <run-id> -R lukalyc/mars --interval 20 --exit-status`

5. **Confirm published assets:**
   - Run `gh release view vX.Y.Z -R lukalyc/mars --json tagName,name,url,publishedAt,assets`
   - Verify all 4 assets exist: `install.ps1`, `team118-mars-X.Y.Z.zip`, `team118-mars-X.Y.Z.zip.sha256`, and `team118-mars-X.Y.Z.zip.sig`.
