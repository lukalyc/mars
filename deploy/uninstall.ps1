<#
.SYNOPSIS
Cleanly uninstalls Team 118 Pit Agent and/or Cart Hub services, tasks, shortcuts, and binaries.
Preserves match archive data (C:\FRC_MatchData) and configs/ledgers (C:\ProgramData\Team118)
unless -PurgeData is explicitly specified.
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [switch]$PurgeData,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

Write-Host "=== Team 118 MARS Uninstaller ===" -ForegroundColor Yellow
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $DataRoot (preserved unless -PurgeData is passed)"

if (-not $Force) {
    $ans = Read-Host "`nRemove Team 118 services, shortcuts, and binaries from $InstallRoot? [y/N]"
    if ($ans -notmatch "^(y|yes)$") {
        Write-Host "Uninstall cancelled."
        exit 0
    }
}

# 1. Stop and uninstall Windows Services (WinSW)
foreach ($svcName in @("Team118-PitAgent", "Team118-CartHub")) {
    $svc = Get-Service -Name $svcName -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        Write-Host "Stopping and uninstalling service $svcName..." -ForegroundColor Cyan
        Stop-Service -Name $svcName -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
        $exe = Join-Path $InstallRoot ($svcName + ".exe")
        if (Test-Path $exe) {
            & $exe uninstall | Out-Null
        }
        else {
            & sc.exe delete $svcName | Out-Null
        }
    }
}

# 2. Stop and unregister Scheduled Tasks
foreach ($taskName in @("Team118-PitAgent", "Team118-CartHub", "Team118-CartKiosk")) {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Write-Host "Removing Scheduled Task $taskName..." -ForegroundColor Cyan
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    }
}

# 3. Remove Firewall Rules (if admin)
foreach ($fwName in @("Team118-PitAgent-mDNS", "Team118-CartHub-HTTP", "Team118-CartHub-mDNS")) {
    if (Get-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue) {
        Remove-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue
    }
}

# 4. Remove Desktop & Start Menu shortcuts
$Desktop = [Environment]::GetFolderPath("Desktop")
foreach ($scName in @(
    "Team 118 MARS Pit Dashboard.lnk",
    "Team 118 MARS Pit Dashboard.url",
    "Team 118 MARS Match Archive.lnk",
    "Team 118 MARS Cart Hub.lnk",
    "Team 118 MARS Cart Hub.url",
    "Team 118 MARS Cart Kiosk (Fullscreen).lnk",
    "Team 118 Pit Dashboard.lnk",
    "Team 118 Pit Dashboard.url",
    "Team 118 Pit Sync Dashboard.lnk",
    "Team 118 Match Archive.lnk",
    "Team 118 Cart Hub.lnk",
    "Team 118 Cart Hub.url",
    "Team 118 Cart Kiosk (Fullscreen).lnk"
)) {
    $p = Join-Path $Desktop $scName
    if (Test-Path $p) {
        Write-Host "Removing Desktop shortcut $scName..." -ForegroundColor DarkGray
        Remove-Item -Path $p -Force -ErrorAction SilentlyContinue
    }
}

$StartPrograms = [Environment]::GetFolderPath("Programs")
foreach ($menuName in @("Team 118 MARS", "Team 118 Pit AdvantageScope")) {
    $MenuDir = Join-Path $StartPrograms $menuName
    if (Test-Path $MenuDir) {
        Write-Host "Removing Start Menu folder $MenuDir..." -ForegroundColor DarkGray
        Remove-Item -Path $MenuDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# 5. Remove InstallRoot (handle junction safely first)
if (Test-Path $InstallRoot) {
    $currentLink = Join-Path $InstallRoot "current"
    if (Test-Path $currentLink) {
        $item = Get-Item $currentLink -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            cmd /c rmdir "`"$currentLink`"" | Out-Null
        }
    }
    Write-Host "Removing $InstallRoot..." -ForegroundColor Cyan
    Remove-Item -Path $InstallRoot -Recurse -Force -ErrorAction SilentlyContinue
}

if ($PurgeData -and (Test-Path $DataRoot)) {
    Write-Host "Purging config & ledger data at $DataRoot..." -ForegroundColor Yellow
    Remove-Item -Path $DataRoot -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "`nUninstall complete." -ForegroundColor Green
if (-not $PurgeData) {
    Write-Host "Note: Match archives and configs in $DataRoot were preserved." -ForegroundColor DarkGray
}
