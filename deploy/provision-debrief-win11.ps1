<#
.SYNOPSIS
Idempotently provisions a Windows 11 Flight Crew Debrief Laptop (ThinkPad X12 Gen 1)
for Team 118 MARS (`debrief-agent`).
Configures headless WinSW background sync, loopback Video Browser, power/sleep/lid rules
(AC never sleep/screen off; DC 15-minute screen timeout + never sleep), hibernation off,
Quick Access match archive pin, and wired Cart USB-C Ethernet static IP (leaving Wi-Fi
toggleable for internet updates). Windows PowerShell 5.1 compatible.
#>
param(
    [int]$TeamNumber = 118,
    [ValidateRange(1, 9)]
    [int]$UnitNumber = 1,
    [string]$DebriefIp = "",
    [string]$CartUrl = "",
    [string]$ArchiveRoot = "C:\FRC_DebriefData",
    [int]$BatteryScreenTimeoutMin = 15,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [int]$PlayerPort = 8095,
    [string]$DebriefNicName = "",
    [string]$PairingToken = "",
    [switch]$ReplaceAddress,
    [switch]$ForceConfig,
    [switch]$SkipPower,
    [switch]$SkipServiceRegistration,
    [switch]$SkipBrowserAutoLaunch,
    [switch]$WarnMissingNic,
    [string]$ConfigOverridesJson = "",
    [bool]$CreateDesktopShortcuts = $true,
    [bool]$CreateStartMenuShortcuts = $true,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$teamHigh = [math]::Floor($TeamNumber / 100)
$teamLow = $TeamNumber % 100
$teamSubnet = "10.$teamHigh.$teamLow"
if (-not $DebriefIp) {
    $DebriefIp = "$teamSubnet.$(244 + $UnitNumber)"
}
if (-not $CartUrl) {
    $CartUrl = "http://$teamSubnet.250:8080"
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

$IsAdmin = Test-IsAdmin
$script:OptionalFailures = @()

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
    try {
        & $Action
    }
    catch {
        $msg = $_.Exception.Message
        Write-Warning "[WARN] $Label failed: $msg"
        $script:OptionalFailures += "$Label ($msg)"
    }
}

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
    }
    catch {}
}

function Find-ChromiumBrowser {
    $candidates = @(
        "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "${env:LOCALAPPDATA}\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe",
        "${env:LOCALAPPDATA}\Microsoft\Edge\Application\msedge.exe"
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
        $localApp = [Environment]::GetFolderPath("LocalApplicationData")
        $profileDir = if ($localApp) { Join-Path $localApp "Team118\DebriefBrowser" } else { "" }
        $appArgs = "--app=$Url --start-fullscreen --no-first-run --no-default-browser-check --noerrdialogs --disable-infobars --disable-session-crashed-bubble"
        if ($profileDir) { $appArgs = "$appArgs --user-data-dir=`"$profileDir`"" }
        $sc.TargetPath = $browser
        $sc.Arguments = $appArgs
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

Write-Host "=== Team 118 Debrief Laptop Windows 11 Provisioner ===" -ForegroundColor Green
Write-Host "Unit        : Debrief $UnitNumber ($DebriefIp)"
Write-Host "ArchiveRoot : $ArchiveRoot"
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $DataRoot"
Write-Host "Privileges  : $(if ($IsAdmin) { 'Administrator' } else { 'Standard User' })"

$LogsDir = Join-Path $DataRoot "logs"
$DebriefDataDir = Join-Path $DataRoot "debrief_agent"
$ConfigPath = Join-Path $DataRoot "debrief-config.yaml"
$PlayerDist = Join-Path (Join-Path (Join-Path $InstallRoot "current") "frontend") "debrief-agent"

Invoke-Step "Create $InstallRoot, $DataRoot, $LogsDir, $DebriefDataDir, $ArchiveRoot" {
    foreach ($d in @($InstallRoot, $DataRoot, $LogsDir, $DebriefDataDir, $ArchiveRoot)) {
        if (-not (Test-Path $d)) {
            New-Item -ItemType Directory -Path $d -Force | Out-Null
        }
    }
}

if ($PairingToken -and ($PairingToken -match '[\x00-\x1f\x7f]')) {
    throw "PairingToken contains invalid control characters."
}
$pairingYamlVal = if ($PairingToken) { "`"$($PairingToken -replace '\\', '\\' -replace '"', '\"')`"" } else { '""' }

if ($ForceConfig -or -not (Test-Path $ConfigPath)) {
    $defaultYaml = @"
team_number: $TeamNumber
unit_number: $UnitNumber
device_id: "debrief-$UnitNumber"
label: "Debrief $UnitNumber"
cart_url: "$CartUrl"
pairing_token: $pairingYamlVal
debrief_ip: "$DebriefIp"
archive_root: "$($ArchiveRoot -replace '\\', '\\')"
data_dir: "$($DebriefDataDir -replace '\\', '\\')"
log_dir: "$($LogsDir -replace '\\', '\\')"
install_root: "$($InstallRoot -replace '\\', '\\')"
player_host: "127.0.0.1"
player_port: $PlayerPort
player_dist_dir: "$($PlayerDist -replace '\\', '\\')"
poll_interval_seconds: 2.0
include_test_runs: false
min_free_gb: 20.0
max_retained_events: 0
auto_open_on_disconnect: true
min_dock_seconds_for_auto_open: 3.0
disconnect_probe_threshold: 2
auto_open_cooldown_seconds: 15.0
auto_configure_usb_nic: true
browser_executable: null
"@
    Invoke-Step "Write $ConfigPath" {
        [System.IO.File]::WriteAllText($ConfigPath, $defaultYaml, (New-Object System.Text.UTF8Encoding($false)))
    }
}
else {
    Write-Host "[KEEP] Preserving existing $ConfigPath (pass -ForceConfig to overwrite)" -ForegroundColor DarkGray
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
    Invoke-Step "Apply config overrides from $ConfigOverridesJson" {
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

# ThinkPad X12 Gen 1 power policy:
# - Plugged in (AC): never sleep, never hibernate, never turn off screen
# - Battery (DC): never sleep/hibernate; turn screen off after 15 minutes (BatteryScreenTimeoutMin)
# - Lid close: Do Nothing (AC/DC) so folding cover in Cart dock never drops USB-C GbE sync
# - Hibernation OFF (reclaims ~6-13 GB SSD for extra match video retention)
if (-not $SkipPower) {
    if ($IsAdmin) {
        Invoke-Step -Optional "Configure ThinkPad power, sleep, hibernate-off, lid-close, and USB suspend" {
            & powercfg /change standby-timeout-ac 0
            & powercfg /change standby-timeout-dc 0
            & powercfg /change monitor-timeout-ac 0
            & powercfg /change monitor-timeout-dc $BatteryScreenTimeoutMin
            & powercfg /change hibernate-timeout-ac 0
            & powercfg /change hibernate-timeout-dc 0
            & powercfg /h off
            # SUB_BUTTONS (4f971e89...) / LIDACTION (5ca83367...) = 0 (Do nothing) on AC & DC
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT 4f971e89-eebd-4455-a8de-9e59040e7347 5ca83367-6e45-459f-a27b-476b1d01c936 0
            & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 4f971e89-eebd-4455-a8de-9e59040e7347 5ca83367-6e45-459f-a27b-476b1d01c936 0
            # SUB_USB (2a737441...) / USBSELECTIVESUSPEND (48e6b7a6...) = 0 (Disabled) on AC & DC
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
            & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
            & powercfg /SETACTIVE SCHEME_CURRENT

            # Prevent Windows from sleeping the wired USB Ethernet dongle while docked
            Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object {
                $_.Name -notmatch "Wi-Fi|Wireless|Bluetooth|Virtual" -and
                $_.InterfaceDescription -notmatch "Wi-Fi|Wireless|Bluetooth|802\.11"
            } | ForEach-Object {
                Set-NetAdapterPowerManagement -Name $_.Name -DeviceSleepOnDisconnect Disabled -ErrorAction SilentlyContinue
            }
        }
    }
    else {
        Write-Host "[SKIP] Power plan configuration requires Administrator privileges." -ForegroundColor DarkGray
    }
}

if ($IsAdmin) {
    Invoke-Step -Optional "Apply debrief laptop OS hardening (IPEnableRouter=0, no auto-reboot, Chrome/Edge clean launch)" {
        Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" -Name "IPEnableRouter" -Value 0
        $wuKey = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"
        if (-not (Test-Path $wuKey)) { New-Item -Path $wuKey -Force | Out-Null }
        Set-ItemProperty -Path $wuKey -Name "NoAutoRebootWithLoggedOnUsers" -Type DWord -Value 1
        $edgeKey = "HKLM:\SOFTWARE\Policies\Microsoft\Edge"
        if (-not (Test-Path $edgeKey)) { New-Item -Path $edgeKey -Force | Out-Null }
        Set-ItemProperty -Path $edgeKey -Name "HideFirstRunExperience" -Type DWord -Value 1
        $chromeKey = "HKLM:\SOFTWARE\Policies\Google\Chrome"
        if (-not (Test-Path $chromeKey)) { New-Item -Path $chromeKey -Force | Out-Null }
        Set-ItemProperty -Path $chromeKey -Name "PromotionsEnabled" -Type DWord -Value 0
        Set-ItemProperty -Path $chromeKey -Name "MetricsReportingEnabled" -Type DWord -Value 0
        Set-ItemProperty -Path $chromeKey -Name "RestoreOnStartup" -Type DWord -Value 5
    }

    # Truly best-effort: Tamper Protection, GPO, or 3rd-party AV may block Add-MpPreference;
    # warn instead of adding to $script:OptionalFailures (which would exit 1).
    if (-not $DryRun -and (Get-Command Add-MpPreference -ErrorAction SilentlyContinue)) {
        try {
            Write-Host "[APPLY] Add Windows Defender exclusions for faster cold-boot startup (best-effort)" -ForegroundColor Cyan
            Add-MpPreference -ExclusionPath $InstallRoot, $DataRoot, $ArchiveRoot -ErrorAction Stop
        }
        catch {
            Write-Warning "[SKIP] Could not add Windows Defender exclusions: $($_.Exception.Message)"
        }
    }
}

# Pin C:\FRC_DebriefData to Windows Explorer Quick Access (best-effort)
Invoke-Step -Optional "Pin $ArchiveRoot to Explorer Quick Access for easy AdvantageScope access" {
    try {
        $shell = New-Object -ComObject Shell.Application
        $folder = $shell.Namespace($ArchiveRoot)
        if ($null -ne $folder) {
            $folder.Self.InvokeVerb("pintohome")
        }
    }
    catch {}
}

$CurrentDir = Join-Path $InstallRoot "current"
$CurrentBin = Join-Path $CurrentDir "bin"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path (Join-Path $CurrentDir "deploy") "winsw\Team118-DebriefAgent.xml"

if (-not $SkipServiceRegistration) {
    Invoke-Step "Register Team118-DebriefAgent headless background service (WinSW or Scheduled Task)" {
        if ($IsAdmin -and (Test-Path $WinSwExe) -and (Test-Path $WinSwXmlSrc)) {
            $svcExe = Join-Path $InstallRoot "Team118-DebriefAgent.exe"
            $svcXml = Join-Path $InstallRoot "Team118-DebriefAgent.xml"
            $existingSvc = Get-Service -Name "Team118-DebriefAgent" -ErrorAction SilentlyContinue
            if ($null -ne $existingSvc -and $existingSvc.Status -ne "Stopped") {
                Stop-Service -Name "Team118-DebriefAgent" -Force -ErrorAction SilentlyContinue
                Start-Sleep -Seconds 2
            }
            Copy-Item -Path $WinSwExe -Destination $svcExe -Force
            $xmlBody = [System.IO.File]::ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)
            $xmlBody = $xmlBody.Replace("C:\Team118", $InstallRoot).Replace("C:\ProgramData\Team118", $DataRoot)
            [System.IO.File]::WriteAllText($svcXml, $xmlBody, (New-Object System.Text.UTF8Encoding($false)))
            if ($null -eq $existingSvc) {
                & $svcExe install | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "WinSW install failed for Team118-DebriefAgent" }
            }
            Unregister-ScheduledTask -TaskName "Team118-DebriefAgent" -Confirm:$false -ErrorAction SilentlyContinue
        }
        else {
            $pyW = Join-Path (Join-Path $CurrentDir "venv") "Scripts\pythonw.exe"
            $pyExe = if (Test-Path $pyW) { $pyW } else { Join-Path (Join-Path $CurrentDir "venv") "Scripts\python.exe" }
            $wrapperPath = Join-Path $InstallRoot "run-debriefagent.ps1"
            $wrapperBody = @"
`$env:PYTHONUNBUFFERED = "1"
`$env:PATH = "$CurrentBin;" + `$env:PATH
& "$pyExe" -m debrief_agent.app --config "$ConfigPath"
exit `$LASTEXITCODE
"@
            [System.IO.File]::WriteAllText($wrapperPath, $wrapperBody, (New-Object System.Text.UTF8Encoding($false)))
            $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wrapperPath`"" -WorkingDirectory $CurrentDir
            $trigger = if ($IsAdmin) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn }
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
            $taskParams = @{
                TaskName    = "Team118-DebriefAgent"
                Action      = $action
                Trigger     = $trigger
                Settings    = $settings
                Description = "Team 118 FRC Headless Debrief Sync Agent & Video Browser"
                Force       = $true
            }
            if ($IsAdmin) {
                $taskParams["Principal"] = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
            }
            Register-ScheduledTask @taskParams | Out-Null
        }
    }
}

$PlayerUrl = "http://127.0.0.1:$PlayerPort"
$DeployDir = Join-Path $CurrentDir "deploy"
$BrowserLauncher = Join-Path $DataRoot "launch-debrief-browser.ps1"

if (-not $SkipServiceRegistration -and -not $SkipBrowserAutoLaunch) {
    Invoke-Step "Register fast Debrief Video Browser auto-launch task (Team118-DebriefBrowser)" {
        $launcherBody = @"
`$ErrorActionPreference = "SilentlyContinue"
`$port = $PlayerPort
`$url = "http://127.0.0.1:`$port/"
`$healthUrl = "http://127.0.0.1:`$port/api/health"

# Fast .NET TCP + HttpWebRequest probe (Proxy = `$null) avoids PS 5.1 Invoke-WebRequest WinINet cold-start lag.
`$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt `$deadline) {
    `$tcp = `$null
    `$iar = `$null
    `$resp = `$null
    try {
        `$tcp = New-Object System.Net.Sockets.TcpClient
        `$iar = `$tcp.BeginConnect("127.0.0.1", `$port, `$null, `$null)
        if (`$iar.AsyncWaitHandle.WaitOne(250, `$false) -and `$tcp.Connected) {
            `$tcp.EndConnect(`$iar)
            `$req = [System.Net.HttpWebRequest]::Create(`$healthUrl)
            `$req.Proxy = `$null
            `$req.KeepAlive = `$false
            `$req.Timeout = 1000
            `$req.ReadWriteTimeout = 1000
            `$resp = `$req.GetResponse()
            `$code = [int]`$resp.StatusCode
            if (`$code -eq 200) { break }
        }
    }
    catch [System.Net.WebException] {
        if (`$null -ne `$_.Exception.Response) {
            try { `$_.Exception.Response.Close() } catch {}
        }
    }
    catch {}
    finally {
        if (`$null -ne `$resp) { try { `$resp.Close() } catch {} }
        if (`$null -ne `$iar -and `$null -ne `$iar.AsyncWaitHandle) {
            try { `$iar.AsyncWaitHandle.Close() } catch {}
        }
        if (`$null -ne `$tcp) { try { `$tcp.Close() } catch {} }
    }
    Start-Sleep -Milliseconds 250
}

`$localApp = [Environment]::GetFolderPath("LocalApplicationData")
`$profileDir = if (`$localApp) { Join-Path `$localApp "Team118\DebriefBrowser" } else { "" }
if (`$profileDir) {
    `$lockfile = Join-Path `$profileDir "lockfile"
    if (Test-Path `$lockfile) {
        try {
            `$fs = [System.IO.File]::Open(`$lockfile, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
            `$fs.Close()
        }
        catch [System.UnauthorizedAccessException] { exit 0 }
        catch [System.IO.IOException] { exit 0 }
    }
}

`$browserCandidates = @(
    "`${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
    "`${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "`${env:LOCALAPPDATA}\Google\Chrome\Application\chrome.exe",
    "`${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "`${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe",
    "`${env:LOCALAPPDATA}\Microsoft\Edge\Application\msedge.exe"
)
`$browser = `$browserCandidates | Where-Object { `$_ -and (Test-Path `$_) } | Select-Object -First 1
if (-not `$browser) {
    `$cmd = Get-Command chrome, msedge -ErrorAction SilentlyContinue | Select-Object -First 1
    if (`$cmd) { `$browser = `$cmd.Source }
}

if (`$browser) {
    `$argsList = @(
        "--app=`$url",
        "--start-fullscreen",
        "--no-first-run",
        "--no-default-browser-check",
        "--noerrdialogs",
        "--disable-infobars",
        "--disable-session-crashed-bubble"
    )
    if (`$profileDir) { `$argsList += ('--user-data-dir="' + `$profileDir + '"') }
    Start-Process -FilePath `$browser -ArgumentList `$argsList
}
else {
    Start-Process `$url
}
"@
        [System.IO.File]::WriteAllText($BrowserLauncher, $launcherBody, (New-Object System.Text.UTF8Encoding($false)))
        $launcherErrors = $null
        [System.Management.Automation.Language.Parser]::ParseFile($BrowserLauncher, [ref]$null, [ref]$launcherErrors) | Out-Null
        if ($launcherErrors -and $launcherErrors.Count -gt 0) {
            throw "Generated $BrowserLauncher has a syntax error at line $($launcherErrors[0].Extent.StartLineNumber): $($launcherErrors[0].Message)."
        }
        $browserAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$BrowserLauncher`""
        $browserTrigger = New-ScheduledTaskTrigger -AtLogOn
        $browserSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName "Team118-DebriefBrowser" -Action $browserAction -Trigger $browserTrigger -Settings $browserSettings -Description "Team 118 Debrief Video Browser Fast Fullscreen Auto-Launch" -Force | Out-Null
    }
}

if ($CreateDesktopShortcuts) {
    Invoke-Step "Create Desktop shortcuts (Video Browser & Match Data Folder)" {
        $Desktop = [Environment]::GetFolderPath("Desktop")
        New-AppUrlShortcut -Directory $Desktop -Name "Team 118 Video Browser" -Url $PlayerUrl -Description "Open Team 118 Debrief Video Browser"
        New-FolderShortcut -Directory $Desktop -Name "Team 118 Match Data Folder" -FolderPath $ArchiveRoot -Description "Open local match archive folder for AdvantageScope"
    }
}

if ($CreateStartMenuShortcuts) {
    Invoke-Step "Create Start Menu shortcuts (Team 118 MARS)" {
        $StartPrograms = [Environment]::GetFolderPath("Programs")
        $MenuDir = Join-Path $StartPrograms "Team 118 MARS"
        New-AppUrlShortcut -Directory $MenuDir -Name "Video Browser" -Url $PlayerUrl -Description "Open Team 118 Debrief Video Browser"
        New-FolderShortcut -Directory $MenuDir -Name "Match Data Folder" -FolderPath $ArchiveRoot -Description "Open local match archive folder for AdvantageScope"

        $updateScript = Join-Path $DeployDir "update.ps1"
        if (Test-Path $updateScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Update to Latest Release" -ScriptPath $updateScript -Arguments "-Role Debrief -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Turn on internet and update Debrief Agent to latest GitHub release"
        }
        $wizardScript = Join-Path $DeployDir "install.ps1"
        if (Test-Path $wizardScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Setup Wizard & Reconfigure" -ScriptPath $wizardScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Re-run Team 118 setup wizard"
        }
        $verifyScript = Join-Path $DeployDir "verify-node.ps1"
        if (Test-Path $verifyScript) {
            $WshShell = New-Object -ComObject WScript.Shell
            $sc = $WshShell.CreateShortcut((Join-Path $MenuDir "Run Health Check.lnk"))
            $sc.TargetPath = "powershell.exe"
            $sc.Arguments = "-NoExit -NoProfile -ExecutionPolicy Bypass -File `"$verifyScript`" -Role Debrief -Port $PlayerPort -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`" -ArchiveRoot `"$ArchiveRoot`""
            $sc.Description = "Run Team 118 Debrief Laptop health verification"
            $sc.Save()
        }
        $uninstallScript = Join-Path $DeployDir "uninstall.ps1"
        if (Test-Path $uninstallScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Uninstall Team 118 MARS" -ScriptPath $uninstallScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Uninstall Team 118 MARS services and shortcuts"
        }
    }
}

# Configure static Cart LAN IP on chosen USB Ethernet adapter without touching Wi-Fi.
if ($DebriefNicName) {
    if ($IsAdmin) {
        $LanHelper = Join-Path $DeployDir "lan-address.ps1"
        if (-not (Test-Path $LanHelper)) { $LanHelper = Join-Path $PSScriptRoot "lan-address.ps1" }
        if (-not (Test-Path $LanHelper)) { throw "lan-address.ps1 not found next to $PSCommandPath" }
        . $LanHelper

        Invoke-Step -Optional "Configure wired Cart Ethernet '$DebriefNicName' to $DebriefIp/24 (keeping internet if present)" {
            Write-NetworkBackup -AdapterName $DebriefNicName -StaticIp $DebriefIp
            $backup = $null
            $backupPath = Join-Path $DataRoot "network-backup.json"
            if (Test-Path $backupPath) { try { $backup = Get-Content -Path $backupPath -Raw | ConvertFrom-Json } catch { $backup = $null } }
            $statePath = Join-Path $DataRoot "network-state.json"
            $lan = Set-TeamLanAddress -AdapterName $DebriefNicName -TeamIp $DebriefIp -PrefixLength 24 -Backup $backup -StatePath $statePath -ReplaceAddress:$ReplaceAddress
            Write-TeamLanState -Path $statePath -Result $lan
            Set-NetConnectionProfile -InterfaceAlias $DebriefNicName -NetworkCategory Private -ErrorAction SilentlyContinue
            if ($lan.Ok) {
                Write-Host "       $($lan.Detail)." -ForegroundColor Green
            }
            else {
                throw "Debrief LAN addressing failed ($($lan.Mode)): $($lan.Detail)"
            }
        }
    }
    else {
        Write-Warning "Skipping NIC configuration for '$DebriefNicName' (requires Administrator privileges)."
    }
}
elseif ($WarnMissingNic) {
    Write-Host "[INFO] No wired USB Ethernet NIC pre-configured; debrief-agent auto-configures any plugged-in Cart USB-C dongle to $DebriefIp/24." -ForegroundColor DarkGray
}

if ($script:OptionalFailures.Count -gt 0) {
    Write-Host "`nDebrief Laptop provisioning finished with $($script:OptionalFailures.Count) optional step(s) skipped:" -ForegroundColor Yellow
    foreach ($f in $script:OptionalFailures) { Write-Host "  - $f" -ForegroundColor Yellow }
    exit 1
}

Write-Host "`nDebrief Laptop provisioning finished." -ForegroundColor Green
