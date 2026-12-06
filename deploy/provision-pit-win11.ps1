<#
.SYNOPSIS
Idempotently provisions a Windows 11 Pit Station for Team 118 Pit Agent.
Supports both Administrator (WinSW service, NIC config, Firewall, Power, SSH) and
standard-user installs (Scheduled Task at logon + Desktop & Start Menu shortcuts).
Windows PowerShell 5.1 compatible.
#>
param(
    [int]$TeamNumber = 118,
    [string]$ArchiveRoot = "C:\FRC_MatchData",
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [int]$DashboardPort = 8090,
    [string]$CartHubUrl = "",
    [string]$PitNicName = "",
    [string]$PitIp = "10.1.18.240",
    [bool]$EnableRclone = $true,
    [string]$RcloneRemote = "team118-gdrive:",
    [string]$RcloneRootFolder = "FRC_MatchData",
    [string]$AdvantageScopeExe = "",
    [string]$AuthorizedSshKeyPath = "",
    [string]$PairingToken = "",
    [string[]]$AllowedCartHosts = @(),
    [bool]$CreateDesktopShortcuts = $true,
    [bool]$CreateStartMenuShortcuts = $true,
    [switch]$ForceConfig,
    [switch]$SkipPower,
    [switch]$SkipFirewall,
    [switch]$SkipSsh,
    [switch]$SkipServiceRegistration,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

$IsAdmin = Test-IsAdmin

function Invoke-Step {
    param([string]$Label, [scriptblock]$Action)
    if ($DryRun) {
        Write-Host "[DRY-RUN] $Label" -ForegroundColor Yellow
        return
    }
    Write-Host "[APPLY] $Label" -ForegroundColor Cyan
    & $Action
}

function Find-ChromiumBrowser {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) { return $c }
    }
    return $null
}

function New-AppUrlShortcut {
    param(
        [string]$Directory,
        [string]$Name,
        [string]$Url,
        [string]$Description = ""
    )
    if (-not (Test-Path $Directory)) {
        New-Item -ItemType Directory -Path $Directory -Force | Out-Null
    }
    $browser = Find-ChromiumBrowser
    if ($browser) {
        $WshShell = New-Object -ComObject WScript.Shell
        $lnkPath = Join-Path $Directory ($Name + ".lnk")
        $sc = $WshShell.CreateShortcut($lnkPath)
        $sc.TargetPath = $browser
        $sc.Arguments = "--app=$Url"
        $sc.Description = $Description
        $sc.IconLocation = "$browser,0"
        $sc.Save()
    }
    else {
        $urlPath = Join-Path $Directory ($Name + ".url")
        Set-Content -Path $urlPath -Value "[InternetShortcut]`r`nURL=$Url" -Encoding ASCII
    }
}

function New-PowerShellShortcut {
    param(
        [string]$Directory,
        [string]$Name,
        [string]$ScriptPath,
        [string]$Arguments = "",
        [string]$Description = ""
    )
    if (-not (Test-Path $Directory)) {
        New-Item -ItemType Directory -Path $Directory -Force | Out-Null
    }
    $WshShell = New-Object -ComObject WScript.Shell
    $lnkPath = Join-Path $Directory ($Name + ".lnk")
    $sc = $WshShell.CreateShortcut($lnkPath)
    $sc.TargetPath = "powershell.exe"
    $fullArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`""
    if ($Arguments) { $fullArgs = "$fullArgs $Arguments" }
    $sc.Arguments = $fullArgs
    $sc.WorkingDirectory = $InstallRoot
    $sc.Description = $Description
    $sc.Save()
}

function New-FolderShortcut {
    param(
        [string]$Directory,
        [string]$Name,
        [string]$FolderPath,
        [string]$Description = ""
    )
    if (-not (Test-Path $Directory)) {
        New-Item -ItemType Directory -Path $Directory -Force | Out-Null
    }
    $WshShell = New-Object -ComObject WScript.Shell
    $lnkPath = Join-Path $Directory ($Name + ".lnk")
    $sc = $WshShell.CreateShortcut($lnkPath)
    $sc.TargetPath = $FolderPath
    $sc.Description = $Description
    $sc.Save()
}

Write-Host "=== Team 118 Pit Station Windows 11 Provisioner ===" -ForegroundColor Green
Write-Host "ArchiveRoot : $ArchiveRoot"
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $DataRoot"
Write-Host "Privileges  : $(if ($IsAdmin) { 'Administrator' } else { 'Standard User' })"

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

if ($ForceConfig -or -not (Test-Path $ConfigPath)) {
    $cartHubYamlVal = if ($CartHubUrl) { "`"$CartHubUrl`"" } else { "null" }
    $ascopeYamlVal = if ($AdvantageScopeExe) { "`"$($AdvantageScopeExe -replace '\\', '\\')`"" } else { "null" }
    $rcloneEnabledStr = if ($EnableRclone) { "true" } else { "false" }
    $pairingYamlVal = if ($PairingToken) { "`"$PairingToken`"" } else { '""' }
    $allowedCartsYaml = if ($AllowedCartHosts.Count -gt 0) {
        "`n" + (($AllowedCartHosts | ForEach-Object { "  - $_" }) -join "`n")
    } else {
        " []"
    }
    $defaultYaml = @"
team_number: $TeamNumber
archive_root: $ArchiveRoot
data_dir: $PitDataDir
dashboard_host: 127.0.0.1
dashboard_port: $DashboardPort
cart_hub_url: $cartHubYamlVal
allowed_cart_hosts:$allowedCartsYaml
pairing_token: $pairingYamlVal
enable_mdns: true
poll_interval_seconds: 2.0
rclone_enabled: $rcloneEnabledStr
rclone_executable: rclone
rclone_remote: "$RcloneRemote"
rclone_root_folder: $RcloneRootFolder
rclone_max_backoff_seconds: 120.0
ffmpeg_enabled: false
ffmpeg_executable: ffmpeg
advantagescope_exe: $ascopeYamlVal
scan_system_drives: true
extra_shuttle_watch_dirs: []
log_dir: $LogsDir
dashboard_dist_dir: $DashboardDist
"@
    Invoke-Step "Write $ConfigPath" {
        [System.IO.File]::WriteAllText($ConfigPath, $defaultYaml, (New-Object System.Text.UTF8Encoding($false)))
    }
}
else {
    Write-Host "[KEEP] Preserving existing $ConfigPath (pass -ForceConfig to overwrite)" -ForegroundColor DarkGray
}

# Optional Pit NIC static IP configuration (Admin only)
if ($PitNicName) {
    if ($IsAdmin) {
        Invoke-Step "Configure Pit Ethernet '$PitNicName' to static $PitIp/24 (no gateway)" {
            & netsh interface ipv4 set address name="$PitNicName" source=static address=$PitIp mask=255.255.255.0 gateway=none | Out-Null
            if ($LASTEXITCODE -ne 0) {
                Get-NetIPAddress -InterfaceAlias $PitNicName -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
                Get-NetRoute -InterfaceAlias $PitNicName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
                Set-NetIPInterface -InterfaceAlias $PitNicName -Dhcp Disabled | Out-Null
                New-NetIPAddress -InterfaceAlias $PitNicName -IPAddress $PitIp -PrefixLength 24 | Out-Null
            }
            Set-NetConnectionProfile -InterfaceAlias $PitNicName -NetworkCategory Private -ErrorAction SilentlyContinue
        }
    }
    else {
        Write-Warning "Skipping NIC configuration for '$PitNicName' (requires Administrator privileges)."
    }
}

if (-not $SkipPower) {
    if ($IsAdmin) {
        Invoke-Step "Disable sleep and USB selective suspend on Pit PC" {
            & powercfg /change standby-timeout-ac 0
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
            & powercfg /SETACTIVE SCHEME_CURRENT
        }
    }
    else {
        Write-Host "[SKIP] Power plan tuning requires Administrator privileges." -ForegroundColor DarkGray
    }
}

if (-not $SkipFirewall) {
    if ($IsAdmin) {
        Invoke-Step "Ensure Firewall rule for mDNS discovery (UDP 5353)" {
            if (-not (Get-NetFirewallRule -DisplayName "Team118-PitAgent-mDNS" -ErrorAction SilentlyContinue)) {
                New-NetFirewallRule -DisplayName "Team118-PitAgent-mDNS" -Direction Inbound -Protocol UDP -LocalPort 5353 -Action Allow -Profile Private,Domain | Out-Null
            }
        }
    }
    else {
        Write-Host "[SKIP] Firewall rule requires Administrator privileges." -ForegroundColor DarkGray
    }
}

if (-not $SkipSsh -and $IsAdmin) {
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
            $existingKeys = if (Test-Path $adminKeys) { Get-Content -Path $adminKeys -Raw } else { "" }
            if ($pubKey -and -not $existingKeys.Contains($pubKey)) {
                Add-Content -Path $adminKeys -Value $pubKey
            }
            & icacls $adminKeys /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null

            # Key installed: turn off password logins so SSH can't be brute-forced (Win32-OpenSSH compatible)
            $sshdConfig = "C:\ProgramData\ssh\sshd_config"
            if (Test-Path $sshdConfig) {
                $lines = Get-Content -Path $sshdConfig | Where-Object { $_ -notmatch '^\s*#?\s*(PasswordAuthentication|PubkeyAuthentication|KbdInteractiveAuthentication)\b' }
                $lines = @("PasswordAuthentication no", "PubkeyAuthentication yes") + $lines
                [System.IO.File]::WriteAllLines($sshdConfig, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
                Restart-Service -Name sshd -ErrorAction SilentlyContinue
            }
        }
    }
}

Write-Host "`nChecking Pit external tools:"
foreach ($tool in @("rclone")) {
    $found = Get-Command $tool -ErrorAction SilentlyContinue
    if ($null -ne $found) {
        Write-Host "  [OK] $tool -> $($found.Source)" -ForegroundColor Green
    }
    else {
        Write-Warning "  [MISSING] $tool not found on PATH. Install with: winget install Rclone.Rclone"
    }
}

$CurrentDir = Join-Path $InstallRoot "current"
$CurrentBin = Join-Path $CurrentDir "bin"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path (Join-Path $CurrentDir "deploy") "winsw\Team118-PitAgent.xml"

if (-not $SkipServiceRegistration) {
    Invoke-Step "Register Team118-PitAgent background service (WinSW or Scheduled Task)" {
        if ($IsAdmin -and (Test-Path $WinSwExe) -and (Test-Path $WinSwXmlSrc)) {
            $svcExe = Join-Path $InstallRoot "Team118-PitAgent.exe"
            $svcXml = Join-Path $InstallRoot "Team118-PitAgent.xml"
            $existingSvc = Get-Service -Name "Team118-PitAgent" -ErrorAction SilentlyContinue
            if ($null -ne $existingSvc -and $existingSvc.Status -ne "Stopped") {
                Stop-Service -Name "Team118-PitAgent" -Force -ErrorAction SilentlyContinue
                Start-Sleep -Seconds 2
            }
            Copy-Item -Path $WinSwExe -Destination $svcExe -Force
            $xmlBody = Get-Content -Path $WinSwXmlSrc -Raw
            $xmlBody = $xmlBody.Replace("C:\Team118", $InstallRoot).Replace("C:\ProgramData\Team118", $DataRoot)
            [System.IO.File]::WriteAllText($svcXml, $xmlBody, (New-Object System.Text.UTF8Encoding($false)))
            if ($null -eq $existingSvc) {
                & $svcExe install | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "WinSW install failed for Team118-PitAgent" }
            }
            # Remove any legacy Scheduled Task so both don't fight over port 8090
            Unregister-ScheduledTask -TaskName "Team118-PitAgent" -Confirm:$false -ErrorAction SilentlyContinue
        }
        else {
            $pyW = Join-Path (Join-Path $CurrentDir "venv") "Scripts\pythonw.exe"
            $pyExe = if (Test-Path $pyW) { $pyW } else { Join-Path (Join-Path $CurrentDir "venv") "Scripts\python.exe" }
            $action = New-ScheduledTaskAction -Execute $pyExe -Argument "-m pit_agent.app --config `"$ConfigPath`"" -WorkingDirectory $CurrentDir
            $trigger = New-ScheduledTaskTrigger -AtLogOn
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
            Register-ScheduledTask -TaskName "Team118-PitAgent" -Action $action -Trigger $trigger -Settings $settings -Description "Team 118 FRC Pit Sync & Google Shared Drive Uploader" -Force | Out-Null
        }
    }
}

$DashboardUrl = "http://127.0.0.1:$DashboardPort"
$DeployDir = Join-Path $CurrentDir "deploy"

if ($CreateDesktopShortcuts) {
    Invoke-Step "Create Desktop shortcuts (Pit Dashboard & Match Archive)" {
        $Desktop = [Environment]::GetFolderPath("Desktop")
        New-AppUrlShortcut -Directory $Desktop -Name "Team 118 Pit Dashboard" -Url $DashboardUrl -Description "Open Team 118 Pit Sync Dashboard"
        New-FolderShortcut -Directory $Desktop -Name "Team 118 Match Archive" -FolderPath $ArchiveRoot -Description "Open local FRC match telemetry & video archive"
    }
}

if ($CreateStartMenuShortcuts) {
    Invoke-Step "Create Start Menu shortcuts (Team 118 Pit AdvantageScope)" {
        $StartPrograms = [Environment]::GetFolderPath("Programs")
        $MenuDir = Join-Path $StartPrograms "Team 118 Pit AdvantageScope"
        New-AppUrlShortcut -Directory $MenuDir -Name "Pit Sync Dashboard" -Url $DashboardUrl -Description "Open Team 118 Pit Sync Dashboard"
        New-FolderShortcut -Directory $MenuDir -Name "Open Match Archive" -FolderPath $ArchiveRoot -Description "Open local match archive folder"

        $updateScript = Join-Path $DeployDir "update.ps1"
        if (Test-Path $updateScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Update to Latest Release" -ScriptPath $updateScript -Arguments "-Role Pit -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Download and install the latest Team 118 release from GitHub"
        }
        $wizardScript = Join-Path $DeployDir "install.ps1"
        if (Test-Path $wizardScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Setup Wizard & Reconfigure" -ScriptPath $wizardScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Re-run the Team 118 setup wizard"
        }
        $verifyScript = Join-Path $DeployDir "verify-node.ps1"
        if (Test-Path $verifyScript) {
            $WshShell = New-Object -ComObject WScript.Shell
            $sc = $WshShell.CreateShortcut((Join-Path $MenuDir "Run Health Check.lnk"))
            $sc.TargetPath = "powershell.exe"
            $sc.Arguments = "-NoExit -NoProfile -ExecutionPolicy Bypass -File `"$verifyScript`" -Role Pit -Port $DashboardPort -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`" -ArchiveRoot `"$ArchiveRoot`""
            $sc.Description = "Run Team 118 Pit Station health verification"
            $sc.Save()
        }
        $uninstallScript = Join-Path $DeployDir "uninstall.ps1"
        if (Test-Path $uninstallScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Uninstall Team 118 Pit System" -ScriptPath $uninstallScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Uninstall Team 118 Pit AdvantageScope services and shortcuts"
        }
    }
}

Write-Host "`nPit Station provisioning finished." -ForegroundColor Green
