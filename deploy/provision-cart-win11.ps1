<#
.SYNOPSIS
Idempotently provisions a Windows 11 mini-PC (or laptop) as the Team 118 Cart Hub appliance.
Windows PowerShell 5.1 compatible.
#>
param(
    [int]$TeamNumber = 118,
    [string]$EventCode = "TXHOU",
    [string]$RobotNicName = "",
    [string]$PitNicName = "",
    [string]$RobotIp = "10.1.18.250",
    [int]$HttpPort = 8080,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$AuthorizedSshKeyPath = "",
    [string]$PairingToken = "",
    [bool]$CreateDesktopShortcuts = $true,
    [bool]$CreateStartMenuShortcuts = $true,
    [switch]$ForceConfig,
    [switch]$SkipWirelessDisable,
    [switch]$SkipKiosk,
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
    param([string]$Label, [scriptblock]$Action, [switch]$Optional)
    if ($DryRun) {
        Write-Host "[DRY-RUN] $Label" -ForegroundColor Yellow
        return
    }
    Write-Host "[APPLY] $Label" -ForegroundColor Cyan
    if (-not $Optional) {
        & $Action
        return
    }
    # Optional steps (network, SSH, power, firewall) depend on Windows features, Windows
    # Update reachability, or admin rights. A failure here must never abort provisioning:
    # the service registration and shortcuts that follow are what make the install usable.
    try {
        & $Action
    }
    catch {
        $msg = $_.Exception.Message
        Write-Warning "[WARN] $Label failed: $msg"
        Write-Host "       Continuing with the remaining steps. Re-run this wizard with -ForceConfig to retry." -ForegroundColor DarkGray
        $script:OptionalFailures += "$Label ($msg)"
    }
}

$script:OptionalFailures = @()

function Write-NetworkBackup {
    param([string]$AdapterName, [string]$StaticIp)
    $backupPath = Join-Path $DataRoot "network-backup.json"
    if (Test-Path $backupPath) { return }
    $addresses = @(Get-NetIPAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.PrefixOrigin -ne "WellKnown" } |
        ForEach-Object { [ordered]@{ ip = $_.IPAddress; prefix_length = [int]$_.PrefixLength } })
    $gateways = @(Get-NetRoute -InterfaceAlias $AdapterName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
        ForEach-Object { $_.NextHop })
    $dnsServers = @(Get-DnsClientServerAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        ForEach-Object { $_.ServerAddresses })
    $dhcp = (Get-NetIPInterface -InterfaceAlias $AdapterName -AddressFamily IPv4 -ErrorAction SilentlyContinue).Dhcp
    $payload = [ordered]@{
        adapter           = $AdapterName
        dhcp              = [string]$dhcp
        addresses         = $addresses
        gateways          = $gateways
        dns_servers       = $dnsServers
        configured_static = $StaticIp
        saved_at          = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    }
    try {
        $json = $payload | ConvertTo-Json -Depth 4
        [System.IO.File]::WriteAllText($backupPath, $json, (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "       Previous IP config saved to $backupPath (restored by uninstall.ps1)." -ForegroundColor DarkGray
    }
    catch {
        Write-Warning "Could not save previous IP config to $backupPath : $($_.Exception.Message)"
    }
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
        [string]$ExtraArgs = "",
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
        $sc.Arguments = if ($ExtraArgs) { $ExtraArgs } else { "--app=$Url" }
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

Write-Host "=== Team 118 Cart Hub Windows 11 Provisioner ===" -ForegroundColor Green
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $DataRoot"
Write-Host "RobotIp     : $RobotIp"
Write-Host "Privileges  : $(if ($IsAdmin) { 'Administrator' } else { 'Standard User' })"
if ($DryRun) {
    Write-Host "Mode        : DRY-RUN (no system changes will be made)" -ForegroundColor Yellow
}

# 1. Directories & Default Config
$LogsDir = Join-Path $DataRoot "logs"
$CartDataDir = Join-Path $DataRoot "cart_hub"
$ConfigPath = Join-Path $DataRoot "cart-config.yaml"
$CurrentDir = Join-Path $InstallRoot "current"
$FrontendDist = Join-Path (Join-Path $CurrentDir "frontend") "cart-hub"

Invoke-Step "Create $InstallRoot, $DataRoot, $LogsDir, $CartDataDir" {
    foreach ($d in @($InstallRoot, $DataRoot, $LogsDir, $CartDataDir)) {
        if (-not (Test-Path $d)) {
            New-Item -ItemType Directory -Path $d -Force | Out-Null
        }
    }
}

if ($ForceConfig -or -not (Test-Path $ConfigPath)) {
    $teamHigh = [math]::Floor($TeamNumber / 100)
    $teamLow = $TeamNumber % 100
    $rioIp = "10.$teamHigh.$teamLow.2"
    $ll1Ip = "10.$teamHigh.$teamLow.11"
    $ll2Ip = "10.$teamHigh.$teamLow.12"
    $pairingYamlVal = if ($PairingToken) { "`"$PairingToken`"" } else { '""' }
    $defaultYaml = @"
team_number: $TeamNumber
default_event_code: $EventCode
cart_robot_ip: $RobotIp
http_host: 0.0.0.0
http_port: $HttpPort
pairing_token: $pairingYamlVal
roborio_host: $rioIp
roborio_port: 22
roborio_username: lvuser
roborio_password: ""
roborio_log_paths:
  - /U/logs
  - /media/sda1/logs
  - /home/lvuser/logs
  - /U/ctre-logs
  - /home/lvuser/ctre-logs
limelights:
  - name: limelight-front
    host: $ll1Ip
    port: 5801
  - name: limelight-back
    host: $ll2Ip
    port: 5801
fms_log_max_age_days: 3
scan_system_drives: true
enable_mdns: true
enable_adb_adapter: true
enable_ifuse_adapter: false
enable_mass_storage_adapter: true
ffmpeg_enabled: true
ffmpeg_executable: ffmpeg
data_dir: $CartDataDir
log_dir: $LogsDir
frontend_dist_dir: $FrontendDist
"@
    Invoke-Step "Write $ConfigPath" {
        [System.IO.File]::WriteAllText($ConfigPath, $defaultYaml, (New-Object System.Text.UTF8Encoding($false)))
    }
}
else {
    Write-Host "[KEEP] Preserving existing $ConfigPath (pass -ForceConfig to overwrite)" -ForegroundColor DarkGray
}

# 2. FRC Radio Compliance
if ($IsAdmin) {
    if (-not $SkipWirelessDisable) {
        Invoke-Step -Optional "Disable Wi-Fi and Bluetooth adapters & verify IPEnableRouter=0" {
            $wireless = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
                $_.Name -match "Wi-Fi|Wireless|Bluetooth" -or $_.InterfaceDescription -match "Wi-Fi|Wireless|Bluetooth|802\.11"
            }
            foreach ($adapter in $wireless) {
                if ($adapter.Status -ne "Disabled") {
                    Disable-NetAdapter -Name $adapter.Name -Confirm:$false -ErrorAction SilentlyContinue
                }
            }
            Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" -Name "IPEnableRouter" -Value 0
        }
    }
    else {
        Invoke-Step -Optional "Verify IPEnableRouter=0 (leaving Wi-Fi/BT enabled per -SkipWirelessDisable)" {
            Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" -Name "IPEnableRouter" -Value 0
        }
    }
}

# 3. Windows Firewall Rules
if (-not $SkipFirewall -and $IsAdmin) {
    Invoke-Step -Optional "Ensure Firewall rules for Cart Hub HTTP ($HttpPort) and mDNS (UDP 5353)" {
        if (-not (Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -Direction Inbound -Protocol TCP -LocalPort $HttpPort -Action Allow -Profile Private,Domain | Out-Null
        }
        if (-not (Get-NetFirewallRule -DisplayName "Team118-CartHub-mDNS" -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -DisplayName "Team118-CartHub-mDNS" -Direction Inbound -Protocol UDP -LocalPort 5353 -Action Allow -Profile Private,Domain | Out-Null
        }
    }
}

# 4. Power & USB Selective Suspend Hardening
if (-not $SkipPower -and $IsAdmin) {
    Invoke-Step -Optional "Disable sleep, hibernate, screen timeout, and USB selective suspend" {
        & powercfg /change standby-timeout-ac 0
        & powercfg /change standby-timeout-dc 0
        & powercfg /change monitor-timeout-ac 0
        & powercfg /change monitor-timeout-dc 0
        & powercfg /h off
        & powercfg /SETACVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
        & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
        & powercfg /SETACTIVE SCHEME_CURRENT
    }
}

# 5. Built-in Windows OpenSSH Server
if (-not $SkipSsh -and $IsAdmin) {
    # Add-WindowsCapability pulls the OpenSSH Feature-on-Demand from Windows Update, so this
    # legitimately fails on an offline cart PC (0x80240438). It must not abort provisioning.
    Invoke-Step -Optional "Enable Windows OpenSSH Server (sshd)" {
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

# 6. Kiosk Browser Launcher
$KioskLauncher = Join-Path $InstallRoot "launch-kiosk.ps1"
$CartUrl = "http://127.0.0.1:$HttpPort"
$KioskScriptBody = @"
`$ErrorActionPreference = "SilentlyContinue"
`$edge = "`${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
if (-not (Test-Path `$edge)) { `$edge = "`${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe" }
`$chrome = "`${env:ProgramFiles}\Google\Chrome\Application\chrome.exe"
`$browser = if (Test-Path `$edge) { `$edge } elseif (Test-Path `$chrome) { `$chrome } else { `$null }
if (`$null -eq `$browser) { throw "No Edge or Chrome binary found for kiosk mode." }
for (`$i = 0; `$i -lt 25; `$i++) {
    try {
        `$r = Invoke-WebRequest -Uri "$CartUrl/api/health" -UseBasicParsing -TimeoutSec 2
        if (`$r.StatusCode -eq 200) { break }
    } catch {}
    Start-Sleep -Seconds 1
}
& `$browser --kiosk "$CartUrl" --noerrdialogs --disable-infobars --disable-pinch --overscroll-history-navigation=0
"@

Invoke-Step "Write $KioskLauncher" {
    [System.IO.File]::WriteAllText($KioskLauncher, $KioskScriptBody, (New-Object System.Text.UTF8Encoding($false)))
}

if (-not $SkipKiosk) {
    Invoke-Step "Register kiosk auto-launch task (Team118-CartKiosk)" {
        $kioskAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$KioskLauncher`""
        $kioskTrigger = New-ScheduledTaskTrigger -AtLogOn
        Register-ScheduledTask -TaskName "Team118-CartKiosk" -Action $kioskAction -Trigger $kioskTrigger -Force | Out-Null
    }
}

Write-Host "`nChecking Cart external tools:"
foreach ($tool in @("ffmpeg", "adb")) {
    $found = Get-Command $tool -ErrorAction SilentlyContinue
    if ($null -ne $found) {
        Write-Host "  [OK] $tool -> $($found.Source)" -ForegroundColor Green
    }
    else {
        $hint = if ($tool -eq "ffmpeg") { "winget install Gyan.FFmpeg (needed for Limelight .mp4 conversion)" } else { "optional (only needed for Android media tablet USB offload)" }
        Write-Warning "  [MISSING] $tool not found on PATH. $hint"
    }
}

# 7. Service Registration
$CurrentBin = Join-Path $CurrentDir "bin"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path (Join-Path $CurrentDir "deploy") "winsw\Team118-CartHub.xml"

if (-not $SkipServiceRegistration) {
    Invoke-Step "Register Team118-CartHub service (WinSW or Scheduled Task)" {
        if ($IsAdmin -and (Test-Path $WinSwExe) -and (Test-Path $WinSwXmlSrc)) {
            $svcExe = Join-Path $InstallRoot "Team118-CartHub.exe"
            $svcXml = Join-Path $InstallRoot "Team118-CartHub.xml"
            $existingSvc = Get-Service -Name "Team118-CartHub" -ErrorAction SilentlyContinue
            if ($null -ne $existingSvc -and $existingSvc.Status -ne "Stopped") {
                Stop-Service -Name "Team118-CartHub" -Force -ErrorAction SilentlyContinue
                Start-Sleep -Seconds 2
            }
            Copy-Item -Path $WinSwExe -Destination $svcExe -Force
            $xmlBody = Get-Content -Path $WinSwXmlSrc -Raw
            $xmlBody = $xmlBody.Replace("C:\Team118", $InstallRoot).Replace("C:\ProgramData\Team118", $DataRoot)
            [System.IO.File]::WriteAllText($svcXml, $xmlBody, (New-Object System.Text.UTF8Encoding($false)))
            if ($null -eq $existingSvc) {
                & $svcExe install | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "WinSW install failed for Team118-CartHub" }
            }
            Unregister-ScheduledTask -TaskName "Team118-CartHub" -Confirm:$false -ErrorAction SilentlyContinue
        }
        else {
            $pyW = Join-Path (Join-Path $CurrentDir "venv") "Scripts\pythonw.exe"
            $pyExe = if (Test-Path $pyW) { $pyW } else { Join-Path (Join-Path $CurrentDir "venv") "Scripts\python.exe" }
            $action = New-ScheduledTaskAction -Execute $pyExe -Argument "-m cart_hub.app --config `"$ConfigPath`"" -WorkingDirectory $CurrentDir
            $trigger = if ($IsAdmin) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn }
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
            Register-ScheduledTask -TaskName "Team118-CartHub" -Action $action -Trigger $trigger -Settings $settings -Description "Team 118 Robot Cart Hub Daemon" -Force | Out-Null
        }
    }
}

# 8. Desktop & Start Menu Shortcuts
$DeployDir = Join-Path $CurrentDir "deploy"
if ($CreateDesktopShortcuts) {
    Invoke-Step "Create Desktop shortcuts (Cart Hub UI & Kiosk Launcher)" {
        $Desktop = [Environment]::GetFolderPath("Desktop")
        New-AppUrlShortcut -Directory $Desktop -Name "Team 118 Cart Hub" -Url $CartUrl -Description "Open Team 118 Cart Hub UI"
        New-PowerShellShortcut -Directory $Desktop -Name "Team 118 Cart Kiosk (Fullscreen)" -ScriptPath $KioskLauncher -Description "Launch Team 118 Cart Hub in fullscreen kiosk mode"
    }
}

if ($CreateStartMenuShortcuts) {
    Invoke-Step "Create Start Menu shortcuts (Team 118 MARS)" {
        $StartPrograms = [Environment]::GetFolderPath("Programs")
        $MenuDir = Join-Path $StartPrograms "Team 118 MARS"
        New-AppUrlShortcut -Directory $MenuDir -Name "Cart Hub UI" -Url $CartUrl -Description "Open Team 118 MARS Cart Hub UI"
        New-PowerShellShortcut -Directory $MenuDir -Name "Launch Cart Kiosk (Fullscreen)" -ScriptPath $KioskLauncher -Description "Launch fullscreen Cart Hub touchscreen kiosk"

        $updateScript = Join-Path $DeployDir "update.ps1"
        if (Test-Path $updateScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Update to Latest Release" -ScriptPath $updateScript -Arguments "-Role Cart -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Download and install the latest Team 118 release from GitHub"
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
            $sc.Arguments = "-NoExit -NoProfile -ExecutionPolicy Bypass -File `"$verifyScript`" -Role Cart -Port $HttpPort -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`""
            $sc.Description = "Run Team 118 Cart Hub health verification"
            $sc.Save()
        }
        $uninstallScript = Join-Path $DeployDir "uninstall.ps1"
        if (Test-Path $uninstallScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Uninstall Team 118 MARS" -ScriptPath $uninstallScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Uninstall Team 118 MARS services and shortcuts"
        }
    }
}

# 9. NIC Configuration (Isolated Robot LAN with NO gateway + optional Pit DHCP).
# Runs LAST on purpose: assigning a static 10.x address with no gateway removes internet access
# from that adapter, which would otherwise break the Windows Update / winget steps above.
if ($RobotNicName) {
    if ($IsAdmin) {
        Invoke-Step -Optional "Configure Robot NIC '$RobotNicName' static $RobotIp/24 (no gateway)" {
            $hadDefaultRoute = @(Get-NetRoute -InterfaceAlias $RobotNicName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue).Count -gt 0
            Write-NetworkBackup -AdapterName $RobotNicName -StaticIp $RobotIp
            & netsh interface ipv4 set address name="$RobotNicName" source=static address=$RobotIp mask=255.255.255.0 gateway=none | Out-Null
            if ($LASTEXITCODE -ne 0) {
                Get-NetIPAddress -InterfaceAlias $RobotNicName -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
                Get-NetRoute -InterfaceAlias $RobotNicName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
                Set-NetIPInterface -InterfaceAlias $RobotNicName -Dhcp Disabled | Out-Null
                New-NetIPAddress -InterfaceAlias $RobotNicName -IPAddress $RobotIp -PrefixLength 24 | Out-Null
            }
            Set-NetConnectionProfile -InterfaceAlias $RobotNicName -NetworkCategory Private -ErrorAction SilentlyContinue
            if ($hadDefaultRoute) {
                Write-Warning "'$RobotNicName' was this PC's internet adapter; it is now isolated on the robot LAN."
                Write-Host "       Undo: netsh interface ipv4 set address name=`"$RobotNicName`" source=dhcp" -ForegroundColor Yellow
                Write-Host "       Or run: .\uninstall.ps1 -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -ForegroundColor Yellow
            }
        }
    }
    else {
        Write-Warning "Skipping NIC configuration for '$RobotNicName' (requires Administrator privileges)."
    }
}

if ($PitNicName -and $IsAdmin) {
    Invoke-Step -Optional "Configure Pit NIC '$PitNicName' as DHCP (Private profile)" {
        Get-NetIPAddress -InterfaceAlias $PitNicName -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        Set-NetIPInterface -InterfaceAlias $PitNicName -Dhcp Enabled | Out-Null
        Set-NetConnectionProfile -InterfaceAlias $PitNicName -NetworkCategory Private -ErrorAction SilentlyContinue
    }
}

if ($script:OptionalFailures.Count -gt 0) {
    Write-Host "`nCart Hub provisioning finished with $($script:OptionalFailures.Count) optional step(s) skipped:" -ForegroundColor Yellow
    foreach ($f in $script:OptionalFailures) { Write-Host "  - $f" -ForegroundColor Yellow }
    Write-Host "The Cart Hub service and shortcuts were still installed. Fix the items above and re-run the wizard." -ForegroundColor DarkGray
    exit 1
}

Write-Host "`nCart Hub provisioning finished." -ForegroundColor Green
