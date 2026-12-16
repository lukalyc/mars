# TBA Deprecation & Limelight Hardware Notes

## 1. The Blue Alliance (TBA) Integration Deprecation (`2026-12-16`)

**Status:** Unwired from Cart Hub and Pit Dashboard UIs; backend modules kept dormant (`PitConfig.tba_enabled = False` by default).

### Why TBA Was Unwired
- **Offline-first competition reliability:** Match ingestion and bundling must never depend on venue internet, external API availability, or schedule timing heuristics.
- **Deterministic operator-driven routing:**
  - The **Pit PC** owns the authoritative **Active Event** name (e.g. `Manor` → `2026_Manor/`), synced to Cart over Ethernet and Shuttle SSD.
  - The **Cart Hub** owns the **Active Match** selector (`P`/`Q`/`E` + number), with local `.wpilog` FMS match-label verification and grouped Run Card staging when mismatches or missed cycles occur.

### Dormant Backend Locations (Preserved for Future Reference)
- `shared/frc_match_core/tba.py` — TBA v3 data models and schedule matching helpers.
- `pit-agent/pit_agent/tba_client.py` — `TbaScheduleWorker` (not started when `tba_enabled: false`).
- `GET/POST /api/schedule` on Cart Hub and Pit Agent — remain functional for legacy tests or future opt-in re-enablement.

---

## 2. Limelight Hardware Testing Notes

The following real-world Limelight behaviors must be validated on physical robot hardware before competition:

1. **System Clock Skew (No UI Clock Setting):**
   - Limelights lack a battery-backed RTC and their web UI does not expose a manual clock setting. Recorded filenames (`rewind_YYYYMMDD_HHMMSS.avi`) have been observed off by years.
   - **Software mitigation:** When Active Match is set and a single clip arrives from a Limelight (with no staged triage pending), Cart routes it straight to the Active Match regardless of filename year. When multiple runs are being triaged, clips with implausible timestamps are placed into an **Unstamped Limelight Clips** group for 1-tap assignment.
2. **2-Video Storage Limit / Ring-Buffer Cleanup:**
   - Observed on physical Limelights: after ~2 saved Rewind videos, new recordings can fail if old clips are not automatically pruned as documented by Limelight.
   - **Action item:** Test multi-match Rewind capture + Cart download + Limelight storage behavior on real Limelight hardware on the robot to confirm whether Cart or robot code needs explicit cleanup or if a firmware update resolves ring-buffer eviction.
3. **Power-Loss Flush Behavior:**
   - Limelight Rewind buffers in RAM and flushes to disk when triggered at match end. If the robot loses power mid-match, no Limelight clip may exist for that match while the roboRIO still has a `.wpilog`. Cart's Run Card triage handles mismatched counts across roboRIO and Limelights cleanly.
