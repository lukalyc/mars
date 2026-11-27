<#
.SYNOPSIS
Idempotently provisions the Windows 11 Pit Station for Team 118 Pit Agent.
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$ArchiveRoot = "C:\FRC_MatchData",
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$AuthorizedSshKeyPath = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Invoke-Step {
    param([string]$Label, [scriptblock]$Action)
    if ($DryRun) {
        Write-Host "[DRY-RUN] $Label" -ForegroundColor Yellow
        return
    }
    Write-Host "[APPLY] $Label" -ForegroundColor Cyan
    & $Action
}

Write-Host "=== Team 118 Pit Station Windows 11 Provisioner ===" -ForegroundColor Green
Write-Host "ArchiveRoot : $ArchiveRoot"
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $DataRoot"

$LogsDir = Join-Path $DataRoot "logs"
$PitDataDir = Join-Path $DataRoot "pit_agent"
$ConfigPath = Join-Path $DataRoot "pit-config.yaml"
$DashboardDist = Join-Path (Join-Path (Join-Path $InstallRoot "current") "frontend") "pit-agent"

Invoke-Step "Create $InstallRoot, $DataRoot, $LogsDir, $PitDataDir, $ArchiveRoot" {
    foreach ($d in @($InstallRoot, $DataRoot, $LogsDir, $PitDataDir, $ArchiveRoot)) {
        if (-not (Test-Path $d)) {
            New-Item -ItemType Directory -Path $d -Force | Out-Null
        }
    }
}

if (-not (Test-Path $ConfigPath)) {
    $defaultYaml = @"
team_number: 118
archive_root: $ArchiveRoot
data_dir: $PitDataDir
dashboard_host: 127.0.0.1
dashboard_port: 8090
cart_hub_url: null
enable_mdns: true
poll_interval_seconds: 2.0
rclone_enabled: true
rclone_executable: rclone
rclone_remote: "team118-gdrive:"
rclone_root_folder: FRC_MatchData
rclone_max_backoff_seconds: 120.0
ffmpeg_enabled: true
ffmpeg_executable: ffmpeg
advantagescope_exe: null
scan_system_drives: true
extra_shuttle_watch_dirs: []
log_dir: $LogsDir
dashboard_dist_dir: $DashboardDist
"@
    Invoke-Step "Write default $ConfigPath" {
        Set-Content -Path $ConfigPath -Value $defaultYaml -Encoding UTF8
    }
}

Invoke-Step "Disable sleep and USB selective suspend on Pit PC" {
    & powercfg /change standby-timeout-ac 0
    & powercfg /SETACVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
    & powercfg /SETACTIVE SCHEME_CURRENT
}

Invoke-Step "Ensure Firewall rule for mDNS discovery (UDP 5353)" {
    if (-not (Get-NetFirewallRule -DisplayName "Team118-PitAgent-mDNS" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "Team118-PitAgent-mDNS" -Direction Inbound -Protocol UDP -LocalPort 5353 -Action Allow -Profile Private,Domain | Out-Null
    }
}

Invoke-Step "Enable Windows OpenSSH Server (sshd)" {
    $cap = Get-WindowsCapability -Online -Name "OpenSSH.Server~~~~0.0.1.0" -ErrorAction SilentlyContinue
    if ($null -ne $cap -and $cap.State -ne "Installed") {
        Add-WindowsCapability -Online -Name "OpenSSH.Server~~~~0.0.1.0" | Out-Null
    }
    Set-Service -Name sshd -StartupType Automatic -ErrorAction SilentlyContinue
    Start-Service -Name sshd -ErrorAction SilentlyContinue
    if ($AuthorizedSshKeyPath -and (Test-Path $AuthorizedSshKeyPath)) {
        $adminKeys = "C:\ProgramData\ssh\administrators_authorized_keys"
        $pubKey = (Get-Content -Path $AuthorizedSshKeyPath -Raw).Trim()
        Add-Content -Path $adminKeys -Value $pubKey
        & icacls $adminKeys /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null
    }
}

Write-Host "`nChecking Pit external tools:"
foreach ($tool in @("rclone", "ffmpeg")) {
    $found = Get-Command $tool -ErrorAction SilentlyContinue
    if ($null -ne $found) {
        Write-Host "  [OK] $tool -> $($found.Source)" -ForegroundColor Green
    }
    else {
        $hint = if ($tool -eq "rclone") { "winget install Rclone.Rclone" } else { "winget install Gyan.FFmpeg" }
        Write-Warning "  [MISSING] $tool not found on PATH. Install with: $hint"
    }
}

$CurrentBin = Join-Path (Join-Path $InstallRoot "current") "bin"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path (Join-Path (Join-Path $InstallRoot "current") "deploy") "winsw\Team118-PitAgent.xml"

Invoke-Step "Register Team118-PitAgent service (WinSW or Scheduled Task)" {
    if ((Test-Path $WinSwExe) -and (Test-Path $WinSwXmlSrc)) {
        $svcExe = Join-Path $InstallRoot "Team118-PitAgent.exe"
        $svcXml = Join-Path $InstallRoot "Team118-PitAgent.xml"
        Copy-Item -Path $WinSwExe -Destination $svcExe -Force
        Copy-Item -Path $WinSwXmlSrc -Destination $svcXml -Force
        & $svcExe install | Out-Null
    }
    else {
        $pyExe = Join-Path (Join-Path (Join-Path $InstallRoot "current") "venv") "Scripts\python.exe"
        $action = New-ScheduledTaskAction -Execute $pyExe -Argument "-m pit_agent.app --config `"$ConfigPath`"" -WorkingDirectory (Join-Path $InstallRoot "current")
        $trigger = New-ScheduledTaskTrigger -AtLogOn
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName "Team118-PitAgent" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    }
}

Invoke-Step "Create Desktop shortcut for Pit Dashboard" {
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut((Join-Path $Desktop "Team 118 Pit Sync Dashboard.lnk"))
    $Shortcut.TargetPath = "http://127.0.0.1:8090"
    $Shortcut.Save()
}

Write-Host "`nPit Station provisioning finished." -ForegroundColor Green
