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
    [string]$RobotIp = "",
    [int]$HttpPort = 8080,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    # Absolute ffmpeg.exe path resolved by the wizard (the service runs as LocalSystem and
    # cannot see the installer's user PATH). Empty means "rely on PATH".
    [string]$FFmpegExe = "",
    # Directory holding adb.exe + its DLLs; there is no config key for adb, so it is appended
    # to the machine PATH (which the service does see).
    [string]$AdbDir = "",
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
    # Replace the adapter's IP settings instead of adding the 10.TE.AM.x address as an alias.
    [switch]$ReplaceAddress,
    # Only the install/reconfigure path wants a warning when no NIC was chosen; the update
    # fast path leaves the machine's networking alone and must stay quiet.
    [switch]$WarnMissingNic,
    [string]$ConfigOverridesJson = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if (-not $RobotIp) {
    $RobotIp = "10.$([math]::Floor($TeamNumber / 100)).$($TeamNumber % 100).250"
}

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
    if (Test-Path $backupPath) {
        try {
            $existing = Get-Content -Path $backupPath -Raw | ConvertFrom-Json
            if ($null -ne $existing -and [string]$existing.adapter -eq $AdapterName) { return }
        }
        catch {}
    }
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

# Auto-resolve ffmpeg.exe and adb directory from standardized install paths so direct
# provisioner runs and install.ps1 -UpdateOnly find them under LocalSystem.
if (-not $FFmpegExe) {
    foreach ($ffProbe in @(
        (Join-Path $InstallRoot "current\bin\ffmpeg.exe"),
        (Join-Path $DataRoot "bin\ffmpeg.exe")
    )) {
        if (Test-Path $ffProbe) {
            $FFmpegExe = $ffProbe
            break
        }
    }
}
if (-not $AdbDir) {
    foreach ($adbDirProbe in @(
        (Join-Path $InstallRoot "current\bin"),
        (Join-Path $DataRoot "bin"),
        (Join-Path $DataRoot "platform-tools")
    )) {
        if (Test-Path (Join-Path $adbDirProbe "adb.exe")) {
            $AdbDir = $adbDirProbe
            break
        }
    }
}

if ($PairingToken -and ($PairingToken -match '[\x00-\x1f\x7f]')) {
    throw "PairingToken contains invalid control characters."
}
$pairingYamlVal = if ($PairingToken) { "`"$($PairingToken -replace '\\', '\\' -replace '"', '\"')`"" } else { '""' }

if ($ForceConfig -or -not (Test-Path $ConfigPath)) {
    $teamHigh = [math]::Floor($TeamNumber / 100)
    $teamLow = $TeamNumber % 100
    $rioIp = "10.$teamHigh.$teamLow.2"
    $ll1Ip = "10.$teamHigh.$teamLow.11"
    $ll2Ip = "10.$teamHigh.$teamLow.12"
    $ffmpegExeVal = if ($FFmpegExe) { $FFmpegExe } else { "ffmpeg" }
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
  - /media/sda1/ctre-logs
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
ffmpeg_executable: $ffmpegExeVal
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
    # Still point the kept config at the binary the wizard resolved, otherwise the service
    # keeps looking for a bare "ffmpeg" that is not on the LocalSystem PATH.
    if ($FFmpegExe) {
        Invoke-Step "Update ffmpeg_executable in $ConfigPath" {
            $cfgText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
            if ($cfgText -match '(?m)^ffmpeg_executable\s*:') {
                $patched = [regex]::Replace($cfgText, '(?m)^ffmpeg_executable\s*:.*$', { param($m) "ffmpeg_executable: $FFmpegExe" })
            }
            else {
                $patched = $cfgText.TrimEnd() + "`nffmpeg_executable: $FFmpegExe`n"
            }
            [System.IO.File]::WriteAllText($ConfigPath, $patched, (New-Object System.Text.UTF8Encoding($false)))
        }
    }
    if ($PairingToken) {
        Invoke-Step "Update pairing_token in $ConfigPath" {
            $cfgText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
            if ($cfgText -match '(?m)^pairing_token\s*:') {
                $patched = [regex]::Replace($cfgText, '(?m)^pairing_token\s*:.*$', { param($m) "pairing_token: $pairingYamlVal" })
            }
            else {
                $patched = $cfgText.TrimEnd() + "`npairing_token: $pairingYamlVal`n"
            }
            [System.IO.File]::WriteAllText($ConfigPath, $patched, (New-Object System.Text.UTF8Encoding($false)))
        }
    }
}

if ($ConfigOverridesJson -and (Test-Path $ConfigOverridesJson)) {
    Invoke-Step "Apply Pit-prepped Cart config overrides from $ConfigOverridesJson" {
        $overrides = ([System.IO.File]::ReadAllText($ConfigOverridesJson, [System.Text.Encoding]::UTF8)).TrimStart([char]0xFEFF) | ConvertFrom-Json
        $cfgText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
        foreach ($prop in $overrides.PSObject.Properties) {
            $k = $prop.Name
            if ($k -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') {
                throw "Invalid config override key '$k'."
            }
            $v = $prop.Value
            if ($v -is [bool]) { $yamlVal = if ($v) { "true" } else { "false" } }
            elseif ($v -is [int] -or $v -is [long] -or $v -is [double]) { $yamlVal = "$v" }
            else {
                $s = [string]$v
                if ($s -match '[\x00-\x1f\x7f]') {
                    throw "Config override '$k' contains invalid control characters."
                }
                $yamlVal = "`"$($s -replace '\\', '\\' -replace '"', '\"')`""
            }
            $pat = "(?m)^" + [regex]::Escape($k) + "\s*:.*$"
            if ($cfgText -match $pat) {
                $cfgText = [regex]::Replace($cfgText, $pat, { param($m) "${k}: $yamlVal" })
            }
            else {
                $cfgText = $cfgText.TrimEnd() + "`n${k}: $yamlVal`n"
            }
        }
        [System.IO.File]::WriteAllText($ConfigPath, $cfgText, (New-Object System.Text.UTF8Encoding($false)))
    }
}

# adb has no config key (cart-hub probes it with shutil.which), so it has to be on the
# machine PATH for the LocalSystem service to find it. adb.exe also needs the two
# AdbWinApi*.dll files, hence a directory rather than a single exe.
if ($AdbDir -and (Test-Path (Join-Path $AdbDir "adb.exe"))) {
    if ($IsAdmin) {
        $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
        if ($machinePath -and $machinePath -notlike "*$AdbDir*") {
            Invoke-Step -Optional "Add $AdbDir to the machine PATH (adb for the Android media tablet)" {
                [Environment]::SetEnvironmentVariable("Path", ($machinePath.TrimEnd(";") + ";" + $AdbDir), "Machine")
            }
        }
    }
    else {
        Write-Host "[SKIP] Adding $AdbDir to the machine PATH requires Administrator privileges." -ForegroundColor DarkGray
    }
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
        # Plugging the cart into a different LAN makes Windows create a NEW network profile,
        # which it classifies as Public by default - and a Private,Domain-only rule silently
        # stops matching, so the Pit can neither connect to :8080 nor discover the cart.
        # These rules therefore match every profile. When the adapter is known they are also
        # bound to it, so they do not widen exposure on any other interface.
        $nicAliases = @($RobotNicName, $PitNicName | Where-Object { $_ } | Select-Object -Unique)
        foreach ($spec in @(
            @{ Name = "Team118-CartHub-HTTP"; Protocol = "TCP"; Port = $HttpPort },
            @{ Name = "Team118-CartHub-mDNS"; Protocol = "UDP"; Port = 5353 }
        )) {
            $existing = @(Get-NetFirewallRule -DisplayName $spec.Name -ErrorAction SilentlyContinue)
            if ($nicAliases.Count -eq 0 -and ($existing | Where-Object { [string]$_.Profile -match "Any" })) {
                # Never downgrade an existing -Profile Any rule back to Private,Domain when NIC alias is omitted on reconfigure.
                continue
            }
            $ruleArgs = @{
                DisplayName = $spec.Name
                Direction   = "Inbound"
                Protocol    = $spec.Protocol
                LocalPort   = $spec.Port
                Action      = "Allow"
                Profile     = if ($nicAliases.Count -gt 0) { @("Any") } else { @("Private", "Domain") }
            }
            if ($nicAliases.Count -gt 0) { $ruleArgs["InterfaceAlias"] = [string[]]$nicAliases }
            # Recreate so an existing Private,Domain-only rule is upgraded rather than kept.
            $existing | Remove-NetFirewallRule -ErrorAction SilentlyContinue
            New-NetFirewallRule @ruleArgs | Out-Null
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
$EnableKioskScript = Join-Path (Join-Path $CurrentDir "deploy") "enable-cart-kiosk.ps1"
if (-not (Test-Path $EnableKioskScript)) {
    $EnableKioskScript = Join-Path $PSScriptRoot "enable-cart-kiosk.ps1"
}

Invoke-Step "Write $KioskLauncher" {
    & $EnableKioskScript -WriteLauncherOnly -InstallRoot $InstallRoot -Port $HttpPort
    if (-not (Test-Path $KioskLauncher)) {
        throw "enable-cart-kiosk.ps1 -WriteLauncherOnly did not create $KioskLauncher"
    }
}

# A cart that boots into a kiosk shell (deploy/enable-cart-kiosk.ps1) already runs the launcher
# as its shell; registering the at-logon task too would open a second browser window.
$KioskShellActive = $false
try {
    $shellValue = (Get-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Winlogon" -Name "Shell" -ErrorAction Stop).Shell
    if ($shellValue -and $shellValue -match "launch-kiosk\.ps1") { $KioskShellActive = $true }
}
catch { $KioskShellActive = $false }

if (-not $SkipKiosk -and $KioskShellActive) {
    Write-Host "[SKIP]    Team118-CartKiosk task: this account's shell already is the kiosk launcher" -ForegroundColor DarkGray
}
elseif (-not $SkipKiosk) {
    Invoke-Step "Register kiosk auto-launch task (Team118-CartKiosk)" {
        $kioskAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$KioskLauncher`""
        $kioskTrigger = New-ScheduledTaskTrigger -AtLogOn
        # The default 3-day execution limit would close a cart left running over a weekend.
        $kioskSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName "Team118-CartKiosk" -Action $kioskAction -Trigger $kioskTrigger -Settings $kioskSettings -Force | Out-Null
    }
}

Write-Host "`nChecking Cart external tools:"
# Report the binary the service will actually run: when the wizard resolved an absolute path
# (because the LocalSystem service cannot see a user's PATH) a bare Get-Command would lie.
foreach ($tool in @("ffmpeg", "adb")) {
    $probe = $tool
    if ($tool -eq "ffmpeg" -and $FFmpegExe) { $probe = $FFmpegExe }
    elseif ($tool -eq "adb" -and $AdbDir) { $probe = Join-Path $AdbDir "adb.exe" }
    $found = Get-Command $probe -ErrorAction SilentlyContinue
    if ($null -ne $found) {
        Write-Host "  [OK] $tool -> $($found.Source)" -ForegroundColor Green
    }
    else {
        $hint = if ($tool -eq "ffmpeg") { "REQUIRED for Limelight .mp4 conversion: winget install Gyan.FFmpeg, or copy ffmpeg.exe to C:\ProgramData\Team118\bin" } else { "optional (only needed for Android media tablet USB offload)" }
        Write-Warning "  [MISSING] $tool not found. $hint"
    }
}

# 7. Service Registration
$CurrentBin = Join-Path $CurrentDir "bin"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path (Join-Path $CurrentDir "deploy") "winsw\Team118-CartHub.xml"

if (-not $SkipServiceRegistration) {
    # Falls back to a Scheduled Task only when WinSW is unavailable (non-admin install).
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
            $xmlBody = [System.IO.File]::ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)
            $xmlBody = $xmlBody.Replace("C:\Team118", $InstallRoot).Replace("C:\ProgramData\Team118", $DataRoot)
            # adb lives in a directory that is not on the machine PATH yet in this session, and
            # a service started by the SCM keeps the environment the SCM cached at boot. WinSW
            # builds its child environment from this <env> block, so putting the directory here
            # makes adb visible to the service on its next restart - no reboot required.
            if ($AdbDir) {
                $pathMatch = [regex]::Match($xmlBody, '<env name="PATH" value="([^"]*)')
                if ($pathMatch.Success -and $pathMatch.Groups[1].Value -notlike "*$AdbDir*") {
                    $insertAt = $pathMatch.Groups[1].Index
                    $xmlBody = $xmlBody.Substring(0, $insertAt) + $AdbDir + ";" + $xmlBody.Substring($insertAt)
                }
            }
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
            $taskPathPrefix = if ($AdbDir -and ($AdbDir -ne $CurrentBin)) { "$AdbDir;$CurrentBin" } else { $CurrentBin }
            $wrapperPath = Join-Path $InstallRoot "run-carthub.ps1"
            $wrapperBody = @"
`$env:PYTHONUNBUFFERED = "1"
`$env:PATH = "$taskPathPrefix;" + `$env:PATH
& "$pyExe" -m cart_hub.app --config "$ConfigPath"
exit `$LASTEXITCODE
"@
            [System.IO.File]::WriteAllText($wrapperPath, $wrapperBody, (New-Object System.Text.UTF8Encoding($false)))
            $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wrapperPath`"" -WorkingDirectory $CurrentDir
            $trigger = if ($IsAdmin) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn }
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
            $taskParams = @{
                TaskName    = "Team118-CartHub"
                Action      = $action
                Trigger     = $trigger
                Settings    = $settings
                Description = "Team 118 Robot Cart Hub Daemon"
                Force       = $true
            }
            if ($IsAdmin) {
                $taskParams["Principal"] = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
            }
            Register-ScheduledTask @taskParams | Out-Null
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
        $kioskBootScript = Join-Path $DeployDir "enable-cart-kiosk.ps1"
        if (Test-Path $kioskBootScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Configure Cart Kiosk" -ScriptPath $kioskBootScript -Arguments "-InstallRoot `"$InstallRoot`" -Port $HttpPort" -Description "Configure full touchscreen kiosk boot (auto sign-in & hide taskbar)"
        }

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

# 9. NIC Configuration (Robot LAN with NO gateway + optional Pit DHCP).
# Runs LAST on purpose: changing an adapter's address can remove internet access, which would
# otherwise break the Windows Update / winget steps above. Set-TeamLanAddress (deploy/lan-address.ps1)
# owns the policy: add 10.TE.AM.x without losing the DHCP gateway/DNS, verify the internet, and
# roll back rather than leave this cart isolated. On Windows builds that cannot hold DHCP and a
# secondary address together it pins the current LAN lease as static so both still work.
if ($RobotNicName) {
    if ($IsAdmin) {
        $LanHelper = Join-Path $DeployDir "lan-address.ps1"
        if (-not (Test-Path $LanHelper)) { $LanHelper = Join-Path $PSScriptRoot "lan-address.ps1" }
        if (-not (Test-Path $LanHelper)) { throw "lan-address.ps1 not found next to $PSCommandPath" }
        . $LanHelper

        Invoke-Step -Optional "Configure Robot NIC '$RobotNicName' to $RobotIp/24 (keeping internet access)" {
            $hadDefaultRoute = @(Get-NetRoute -InterfaceAlias $RobotNicName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue).Count -gt 0
            Write-NetworkBackup -AdapterName $RobotNicName -StaticIp $RobotIp
            $backup = $null
            $backupPath = Join-Path $DataRoot "network-backup.json"
            if (Test-Path $backupPath) { try { $backup = Get-Content -Path $backupPath -Raw | ConvertFrom-Json } catch { $backup = $null } }

            $statePath = Join-Path $DataRoot "network-state.json"
            $lan = Set-TeamLanAddress -AdapterName $RobotNicName -TeamIp $RobotIp -PrefixLength 24 -Backup $backup -StatePath $statePath -ReplaceAddress:$ReplaceAddress
            Write-TeamLanState -Path $statePath -Result $lan
            Set-NetConnectionProfile -InterfaceAlias $RobotNicName -NetworkCategory Private -ErrorAction SilentlyContinue

            switch ($lan.Mode) {
                "already" { Write-Host "       $($lan.Detail)." -ForegroundColor DarkGray }
                "alias"   { Write-Host "       $($lan.Detail)." -ForegroundColor Green }
                "repaired" { Write-Host "       $($lan.Detail)." -ForegroundColor Green }
                "team-only" {
                    Write-Host "       $($lan.Detail)." -ForegroundColor DarkGray
                }
                "pinned"  {
                    Write-Host "       $($lan.Detail)." -ForegroundColor Yellow
                    Write-Host "       DHCP is now off on '$RobotNicName': $($lan.LanIp) is static. Reserve that address" -ForegroundColor Yellow
                    Write-Host "       for this cart in the lab/router DHCP server so it can never be handed to another device." -ForegroundColor Yellow
                }
                "replaced" {
                    Write-Warning "'$RobotNicName' now has only $RobotIp/24: this cart has no internet until you restore it."
                    Write-Host "       Undo: netsh interface ipv4 set address name=`"$RobotNicName`" source=dhcp" -ForegroundColor Yellow
                }
                default {
                    # 'rolled-back' and 'failed' reach here on purpose: the internet must never
                    # be left broken, so this optional step fails loudly instead of passing.
                    if ($hadDefaultRoute) {
                        Write-Warning "'$RobotNicName' no longer carries this cart's default route: $($lan.Detail)"
                    }
                    throw "Robot LAN addressing failed ($($lan.Mode)): $($lan.Detail)"
                }
            }
        }
    }
    else {
        Write-Warning "Skipping NIC configuration for '$RobotNicName' (requires Administrator privileges)."
    }
}
elseif ($WarnMissingNic) {
    Write-Warning "Robot LAN address NOT configured: this cart has no $RobotIp/24 address, so the roboRIO (10.TE.AM.2), radio and Limelights are unreachable."
    Write-Host "       Add it now (keeps internet) by re-running the wizard and picking the adapter, or from deploy/lan-address.ps1:" -ForegroundColor Yellow
    Write-Host "         Set-TeamLanAddress -AdapterName '<adapter name>' -TeamIp $RobotIp" -ForegroundColor Yellow
}

# Optional second NIC used as the Pit/lab uplink on a dual-homed cart: it must end up on DHCP
# so internet comes back after a re-plug. Enabling DHCP alone does not re-acquire a lease, so
# renew explicitly instead of leaving the adapter addressless.
if ($PitNicName -and $IsAdmin) {
    Invoke-Step -Optional "Configure Pit NIC '$PitNicName' as DHCP (Private profile)" {
        $LanHelper = Join-Path $DeployDir "lan-address.ps1"
        if (-not (Test-Path $LanHelper)) { $LanHelper = Join-Path $PSScriptRoot "lan-address.ps1" }
        if (Test-Path $LanHelper) {
            . $LanHelper
            $pitSnap = Reset-AdapterToDhcp -AdapterName $PitNicName
            $lease = if ($pitSnap.LanIp) { $pitSnap.LanIp } else { "no address yet" }
            Write-Host "       '$PitNicName' lease: $lease" -ForegroundColor DarkGray
        }
        else {
            Set-NetIPInterface -InterfaceAlias $PitNicName -Dhcp Enabled | Out-Null
            & ipconfig /renew $PitNicName | Out-Null
        }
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
