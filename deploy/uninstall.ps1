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

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

$IsAdmin = Test-IsAdmin
if (-not $IsAdmin) {
    $scriptPath = $MyInvocation.MyCommand.Path
    if (-not $Force -and $scriptPath -and (Test-Path $scriptPath)) {
        $elev = Read-Host "Administrator privileges are required to uninstall services and restore settings. Re-launch as Administrator? [Y/n]"
        if (-not $elev -or $elev -match "^(y|yes)$") {
            $argList = @(
                "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$scriptPath`"",
                "-InstallRoot", "`"$InstallRoot`"",
                "-DataRoot", "`"$DataRoot`""
            )
            if ($PurgeData) { $argList += "-PurgeData" }
            if ($Force) { $argList += "-Force" }
            Start-Process -FilePath "powershell.exe" -ArgumentList ($argList -join " ") -Verb RunAs
            exit 0
        }
    }
    throw "Run uninstall.ps1 in an elevated Administrator PowerShell (required to remove services, tasks, and firewall rules)."
}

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
foreach ($svcName in @("Team118-PitAgent", "Team118-CartHub", "Team118-DebriefAgent", "Team118-FieldRecorder", "Team118-DsCompanion")) {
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
foreach ($taskName in @("Team118-PitAgent", "Team118-PitDashboard", "Team118-CartHub", "Team118-CartKiosk", "Team118-DebriefAgent", "Team118-DebriefBrowser", "Team118-FieldRecorder", "Team118-DsCompanion")) {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Write-Host "Removing Scheduled Task $taskName..." -ForegroundColor Cyan
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    }
}

foreach ($launcherPath in @(
    (Join-Path $DataRoot "launch-pit-dashboard.ps1"),
    (Join-Path $DataRoot "launch-debrief-browser.ps1"),
    (Join-Path $InstallRoot "launch-pit-dashboard.ps1"),
    (Join-Path $InstallRoot "run-debriefagent.ps1"),
    (Join-Path $InstallRoot "run-field-recorder.ps1"),
    (Join-Path $InstallRoot "run-dscompanion.ps1")
)) {
    if (Test-Path $launcherPath) {
        Write-Host "Removing launcher script $launcherPath..." -ForegroundColor DarkGray
        Remove-Item -Path $launcherPath -Force -ErrorAction SilentlyContinue
    }
}

# 3. Remove Firewall Rules & best-effort Defender exclusions (if admin)
foreach ($fwName in @("Team118-PitAgent-mDNS", "Team118-CartHub-HTTP", "Team118-CartHub-mDNS", "Team118-DsCompanion*")) {
    if (Get-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue) {
        Remove-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue
    }
}
if (Get-Command Remove-MpPreference -ErrorAction SilentlyContinue) {
    try {
        $mpPaths = @($InstallRoot, $DataRoot, "C:\FRC_DebriefData") | Where-Object { $_ }
        Remove-MpPreference -ExclusionPath $mpPaths -ErrorAction SilentlyContinue
    }
    catch {}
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
    "Team 118 Video Browser.lnk",
    "Team 118 Video Browser.url",
    "Team 118 Field Recorder.lnk",
    "Team 118 Field Recorder.url",
    "Team 118 Field Footage.lnk",
    "STOP Team 118 MARS (Emergency).lnk",
    "START Team 118 MARS (Driver Station).lnk",
    "Team 118 Match Data Folder.lnk",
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

# 5. Restore the adapter IP config that provisioning replaced (only if it still holds our IP)
$NetworkBackupPath = Join-Path $DataRoot "network-backup.json"
if (Test-Path $NetworkBackupPath) {
    try {
        $nb = Get-Content -Path $NetworkBackupPath -Raw | ConvertFrom-Json
        $adapter = [string]$nb.adapter
        $staticIp = [string]$nb.configured_static
        if ($adapter -and $staticIp) {
            $currentIps = @(Get-NetIPAddress -InterfaceAlias $adapter -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object { $_.IPAddress })
            if ($currentIps -contains $staticIp) {
                Write-Host "Restoring previous IP configuration on '$adapter'..." -ForegroundColor Cyan
                $dns = @($nb.dns_servers) | Where-Object { $_ }
                if ([string]$nb.dhcp -eq "Enabled") {
                    $lanHelper = Join-Path $PSScriptRoot "lan-address.ps1"
                    if (Test-Path $lanHelper) {
                        . $lanHelper
                        $restored = Reset-AdapterToDhcp -AdapterName $adapter -WaitSeconds 20
                        $restoredIps = @($restored.UsableAddresses)
                        if ($restoredIps.Count -gt 0) {
                            Write-Host "  '$adapter' is back on DHCP ($($restoredIps -join ', '))." -ForegroundColor Green
                        }
                        else {
                            Write-Host "  '$adapter' has DHCP enabled but no lease yet - run 'ipconfig /renew $adapter'." -ForegroundColor Yellow
                        }
                    }
                    else {
                        Set-NetIPInterface -InterfaceAlias $adapter -AddressFamily IPv4 -Dhcp Enabled -ErrorAction SilentlyContinue
                        Get-NetIPAddress -InterfaceAlias $adapter -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                            Where-Object { $_.PrefixOrigin -ne "WellKnown" } |
                            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
                        Set-DnsClientServerAddress -InterfaceAlias $adapter -ResetServerAddresses -ErrorAction SilentlyContinue
                        # Enabling DHCP does not re-acquire a lease on its own - renew, or the adapter
                        # stays addressless and the PC looks offline after an uninstall.
                        & ipconfig /renew $adapter | Out-Null
                        Start-Sleep -Seconds 3
                        $restoredIps = @(Get-NetIPAddress -InterfaceAlias $adapter -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                            Where-Object { $_.IPAddress -notlike "169.254.*" } | ForEach-Object { $_.IPAddress })
                        if ($restoredIps.Count -gt 0) {
                            Write-Host "  '$adapter' is back on DHCP ($($restoredIps -join ', '))." -ForegroundColor Green
                        }
                        else {
                            Write-Host "  '$adapter' DHCP enabled but no lease yet - run 'ipconfig /renew $adapter'." -ForegroundColor Yellow
                        }
                    }
                }
                else {
                    $firstAddr = @($nb.addresses)[0]
                    if ($null -ne $firstAddr -and $firstAddr.ip) {
                        $prefix = if ($firstAddr.prefix_length) { [int]$firstAddr.prefix_length } else { 24 }
                        $gw = @($nb.gateways) | Select-Object -First 1
                        Get-NetIPAddress -InterfaceAlias $adapter -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                            Where-Object { $_.PrefixOrigin -ne "WellKnown" } |
                            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
                        $newIpArgs = @{
                            InterfaceAlias = $adapter
                            IPAddress      = [string]$firstAddr.ip
                            PrefixLength   = $prefix
                            ErrorAction    = "SilentlyContinue"
                        }
                        if ($gw) { $newIpArgs["DefaultGateway"] = [string]$gw }
                        New-NetIPAddress @newIpArgs | Out-Null
                        if ($dns.Count -gt 0) {
                            Set-DnsClientServerAddress -InterfaceAlias $adapter -ServerAddresses $dns -ErrorAction SilentlyContinue
                        }
                        Write-Host "  '$adapter' restored to static $($firstAddr.ip)/$prefix." -ForegroundColor Green
                    }
                }
            }
            else {
                Write-Host "Leaving '$adapter' IP settings alone (it no longer has $staticIp)." -ForegroundColor DarkGray
            }
        }
    }
    catch {
        Write-Warning "Could not restore the previous IP configuration: $($_.Exception.Message)"
        Write-Host "  Restore manually: netsh interface ipv4 set address name=`"<adapter>`" source=dhcp" -ForegroundColor Yellow
    }
}

# 5b. Undo the kiosk shell before its launcher disappears.
# A cart set up with deploy/enable-cart-kiosk.ps1 runs C:\Team118\launch-kiosk.ps1 as its
# shell; this uninstall deletes that file, and a dangling shell boots to a blank screen with
# no Explorer and no taskbar to recover from.
$userWinlogon = "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Winlogon"
$kioskShell = (Get-ItemProperty -Path $userWinlogon -Name "Shell" -ErrorAction SilentlyContinue).Shell
if ($kioskShell -and $kioskShell -match "launch-kiosk\.ps1") {
    Remove-ItemProperty -Path $userWinlogon -Name "Shell" -ErrorAction SilentlyContinue
    Write-Host "Removed the kiosk shell: the next sign-in starts Explorer normally." -ForegroundColor Green
    Write-Host "Sign-in is still automatic if it was enabled - run deploy/enable-cart-kiosk.ps1 -Revert to restore the sign-in screen." -ForegroundColor Yellow
}

# 6. Remove InstallRoot (handle junction safely first)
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
else {
    # install-meta.json / network-backup.json describe an installation that no longer exists;
    # leaving them behind makes the next run report a stale "existing installation" role.
    foreach ($staleName in @("install-meta.json", "network-backup.json", "network-state.json")) {
        $stalePath = Join-Path $DataRoot $staleName
        if (Test-Path $stalePath) {
            Remove-Item -Path $stalePath -Force -ErrorAction SilentlyContinue
            Write-Host "Removed stale install state $staleName." -ForegroundColor DarkGray
        }
    }
}

Write-Host "`nUninstall complete." -ForegroundColor Green
if (-not $PurgeData) {
    Write-Host "Note: Match archives and configs in $DataRoot were preserved." -ForegroundColor DarkGray
}
