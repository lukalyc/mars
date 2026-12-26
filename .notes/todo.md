# Todo

Tracks open hardware/investigation items and explicit deferred scope now that the staged `v1.5.0` roadmap has shipped.

---

## 1. Open Hardware & Investigation Items

- **[hardware] Official USB shuttle drive:** Get a USB drive that will serve as the official one.
- **[investigate] Trial DogLog Studio Desktop + MCP / `wpilog-parser` workflow:** Test DogLog Studio (`doglog.studio`) against local `C:\FRC_MatchData\` `.wpilog` archives (including Studio MCP + `npx skills add jonahsnider/wpilog-parser`) to evaluate whether Team 118 software wants to adopt it alongside/over AdvantageScope. Note: DogLog Studio removed `.hoot` playback (CTRE EULA) and does not open `.dslog`, so AdvantageScope remains needed for those formats.

---

## 2. Completed Roadmap

- **`v1.5.0` staged multi-PR roadmap (PRs 1–9):** Completed and shipped in PRs #56–#65, plus the `v1.5.0` release PR.

---

## 3. Explicit Decisions & Deferred Scope

- **Dormant TBA modules:** Keep `shared/frc_match_core/tba.py`, `pit-agent/pit_agent/tba_client.py`, and `/api/schedule` intact through a full competition season before deciding on removal.
- **Deferred / out of scope for now:** Debrief workflow additions (season phase schedule population/overrides, cross-laptop camera start-marks, dual-angle playback, stylus telestrator/bookmarks), telemetry/hardware UI alerts (`.wpilog` match-health badges, Limelight clip count/auto-prune, UI disk banners/prune), and LAN-served offline fleet OTA.
