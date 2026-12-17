# Configuring `rclone` for Team 118's Google Shared Drive (Windows 11)

`pit-agent` uses `rclone` to upload `.wpilog` telemetry logs, field videos, and Limelight clips to the Team 118 Google Shared Drive in strict priority order.

## 1. Install `rclone`
Open PowerShell on the Pit PC:
```powershell
winget install Rclone.Rclone
```

## 2. Configure the `team118-gdrive` Remote (Machine-Wide Config)
Because the Pit Agent background service runs as `LocalSystem` (not your interactive desktop user), `rclone` must store its token at `C:\ProgramData\Team118\rclone.conf` (`RCLONE_CONFIG`). Run PowerShell as Administrator:
```powershell
New-Item -ItemType Directory -Force -Path "C:\ProgramData\Team118" | Out-Null
& "C:\Team118\current\bin\rclone.exe" config --config "C:\ProgramData\Team118\rclone.conf"
```
(If `rclone` is on your PATH, `rclone config --config "C:\ProgramData\Team118\rclone.conf"` works identically.)

Follow the prompts:
1. `n` (New remote)
2. Name: **`team118-gdrive`** (must match `rclone_remote: "team118-gdrive:"` in `pit-agent/config.example.yaml` / `C:\ProgramData\Team118\pit-config.yaml`)
3. Storage type: **`drive`** (Google Drive)
4. `client_id` / `client_secret`: press **Enter** to leave blank (or enter your team's Google OAuth app credentials for higher quota)
5. Scope: **`1`** (Full access to all files) or **`drive.file`** if restricted
6. Edit advanced config: **`n`**
7. Use web browser to authenticate: **`y`** -> sign in with the pit Google account
8. **Configure this as a Shared Drive (Team Drive)?** -> **`y`**
9. Select your Team 118 Shared Drive from the numbered list!
10. Confirm **`y`**, then **`q`** to quit config.

## 3. Verify Upload Access
```powershell
& "C:\Team118\current\bin\rclone.exe" lsd team118-gdrive: --config "C:\ProgramData\Team118\rclone.conf"
& "C:\Team118\current\bin\rclone.exe" mkdir team118-gdrive:FRC_MatchData --config "C:\ProgramData\Team118\rclone.conf"
```
Once those succeed, `pit-agent` will automatically upload every synced match under `FRC_MatchData/<Year>_<Event>/<Match>/`.
