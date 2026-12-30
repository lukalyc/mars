<#
.SYNOPSIS
Idempotently provisions a Windows 11 Driver Station laptop for Team 118 MARS
(`tools.ds_log_pusher`).
Writes UTF-8 (no BOM) ds-config.yaml, applies DS-safe power/sleep/lock/USB selective
suspend hardening, registers the Team118-DsCompanion WinSW service (with minimal
Interactive Users start/stop/query DACL) or Scheduled Task fallback, and creates
Desktop & Start Menu shortcuts.
Deliberately avoids network adapter, IP, firewall, Wi-Fi, and FIRST Driver Station
settings changes.
Windows PowerShell 5.1 compatible.
#>
param(
    [int]$TeamNumber = 118,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$CartUrl = "http://10.1.18.250:8080",
    [string]$DsLogDir = "C:\Users\Public\Documents\FIRSTDriverStation\Logs",
    [string]$LegacyDsLogDir = "C:\Users\Public\Documents\FRC\Log Files",
    [string]$DsWebUrl = "http://127.0.0.1:6768",
    [string]$PairingToken = "",
    [string]$ConfigOverridesJson = "",
    [switch]$SkipPower,
    [switch]$SkipServiceRegistration,
    [bool]$CreateDesktopShortcuts = $true,
    [bool]$CreateStartMenuShortcuts = $true,
    [switch]$KeepExistingConfig,
    [switch]$ForceOverwriteConfig,
    [switch]$ForceConfig,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($PSBoundParameters.ContainsKey("TeamNumber") -and -not $PSBoundParameters.ContainsKey("CartUrl")) {
    $teamHigh = [math]::Floor($TeamNumber / 100)
    $teamLow = $TeamNumber % 100
    $CartUrl = "http://10.$teamHigh.$teamLow.250:8080"
}

$isWinPlatform = ($env:OS -eq "Windows_NT")

function Test-IsAdmin {
    if ($env:OS -ne "Windows_NT") { return $false }
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $p = New-Object Security.Principal.WindowsPrincipal($id)
        return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch {
        return $false
    }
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

function Format-Win32Arg {
    param([string]$Value)
    if ($null -eq $Value) { return '""' }
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return "`"$escaped`""
}

function New-PowerShellShortcut {
    param(
        [string]$Directory,
        [string]$Name,
        [string]$ScriptPath,
        [string]$Arguments = "",
        [string]$Description = "",
        [string]$IconLocation = ""
    )
    if (-not (Test-Path $Directory)) {
        New-Item -ItemType Directory -Path $Directory -Force | Out-Null
    }
    $WshShell = New-Object -ComObject WScript.Shell
    $lnkPath = Join-Path $Directory ($Name + ".lnk")
    $sc = $WshShell.CreateShortcut($lnkPath)
    $sc.TargetPath = "powershell.exe"
    $fullArgs = "-NoProfile -ExecutionPolicy Bypass -File " + (Format-Win32Arg $ScriptPath)
    if ($Arguments) { $fullArgs = "$fullArgs $Arguments" }
    $sc.Arguments = $fullArgs
    $sc.WorkingDirectory = $InstallRoot
    $sc.Description = $Description
    if ($IconLocation) { $sc.IconLocation = $IconLocation }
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

Write-Host "=== Team 118 Driver Station Windows 11 Provisioner ===" -ForegroundColor Green
Write-Host "CartUrl     : $CartUrl"
Write-Host "DsLogDir    : $DsLogDir"
Write-Host "LegacyLogDir: $LegacyDsLogDir"
Write-Host "DsWebUrl    : $DsWebUrl"
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $DataRoot"
Write-Host "Privileges  : $(if ($IsAdmin) { 'Administrator' } else { 'Standard User' })"

$InstallRootClean = $InstallRoot.TrimEnd('\')
if (-not $InstallRootClean) { $InstallRootClean = $InstallRoot }
$DataRootClean = $DataRoot.TrimEnd('\')
if (-not $DataRootClean) { $DataRootClean = $DataRoot }

$LogsDir = Join-Path $DataRoot "logs"
$DsCompanionDataDir = Join-Path $DataRoot "ds_companion"
$StateFilePath = Join-Path $DsCompanionDataDir "ds-pusher-state.json"
$ConfigPath = Join-Path $DataRoot "ds-config.yaml"

Invoke-Step "Create $InstallRoot, $DataRoot, $LogsDir, $DsCompanionDataDir" {
    foreach ($d in @($InstallRoot, $DataRoot, $LogsDir, $DsCompanionDataDir)) {
        if (-not (Test-Path $d)) {
            New-Item -ItemType Directory -Path $d -Force | Out-Null
        }
    }
}

if ($isWinPlatform -and $IsAdmin) {
    Invoke-Step -Optional "Grant Users modify permission on $DsCompanionDataDir for state persistence" {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $aclOut = ((& icacls $DsCompanionDataDir /grant "*S-1-5-32-545:(OI)(CI)M" 2>&1) -join " ").Trim()
            $aclCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        if ($aclCode -ne 0) {
            throw "icacls failed for $DsCompanionDataDir (exit $aclCode): $aclOut"
        }
    }
}

if ($PairingToken -and ($PairingToken -match '[\x00-\x1f\x7f]')) {
    throw "PairingToken contains invalid control characters."
}
foreach ($pair in @(
    @("CartUrl", $CartUrl),
    @("DsLogDir", $DsLogDir),
    @("LegacyDsLogDir", $LegacyDsLogDir),
    @("DsWebUrl", $DsWebUrl)
)) {
    if ($pair[1] -and ($pair[1] -match '[\x00-\x1f\x7f]')) {
        throw "$($pair[0]) contains invalid control characters."
    }
}
$pairingYamlVal = if ($PairingToken) { "`"$($PairingToken -replace '\\', '\\' -replace '"', '\"')`"" } else { '""' }
$cartUrlYamlVal = "`"$($CartUrl -replace '\\', '\\' -replace '"', '\"')`""
$dsLogDirYamlVal = "`"$($DsLogDir -replace '\\', '\\' -replace '"', '\"')`""
$legacyDsLogDirYamlVal = "`"$($LegacyDsLogDir -replace '\\', '\\' -replace '"', '\"')`""
$stateFileYamlVal = "`"$($StateFilePath -replace '\\', '\\' -replace '"', '\"')`""
$dsWebUrlYamlVal = "`"$($DsWebUrl -replace '\\', '\\' -replace '"', '\"')`""

if ($KeepExistingConfig) {
    $ForceConfig = $false
}
elseif ($ForceOverwriteConfig) {
    $ForceConfig = $true
}

if ($ForceConfig -or -not (Test-Path $ConfigPath)) {
    $defaultYaml = @"
cart_url: $cartUrlYamlVal
log_dirs:
  - $dsLogDirYamlVal
  - $legacyDsLogDirYamlVal
state_file: $stateFileYamlVal
ds_web_url: $dsWebUrlYamlVal
poll_interval_seconds: 3.0
max_age_hours: 24.0
pairing_token: $pairingYamlVal
"@ + "`n"
    Invoke-Step "Write $ConfigPath" {
        [System.IO.File]::WriteAllText($ConfigPath, $defaultYaml, (New-Object System.Text.UTF8Encoding($false)))
    }
}
else {
    Write-Host "[KEEP] Preserving existing $ConfigPath (pass -ForceOverwriteConfig or -ForceConfig to overwrite)" -ForegroundColor DarkGray
    if ($PairingToken) {
        Invoke-Step "Update pairing_token in $ConfigPath" {
            $cfgText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
            if ($cfgText -match '(?m)^pairing_token\s*:') {
                $patched = [regex]::Replace($cfgText, '(?m)^pairing_token\s*:[^\r\n]*', { param($m) "pairing_token: $pairingYamlVal" })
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
            if ($null -eq $v) { $yamlVal = "null" }
            elseif ($v -is [bool]) { $yamlVal = if ($v) { "true" } else { "false" } }
            elseif ($v -is [int] -or $v -is [long] -or $v -is [double] -or $v -is [float] -or $v -is [decimal]) {
                $yamlVal = $v.ToString([System.Globalization.CultureInfo]::InvariantCulture)
            }
            elseif ($v -is [System.Array]) {
                $items = @()
                foreach ($el in $v) {
                    if ($el -isnot [string]) {
                        throw "Config override '$k' array elements must be strings."
                    }
                    $es = [string]$el
                    if ($es -match '[\x00-\x1f\x7f]') {
                        throw "Config override '$k' contains invalid control characters."
                    }
                    $items += "`"$($es -replace '\\', '\\' -replace '"', '\"')`""
                }
                $yamlVal = "[" + ($items -join ", ") + "]"
            }
            elseif ($v -is [string]) {
                $s = [string]$v
                if ($s -match '[\x00-\x1f\x7f]') {
                    throw "Config override '$k' contains invalid control characters."
                }
                $yamlVal = "`"$($s -replace '\\', '\\' -replace '"', '\"')`""
            }
            else {
                throw "Config override '$k' has unsupported value type '$($v.GetType().FullName)'."
            }
            $pat = "(?m)^" + [regex]::Escape($k) + "\s*:[^\r\n]*(?:\r?\n[ \t]+-[^\r\n]*)*"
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

# Driver Station power, sleep, lock-screen, and USB selective suspend hardening
# (prevents sleep/lock/USB dropout issues observed in DS beta bug #106).
if (-not $SkipPower -and $isWinPlatform) {
    if ($IsAdmin) {
        Invoke-Step -Optional "Configure Driver Station power, sleep, hibernate-off, lid-close, lock-screen, and USB selective suspend" {
            & powercfg /h off
            & powercfg /change monitor-timeout-ac 0
            & powercfg /change monitor-timeout-dc 0
            & powercfg /change standby-timeout-ac 0
            & powercfg /change standby-timeout-dc 0
            & powercfg /change disk-timeout-ac 0
            & powercfg /change disk-timeout-dc 0
            # SUB_BUTTONS (4f971e89...) / LIDACTION (5ca83367...) = 0 (Do nothing) on AC & DC
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT 4f971e89-eebd-4455-a8de-9e59040e7347 5ca83367-6e45-459f-a27b-476b1d01c936 0
            & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 4f971e89-eebd-4455-a8de-9e59040e7347 5ca83367-6e45-459f-a27b-476b1d01c936 0
            # SUB_NONE (fea3413e...) / CONSOLELOCK (0e796bdb...) = 0 (No password on wake) on AC & DC
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT fea3413e-7e05-4911-9a71-700331f1c294 0e796bdb-100d-47d6-a2d5-f7d2daa51f51 0
            & powercfg /SETDCVALUEINDEX SCHEME_CURRENT fea3413e-7e05-4911-9a71-700331f1c294 0e796bdb-100d-47d6-a2d5-f7d2daa51f51 0
            # SUB_USB (2a737441...) / USBSELECTIVESUSPEND (48e6b7a6...) = 0 (Disabled) on AC & DC
            & powercfg /SETACVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
            & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
            & powercfg /setactive scheme_current

            $lockPolicyKey = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization"
            if (-not (Test-Path $lockPolicyKey)) {
                New-Item -Path $lockPolicyKey -Force | Out-Null
            }
            Set-ItemProperty -Path $lockPolicyKey -Name "NoLockScreen" -Type DWord -Value 1

            $desktopKey = "HKCU:\Control Panel\Desktop"
            if (-not (Test-Path $desktopKey)) {
                New-Item -Path $desktopKey -Force | Out-Null
            }
            Set-ItemProperty -Path $desktopKey -Name "ScreenSaveActive" -Type String -Value "0"
            Set-ItemProperty -Path $desktopKey -Name "ScreenSaverIsSecure" -Type String -Value "0"
        }
    }
    else {
        Write-Host "[SKIP] Power plan and lock screen hardening requires Windows Administrator privileges." -ForegroundColor DarkGray
    }
}

$CurrentDir = Join-Path $InstallRoot "current"
$CurrentBin = Join-Path $CurrentDir "bin"
$DeployDir = Join-Path $CurrentDir "deploy"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path $DeployDir "winsw\Team118-DsCompanion.xml"
$usedWinSw = $false

if (-not $SkipServiceRegistration -and $isWinPlatform) {
    Invoke-Step "Register Team118-DsCompanion background service (WinSW or Scheduled Task)" {
        if ($IsAdmin -and (Test-Path $WinSwExe) -and (Test-Path $WinSwXmlSrc)) {
            $svcExe = Join-Path $InstallRoot "Team118-DsCompanion.exe"
            $svcXml = Join-Path $InstallRoot "Team118-DsCompanion.xml"
            $existingSvc = Get-Service -Name "Team118-DsCompanion" -ErrorAction SilentlyContinue
            if ($null -ne $existingSvc -and $existingSvc.Status -ne "Stopped") {
                Stop-Service -Name "Team118-DsCompanion" -Force -ErrorAction SilentlyContinue
                $stopDeadline = (Get-Date).AddSeconds(15)
                while ((Get-Date) -lt $stopDeadline) {
                    Start-Sleep -Milliseconds 250
                    $checkSvc = Get-Service -Name "Team118-DsCompanion" -ErrorAction SilentlyContinue
                    if ($null -eq $checkSvc -or $checkSvc.Status -eq "Stopped") { break }
                }
            }
            Copy-Item -Path $WinSwExe -Destination $svcExe -Force
            $installRootXml = [System.Security.SecurityElement]::Escape($InstallRootClean)
            $dataRootXml = [System.Security.SecurityElement]::Escape($DataRootClean)
            $xmlBody = [System.IO.File]::ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)
            $xmlBody = $xmlBody.Replace("C:\Team118", $installRootXml).Replace("C:\ProgramData\Team118", $dataRootXml)
            [System.IO.File]::WriteAllText($svcXml, $xmlBody, (New-Object System.Text.UTF8Encoding($false)))
            if ($null -eq $existingSvc) {
                & $svcExe install | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "WinSW install failed for Team118-DsCompanion" }
            }
            $script:usedWinSw = $true
            Unregister-ScheduledTask -TaskName "Team118-DsCompanion" -Confirm:$false -ErrorAction SilentlyContinue
        }
        else {
            $pyW = Join-Path (Join-Path $CurrentDir "venv") "Scripts\pythonw.exe"
            $pyExe = if (Test-Path $pyW) { $pyW } else { Join-Path (Join-Path $CurrentDir "venv") "Scripts\python.exe" }
            $wrapperPath = Join-Path $InstallRoot "run-dscompanion.ps1"
            $currentDirSq = $CurrentDir.Replace("'", "''")
            $pyExeSq = $pyExe.Replace("'", "''")
            $configPathSq = $ConfigPath.Replace("'", "''")
            $wrapperBody = @"
`$env:PYTHONUNBUFFERED = '1'
`$env:PYTHONPATH = '$currentDirSq'
& '$pyExeSq' -m tools.ds_log_pusher --config '$configPathSq'
exit `$LASTEXITCODE
"@
            [System.IO.File]::WriteAllText($wrapperPath, $wrapperBody, (New-Object System.Text.UTF8Encoding($false)))
            $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wrapperPath`"" -WorkingDirectory $CurrentDir
            $trigger = if ($IsAdmin) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn }
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
            $taskParams = @{
                TaskName    = "Team118-DsCompanion"
                Action      = $action
                Trigger     = $trigger
                Settings    = $settings
                Description = "Team 118 MARS Driver Station Companion (dock-gated log pusher)"
                Force       = $true
            }
            if ($IsAdmin) {
                $taskParams["Principal"] = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
            }
            Register-ScheduledTask @taskParams | Out-Null
        }
    }

    if ($usedWinSw) {
        Invoke-Step -Optional "Apply minimal Interactive Users DACL on Team118-DsCompanion" {
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                $sddl = ((& sc.exe sdshow Team118-DsCompanion 2>&1) -join "").Trim()
                $sdShowCode = $LASTEXITCODE
            }
            finally {
                $ErrorActionPreference = $prevEap
            }
            if ($sdShowCode -ne 0 -or $sddl -notmatch '^D:') {
                throw "sc.exe sdshow failed or returned unexpected SDDL (exit $sdShowCode): $sddl"
            }
            $ace = "(A;;CCLCSWRPWPLORC;;;IU)"
            if ($sddl.IndexOf($ace, [System.StringComparison]::OrdinalIgnoreCase) -lt 0) {
                $saclMatch = [regex]::Match($sddl, 'S:[A-Z]*\(')
                if ($saclMatch.Success) {
                    $newSddl = $sddl.Substring(0, $saclMatch.Index) + $ace + $sddl.Substring($saclMatch.Index)
                }
                else {
                    $newSddl = $sddl + $ace
                }
                $prevEap = $ErrorActionPreference
                $ErrorActionPreference = "Continue"
                try {
                    $sdSetOut = ((& sc.exe sdset Team118-DsCompanion $newSddl 2>&1) -join " ").Trim()
                    $sdSetCode = $LASTEXITCODE
                }
                finally {
                    $ErrorActionPreference = $prevEap
                }
                if ($sdSetCode -ne 0) {
                    throw "sc.exe sdset failed for Team118-DsCompanion (exit $sdSetCode): $sdSetOut"
                }
                Write-Host "       Granted Interactive Users start/stop/query permission on Team118-DsCompanion." -ForegroundColor DarkGray
            }
            else {
                Write-Host "       Interactive Users ACE already present on Team118-DsCompanion." -ForegroundColor DarkGray
            }
        }
    }
}

$EmergencyStopScript = Join-Path $DeployDir "ds-emergency-stop.ps1"
$StartCompanionScript = Join-Path $DeployDir "ds-start-companion.ps1"

if ($CreateDesktopShortcuts -and $isWinPlatform) {
    Invoke-Step "Create Desktop shortcuts (Emergency Stop & Start)" {
        $Desktop = [Environment]::GetFolderPath("Desktop")
        $stopArgs = "-InstallRoot " + (Format-Win32Arg $InstallRootClean)
        $startArgs = "-InstallRoot " + (Format-Win32Arg $InstallRootClean) + " -DataRoot " + (Format-Win32Arg $DataRootClean)
        New-PowerShellShortcut -Directory $Desktop -Name "STOP Team 118 MARS (Emergency)" -ScriptPath $EmergencyStopScript -Arguments $stopArgs -Description "Emergency stop Team 118 MARS Driver Station Companion" -IconLocation "shell32.dll,27"
        New-PowerShellShortcut -Directory $Desktop -Name "START Team 118 MARS (Driver Station)" -ScriptPath $StartCompanionScript -Arguments $startArgs -Description "Start Team 118 MARS Driver Station Companion" -IconLocation "shell32.dll,137"
    }
}

if ($CreateStartMenuShortcuts -and $isWinPlatform) {
    Invoke-Step "Create Start Menu shortcuts (Team 118 MARS)" {
        $StartPrograms = [Environment]::GetFolderPath("Programs")
        $MenuDir = Join-Path $StartPrograms "Team 118 MARS"
        $stopArgs = "-InstallRoot " + (Format-Win32Arg $InstallRootClean)
        $startArgs = "-InstallRoot " + (Format-Win32Arg $InstallRootClean) + " -DataRoot " + (Format-Win32Arg $DataRootClean)
        $rootPairArgs = "-InstallRoot " + (Format-Win32Arg $InstallRootClean) + " -DataRoot " + (Format-Win32Arg $DataRootClean)
        New-PowerShellShortcut -Directory $MenuDir -Name "STOP Team 118 MARS (Emergency)" -ScriptPath $EmergencyStopScript -Arguments $stopArgs -Description "Emergency stop Team 118 MARS Driver Station Companion" -IconLocation "shell32.dll,27"
        New-PowerShellShortcut -Directory $MenuDir -Name "START Team 118 MARS (Driver Station)" -ScriptPath $StartCompanionScript -Arguments $startArgs -Description "Start Team 118 MARS Driver Station Companion" -IconLocation "shell32.dll,137"
        New-FolderShortcut -Directory $MenuDir -Name "Open 2027 DS Log Folder" -FolderPath $DsLogDir -Description "Open 2027 FIRST Driver Station logs folder"

        $updateScript = Join-Path $DeployDir "update.ps1"
        if (Test-Path $updateScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Update to Latest Release" -ScriptPath $updateScript -Arguments ("-Role DriverStation " + $rootPairArgs) -Description "Update Driver Station Companion to latest GitHub release"
        }
        $wizardScript = Join-Path $DeployDir "install.ps1"
        if (Test-Path $wizardScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Setup Wizard & Reconfigure" -ScriptPath $wizardScript -Arguments $rootPairArgs -Description "Re-run Team 118 setup wizard"
        }
        $verifyScript = Join-Path $DeployDir "verify-node.ps1"
        if (Test-Path $verifyScript) {
            $WshShell = New-Object -ComObject WScript.Shell
            $sc = $WshShell.CreateShortcut((Join-Path $MenuDir "Run Health Check.lnk"))
            $sc.TargetPath = "powershell.exe"
            $sc.Arguments = "-NoExit -NoProfile -ExecutionPolicy Bypass -File " + (Format-Win32Arg $verifyScript) + " -Role DriverStation -Port 0 " + $rootPairArgs
            $sc.Description = "Run Team 118 Driver Station health verification"
            $sc.Save()
        }
        $uninstallScript = Join-Path $DeployDir "uninstall.ps1"
        if (Test-Path $uninstallScript) {
            New-PowerShellShortcut -Directory $MenuDir -Name "Uninstall Team 118 MARS" -ScriptPath $uninstallScript -Arguments $rootPairArgs -Description "Uninstall Team 118 MARS services and shortcuts"
        }
    }
}

if ($script:OptionalFailures.Count -gt 0) {
    Write-Host "`nDriver Station provisioning finished with $($script:OptionalFailures.Count) optional step(s) skipped:" -ForegroundColor Yellow
    foreach ($f in $script:OptionalFailures) { Write-Host "  - $f" -ForegroundColor Yellow }
    exit 1
}

Write-Host "`nDriver Station provisioning finished." -ForegroundColor Green
