<#
.SYNOPSIS
Idempotently provisions a Windows 11 Field Recorder Laptop (GoPro + HDMI capture card)
for Team 118 MARS (`field-recorder`).
Creates C:\FRC_FieldFootage, writes UTF-8 (no BOM) field-recorder-config.json, applies
recording-safe ThinkPad power policy (AC/DC never sleep/hibernate, DC 15-min screen timeout,
lid Do Nothing, USB selective suspend disabled), optionally configures static 10.TE.AM.248/24
on wired Ethernet (keeping Wi-Fi toggleable for updates), registers Team118-FieldRecorder
via WinSW (or Scheduled Task fallback), and creates Desktop & Start Menu shortcuts.
Windows PowerShell 5.1 compatible.
#>
param(
    [int]$TeamNumber = 118,
    [string]$StaticIp = "",
    [string]$AdapterName = "",
    [switch]$ConfigureStaticIp,
    [string]$CartUrl = "",
    [string]$PairingToken = "",
    [string]$DeviceId = "field-recorder-1",
    [string]$EventCode = "",
    [string]$ArchiveRoot = "C:\FRC_FieldFootage",
    [int]$BatteryScreenTimeoutMin = 15,
    [string]$InstallRoot = "C:\Team118",
    [string]$ProgramDataRoot = "C:\ProgramData\Team118",
    [string]$DataRoot = "",
    [int]$Port = 1185,
    [switch]$ReplaceAddress,
    [switch]$ForceConfig,
    [bool]$ConfigurePowerPolicy = $true,
    [switch]$SkipPower,
    [switch]$SkipServiceRegistration,
    [switch]$WarnMissingNic,
    [string]$ConfigOverridesJson = "",
    [bool]$CreateDesktopShortcuts = $true,
    [bool]$CreateStartMenuShortcuts = $true,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

# Accept -DataRoot as an alias for -ProgramDataRoot so install.ps1 can pass standard args.
if ($DataRoot) {
    $ProgramDataRoot = $DataRoot
}

$teamHigh = [math]::Floor($TeamNumber / 100)
$teamLow = $TeamNumber % 100
$teamSubnet = "10.$teamHigh.$teamLow"
if (-not $StaticIp) {
    $StaticIp = "$teamSubnet.248"
}
if (-not $CartUrl) {
    $CartUrl = "http://$teamSubnet.250:8080"
}

function Test-IsAdmin {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $p = New-Object Security.Principal.WindowsPrincipal($id)
        return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch {
        return $false
    }
}

function Write-Utf8NoBom {
    param([string]$Path, [string]$Content)
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, $Content, (New-Object System.Text.UTF8Encoding($false)))
}

function Merge-FieldRecorderConfigJson {
    param(
        [string]$BaseConfigPath,
        [string]$OverridesJsonPath
    )
    $rawBase = [System.IO.File]::ReadAllText($BaseConfigPath, [System.Text.Encoding]::UTF8)
    $rawBase = $rawBase.TrimStart([char]0xFEFF)
    $cfgObj = $rawBase | ConvertFrom-Json
    $merged = [ordered]@{}
    foreach ($prop in $cfgObj.PSObject.Properties) {
        $merged[$prop.Name] = $prop.Value
    }
    $overrides = ([System.IO.File]::ReadAllText($OverridesJsonPath, [System.Text.Encoding]::UTF8)).TrimStart([char]0xFEFF) | ConvertFrom-Json
    foreach ($prop in $overrides.PSObject.Properties) {
        $k = [string]$prop.Name
        if ($k -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') {
            throw "Invalid config override key '$k'."
        }
        $v = $prop.Value
        if ($v -is [string] -and $v -match '[\r\n\x00]') {
            throw "Config override '$k' contains invalid newline or NUL control characters."
        }
        $merged[$k] = $v
    }
    return ($merged | ConvertTo-Json -Depth 4)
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
    param([string]$TargetAdapter, [string]$Ip)
    $backupPath = Join-Path $ProgramDataRoot "network-backup.json"
    if (Test-Path $backupPath) {
        try {
            $existing = Get-Content -Path $backupPath -Raw | ConvertFrom-Json
            if ($null -ne $existing -and [string]$existing.adapter -eq $TargetAdapter) { return }
        }
        catch {}
    }
    $addresses = @(Get-NetIPAddress -InterfaceAlias $TargetAdapter -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.PrefixOrigin -ne "WellKnown" } |
        ForEach-Object { [ordered]@{ ip = $_.IPAddress; prefix_length = [int]$_.PrefixLength } })
    $gateways = @(Get-NetRoute -InterfaceAlias $TargetAdapter -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
        ForEach-Object { $_.NextHop })
    $dnsServers = @(Get-DnsClientServerAddress -InterfaceAlias $TargetAdapter -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        ForEach-Object { $_.ServerAddresses })
    $dhcp = (Get-NetIPInterface -InterfaceAlias $TargetAdapter -AddressFamily IPv4 -ErrorAction SilentlyContinue).Dhcp
    $payload = [ordered]@{
        adapter           = $TargetAdapter
        dhcp              = [string]$dhcp
        addresses         = $addresses
        gateways          = $gateways
        dns_servers       = $dnsServers
        configured_static = $Ip
        saved_at          = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    }
    try {
        Write-Utf8NoBom -Path $backupPath -Content ($payload | ConvertTo-Json -Depth 4)
    }
    catch {}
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
        $localApp = [Environment]::GetFolderPath("LocalApplicationData")
        $profileDir = if ($localApp) { Join-Path $localApp "Team118\FieldRecorderBrowser" } else { "" }
        $appArgs = "--app=$Url --start-maximized --no-first-run --no-default-browser-check"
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

Write-Host "=== Team 118 Field Recorder Windows 11 Provisioner ===" -ForegroundColor Green
Write-Host "DeviceId    : $DeviceId ($StaticIp)"
Write-Host "CartUrl     : $CartUrl"
Write-Host "ArchiveRoot : $ArchiveRoot"
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $ProgramDataRoot"
Write-Host "Port        : $Port"
Write-Host "Privileges  : $(if ($IsAdmin) { 'Administrator' } else { 'Standard User' })"

$LogsDir = Join-Path $ProgramDataRoot "logs"
$ConfigPath = Join-Path $ProgramDataRoot "field-recorder-config.json"

Invoke-Step "Create $InstallRoot, $ProgramDataRoot, $LogsDir, $ArchiveRoot" {
    foreach ($d in @($InstallRoot, $ProgramDataRoot, $LogsDir, $ArchiveRoot)) {
        if (-not (Test-Path $d)) {
            New-Item -ItemType Directory -Path $d -Force | Out-Null
        }
    }
}

if ($PairingToken -and ($PairingToken -match '[\x00-\x1f\x7f]')) {
    throw "PairingToken contains invalid control characters."
}

if ($ForceConfig -or -not (Test-Path $ConfigPath)) {
    $defaultObj = [ordered]@{
        cartUrl           = $CartUrl
        pairingToken      = $PairingToken
        deviceId          = $DeviceId
        autoPushToCart    = $true
        pushDeprioritized = $false
        eventCode         = $EventCode
        dataDir           = $ArchiveRoot
        port              = $Port
    }
    $defaultJson = $defaultObj | ConvertTo-Json -Depth 4
    Invoke-Step "Write $ConfigPath (UTF-8 no BOM)" {
        Write-Utf8NoBom -Path $ConfigPath -Content $defaultJson
    }
}
else {
    Write-Host "[KEEP] Preserving existing $ConfigPath (pass -ForceConfig to overwrite)" -ForegroundColor DarkGray
    if ($PairingToken) {
        Invoke-Step "Update pairingToken in $ConfigPath" {
            $existingText = ([System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8)).TrimStart([char]0xFEFF)
            $existingObj = $existingText | ConvertFrom-Json
            if ($existingObj.PSObject.Properties.Name -contains "pairingToken") {
                $existingObj.pairingToken = $PairingToken
            }
            else {
                $existingObj | Add-Member -NotePropertyName "pairingToken" -NotePropertyValue $PairingToken -Force
            }
            $updatedJson = $existingObj | ConvertTo-Json -Depth 6
            Write-Utf8NoBom -Path $ConfigPath -Content $updatedJson
        }
    }
}

if ($ConfigOverridesJson -and (Test-Path $ConfigOverridesJson)) {
    Invoke-Step "Apply config overrides from $ConfigOverridesJson" {
        $mergedJson = Merge-FieldRecorderConfigJson -BaseConfigPath $ConfigPath -OverridesJsonPath $ConfigOverridesJson
        Write-Utf8NoBom -Path $ConfigPath -Content $mergedJson
    }
}

$isWinPlatform = ($env:OS -eq "Windows_NT")
if ($ConfigurePowerPolicy -and -not $SkipPower) {
    if ($isWinPlatform -and $IsAdmin) {
        Invoke-Step -Optional "Configure Field Recorder power, sleep, hibernate-off, lid-close, and USB selective suspend" {
            & powercfg /change standby-timeout-ac 0
            & powercfg /change standby-timeout-dc 0
            & powercfg /change monitor-timeout-ac 0
            & powercfg /change monitor-timeout-dc $BatteryScreenTimeoutMin
            & powercfg /change hibernate-timeout-ac 0
            & powercfg /change hibernate-timeout-dc 0
            & powercfg /h off
            # SUB_BUTTONS / LIDACTION = 0 (Do nothing) on AC & DC
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT 4f971e89-eebd-4455-a8de-9e59040e7347 5ca83367-6e45-459f-a27b-476b1d01c936 0
            & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 4f971e89-eebd-4455-a8de-9e59040e7347 5ca83367-6e45-459f-a27b-476b1d01c936 0
            # SUB_USB / USBSELECTIVESUSPEND = 0 (Disabled) on AC & DC so capture card and USB-C GbE stay awake
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
            & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
            & powercfg /SETACTIVE SCHEME_CURRENT
        }
    }
    else {
        Write-Host "[SKIP] Power plan configuration requires Windows Administrator privileges." -ForegroundColor DarkGray
    }
}

if ($isWinPlatform -and $IsAdmin) {
    Invoke-Step -Optional "Remove any stale inbound firewall rules for loopback-only Field Recorder" {
        Get-NetFirewallRule -DisplayName "Team118-FieldRecorder*" -ErrorAction SilentlyContinue |
            Remove-NetFirewallRule -ErrorAction SilentlyContinue
    }
}

$CurrentDir = Join-Path $InstallRoot "current"
$CurrentBin = Join-Path $CurrentDir "bin"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path (Join-Path $CurrentDir "deploy") "winsw\Team118-FieldRecorder.xml"
$RecorderScript = Join-Path (Join-Path $CurrentDir "field-recorder") "recorder.mjs"

function Resolve-NodeExe {
    $bundled = Join-Path $CurrentBin "node.exe"
    if (Test-Path $bundled) { return $bundled }
    $cmd = Get-Command node.exe -ErrorAction SilentlyContinue
    if ($null -ne $cmd -and $cmd.Source) { return $cmd.Source }
    $cmdNix = Get-Command node -ErrorAction SilentlyContinue
    if ($null -ne $cmdNix -and $cmdNix.Source) { return $cmdNix.Source }
    return ""
}

if (-not $SkipServiceRegistration -and $isWinPlatform) {
    Invoke-Step "Register Team118-FieldRecorder background service (WinSW or Scheduled Task)" {
        $nodeExe = Resolve-NodeExe
        if (-not $nodeExe) {
            throw "node.exe not found in $CurrentBin or on PATH."
        }
        if ($IsAdmin -and (Test-Path $WinSwExe) -and (Test-Path $WinSwXmlSrc)) {
            $svcExe = Join-Path $InstallRoot "Team118-FieldRecorder.exe"
            $svcXml = Join-Path $InstallRoot "Team118-FieldRecorder.xml"
            $existingSvc = Get-Service -Name "Team118-FieldRecorder" -ErrorAction SilentlyContinue
            if ($null -ne $existingSvc -and $existingSvc.Status -ne "Stopped") {
                Stop-Service -Name "Team118-FieldRecorder" -Force -ErrorAction SilentlyContinue
                Start-Sleep -Seconds 2
            }
            Copy-Item -Path $WinSwExe -Destination $svcExe -Force
            $xmlBody = [System.IO.File]::ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)
            $xmlBody = $xmlBody.Replace("C:\Team118\current\bin\node.exe", $nodeExe)
            $xmlBody = $xmlBody.Replace("C:\Team118", $InstallRoot)
            $xmlBody = $xmlBody.Replace("C:\ProgramData\Team118", $ProgramDataRoot)
            $xmlBody = $xmlBody.Replace("C:\FRC_FieldFootage", $ArchiveRoot)
            $xmlBody = $xmlBody.Replace("value=`"1185`"", "value=`"$Port`"")
            Write-Utf8NoBom -Path $svcXml -Content $xmlBody
            if ($null -eq $existingSvc) {
                & $svcExe install | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "WinSW install failed for Team118-FieldRecorder" }
            }
            Unregister-ScheduledTask -TaskName "Team118-FieldRecorder" -Confirm:$false -ErrorAction SilentlyContinue
        }
        else {
            $wrapperPath = Join-Path $InstallRoot "run-field-recorder.ps1"
            $wrapperBody = @"
`$env:RECORDER_CONFIG = "$ConfigPath"
`$env:RECORDER_DATA = "$ArchiveRoot"
`$env:RECORDER_PORT = "$Port"
`$env:PATH = "$CurrentBin;" + `$env:PATH
& "$nodeExe" "$RecorderScript"
exit `$LASTEXITCODE
"@
            Write-Utf8NoBom -Path $wrapperPath -Content $wrapperBody
            $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wrapperPath`"" -WorkingDirectory (Split-Path -Parent $RecorderScript)
            $trigger = if ($IsAdmin) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn }
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
            $taskParams = @{
                TaskName    = "Team118-FieldRecorder"
                Action      = $action
                Trigger     = $trigger
                Settings    = $settings
                Description = "Team 118 MARS Field Recorder (GoPro capture + Cart Hub LAN push)"
                Force       = $true
            }
            if ($IsAdmin) {
                $taskParams["Principal"] = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
            }
            Register-ScheduledTask @taskParams | Out-Null
        }
    }
}

$RecorderUrl = "http://127.0.0.1:$Port"
$DeployDir = Join-Path $CurrentDir "deploy"

if ($isWinPlatform -and $CreateDesktopShortcuts) {
    Invoke-Step "Create Desktop shortcuts (Field Recorder & Field Footage)" {
        $Desktop = [Environment]::GetFolderPath("Desktop")
        New-AppUrlShortcut -Directory $Desktop -Name "Team 118 Field Recorder" -Url $RecorderUrl -Description "Open Team 118 Field Recorder"
        New-FolderShortcut -Directory $Desktop -Name "Team 118 Field Footage" -FolderPath $ArchiveRoot -Description "Open local recorded field footage folder"
    }
}

if ($isWinPlatform -and $CreateStartMenuShortcuts) {
    Invoke-Step "Create Start Menu shortcuts (Team 118 MARS)" {
        $StartPrograms = [Environment]::GetFolderPath("Programs")
        $MenuDir = Join-Path $StartPrograms "Team 118 MARS"
        New-AppUrlShortcut -Directory $MenuDir -Name "Field Recorder" -Url $RecorderUrl -Description "Open Team 118 Field Recorder"
        New-FolderShortcut -Directory $MenuDir -Name "Field Footage" -FolderPath $ArchiveRoot -Description "Open local recorded field footage folder"

        $updateScript = Join-Path $DeployDir "update.ps1"
        if (Test-Path $updateScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Update to Latest Release" -ScriptPath $updateScript -Arguments "-Role FieldRecorder -InstallRoot `"$InstallRoot`" -DataRoot `"$ProgramDataRoot`"" -Description "Turn on internet and update Field Recorder to latest GitHub release"
        }
        $wizardScript = Join-Path $DeployDir "install.ps1"
        if (Test-Path $wizardScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Setup Wizard & Reconfigure" -ScriptPath $wizardScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$ProgramDataRoot`"" -Description "Re-run Team 118 setup wizard"
        }
        $verifyScript = Join-Path $DeployDir "verify-node.ps1"
        if (Test-Path $verifyScript) {
            $WshShell = New-Object -ComObject WScript.Shell
            $sc = $WshShell.CreateShortcut((Join-Path $MenuDir "Run Health Check.lnk"))
            $sc.TargetPath = "powershell.exe"
            $sc.Arguments = "-NoExit -NoProfile -ExecutionPolicy Bypass -File `"$verifyScript`" -Role FieldRecorder -Port $Port -InstallRoot `"$InstallRoot`" -DataRoot `"$ProgramDataRoot`" -ArchiveRoot `"$ArchiveRoot`""
            $sc.Description = "Run Team 118 Field Recorder health verification"
            $sc.Save()
        }
        $uninstallScript = Join-Path $DeployDir "uninstall.ps1"
        if (Test-Path $uninstallScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Uninstall Team 118 MARS" -ScriptPath $uninstallScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$ProgramDataRoot`"" -Description "Uninstall Team 118 MARS services and shortcuts"
        }
    }
}

# Optional static Cart LAN IP (10.TE.AM.248/24) on wired Ethernet without touching Wi-Fi.
if ($ConfigureStaticIp -and $AdapterName) {
    if ($isWinPlatform -and $IsAdmin) {
        $LanHelper = Join-Path $DeployDir "lan-address.ps1"
        if (-not (Test-Path $LanHelper)) { $LanHelper = Join-Path $PSScriptRoot "lan-address.ps1" }
        if (-not (Test-Path $LanHelper)) { throw "lan-address.ps1 not found next to $PSCommandPath" }
        . $LanHelper

        Invoke-Step -Optional "Configure wired Cart Ethernet '$AdapterName' to $StaticIp/24 (Wi-Fi left toggleable)" {
            Write-NetworkBackup -TargetAdapter $AdapterName -Ip $StaticIp
            $backup = $null
            $backupPath = Join-Path $ProgramDataRoot "network-backup.json"
            if (Test-Path $backupPath) { try { $backup = Get-Content -Path $backupPath -Raw | ConvertFrom-Json } catch { $backup = $null } }
            $statePath = Join-Path $ProgramDataRoot "network-state.json"
            $lan = Set-TeamLanAddress -AdapterName $AdapterName -TeamIp $StaticIp -PrefixLength 24 -Backup $backup -StatePath $statePath -ReplaceAddress:$ReplaceAddress
            Write-TeamLanState -Path $statePath -Result $lan
            Set-NetConnectionProfile -InterfaceAlias $AdapterName -NetworkCategory Private -ErrorAction SilentlyContinue
            if ($lan.Ok) {
                Write-Host "       $($lan.Detail)." -ForegroundColor Green
            }
            else {
                throw "Field Recorder LAN addressing failed ($($lan.Mode)): $($lan.Detail)"
            }
        }
    }
    else {
        Write-Warning "Skipping NIC configuration for '$AdapterName' (requires Windows Administrator privileges)."
    }
}
elseif ($WarnMissingNic) {
    Write-Host "[INFO] Static IP not applied; configure $StaticIp/24 when wiring directly to the Cart Hub switch." -ForegroundColor DarkGray
}

if ($script:OptionalFailures.Count -gt 0) {
    Write-Host "`nField Recorder provisioning finished with $($script:OptionalFailures.Count) optional step(s) skipped:" -ForegroundColor Yellow
    foreach ($f in $script:OptionalFailures) { Write-Host "  - $f" -ForegroundColor Yellow }
    exit 1
}

Write-Host "`nField Recorder provisioning finished." -ForegroundColor Green
