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
    [string]$PitIp = "",
    [bool]$EnableRclone = $true,
    [string]$RcloneRemote = "team118-gdrive:",
    [string]$RcloneRootFolder = "FRC_MatchData",
    # Absolute rclone.exe path resolved by the wizard (the service runs as LocalSystem and
    # cannot see the installer's user PATH). Empty means "rely on PATH".
    [string]$RcloneExe = "",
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
    [switch]$SkipDashboardAutoLaunch,
    # Replace the adapter's IP settings instead of adding the 10.TE.AM.x address as an alias.
    [switch]$ReplaceAddress,
    # Only the install/reconfigure path wants a warning when no NIC was chosen; the update
    # fast path leaves the machine's networking alone and must stay quiet.
    [switch]$WarnMissingNic,
    [string]$ConfigOverridesJson = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if (-not $PitIp) {
    $PitIp = "10.$([math]::Floor($TeamNumber / 100)).$($TeamNumber % 100).240"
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
        adapter          = $AdapterName
        dhcp             = [string]$dhcp
        addresses        = $addresses
        gateways         = $gateways
        dns_servers      = $dnsServers
        configured_static = $StaticIp
        saved_at         = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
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

# Auto-resolve rclone.exe from standardized install paths so direct provisioner runs
# and install.ps1's Update-Only fast path find it without needing -RcloneExe.
if (-not $RcloneExe) {
    foreach ($rcloneProbe in @(
        (Join-Path $InstallRoot "current\bin\rclone.exe"),
        (Join-Path $DataRoot "bin\rclone.exe")
    )) {
        if (Test-Path $rcloneProbe) {
            $RcloneExe = $rcloneProbe
            break
        }
    }
}

function Find-AdvantageScopeExe {
    $candidates = @()
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\AdvantageScope\AdvantageScope.exe")
    }
    if ($env:ProgramFiles) {
        $candidates += (Join-Path $env:ProgramFiles "AdvantageScope\AdvantageScope.exe")
    }
    if (${env:ProgramFiles(x86)}) {
        $candidates += (Join-Path ${env:ProgramFiles(x86)} "AdvantageScope\AdvantageScope.exe")
    }
    $wpilibRoot = "C:\Users\Public\wpilib"
    if (Test-Path $wpilibRoot) {
        $yearDirs = Get-ChildItem -Path $wpilibRoot -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
        foreach ($yd in $yearDirs) {
            $candidates += (Join-Path $yd.FullName "AdvantageScope\AdvantageScope.exe")
        }
    }
    if (Test-Path "C:\Users") {
        $skip = @("Public", "Default", "Default User", "All Users")
        $userDirs = Get-ChildItem -Path "C:\Users" -Directory -ErrorAction SilentlyContinue | Where-Object { $skip -notcontains $_.Name }
        foreach ($ud in $userDirs) {
            $candidates += (Join-Path $ud.FullName "AppData\Local\Programs\AdvantageScope\AdvantageScope.exe")
            $candidates += (Join-Path $ud.FullName "AppData\Local\AdvantageScope\AdvantageScope.exe")
        }
    }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) { return $c }
    }
    return ""
}

if (-not $AdvantageScopeExe) {
    $AdvantageScopeExe = Find-AdvantageScopeExe
}

Invoke-Step "Create $InstallRoot, $DataRoot, $LogsDir, $PitDataDir, $ArchiveRoot" {
    foreach ($d in @($InstallRoot, $DataRoot, $LogsDir, $PitDataDir, $ArchiveRoot)) {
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
    $cartHubYamlVal = if ($CartHubUrl) { "`"$CartHubUrl`"" } else { "null" }
    $ascopeYamlVal = if ($AdvantageScopeExe) { "`"$($AdvantageScopeExe -replace '\\', '\\')`"" } else { "null" }
    $rcloneEnabledStr = if ($EnableRclone) { "true" } else { "false" }
    $allowedCartsYaml = if ($AllowedCartHosts.Count -gt 0) {
        "`n" + (($AllowedCartHosts | ForEach-Object { "  - $_" }) -join "`n")
    } else {
        " []"
    }
    $rcloneExeVal = if ($RcloneExe) { $RcloneExe } else { "rclone" }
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
rclone_executable: $rcloneExeVal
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
    # Still point the kept config at the binary the wizard resolved, otherwise the service
    # keeps looking for a bare "rclone" that is not on the LocalSystem PATH.
    if ($RcloneExe) {
        $cfgText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
        $needsRcloneMigration = $true
        if ($cfgText -match '(?m)^rclone_executable\s*:\s*"?([^"\r\n#]+)"?') {
            $currentRclone = $Matches[1].Trim()
            $needsRcloneMigration = (-not $currentRclone) -or ($currentRclone -eq "rclone") -or (-not (Test-Path $currentRclone))
        }
        if ($needsRcloneMigration) {
            Invoke-Step "Update rclone_executable in $ConfigPath" {
                if ($cfgText -match '(?m)^rclone_executable\s*:') {
                    $patched = [regex]::Replace($cfgText, '(?m)^rclone_executable\s*:.*$', { param($m) "rclone_executable: $RcloneExe" })
                }
                else {
                    $patched = $cfgText.TrimEnd() + "`nrclone_executable: $RcloneExe`n"
                }
                [System.IO.File]::WriteAllText($ConfigPath, $patched, (New-Object System.Text.UTF8Encoding($false)))
            }
        }
    }
    if ($AdvantageScopeExe) {
        $cfgText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
        $needsAscopeMigration = $true
        if ($cfgText -match '(?m)^advantagescope_exe\s*:\s*"?([^"\r\n#]+)"?') {
            $currentAscope = $Matches[1].Trim() -replace '\\\\', '\'
            $needsAscopeMigration = (-not $currentAscope) -or ($currentAscope -eq "null") -or (-not (Test-Path $currentAscope))
        }
        if ($needsAscopeMigration) {
            Invoke-Step "Update advantagescope_exe in $ConfigPath" {
                $ascopeYamlVal = "`"$($AdvantageScopeExe -replace '\\', '\\')`""
                if ($cfgText -match '(?m)^advantagescope_exe\s*:') {
                    $patched = [regex]::Replace($cfgText, '(?m)^advantagescope_exe\s*:.*$', { param($m) "advantagescope_exe: $ascopeYamlVal" })
                }
                else {
                    $patched = $cfgText.TrimEnd() + "`nadvantagescope_exe: $ascopeYamlVal`n"
                }
                [System.IO.File]::WriteAllText($ConfigPath, $patched, (New-Object System.Text.UTF8Encoding($false)))
            }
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

function Test-RcloneConfigHasSection {
    param(
        [string]$Path,
        [string]$Section = ""
    )
    if (-not $Path -or -not (Test-Path $Path -PathType Leaf)) { return $false }
    try {
        $text = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
        if ($Section) {
            $pat = "(?m)^\[" + [regex]::Escape($Section) + "\]\s*$"
        }
        else {
            $pat = "(?m)^\[[^\]\r\n]+\]\s*$"
        }
        return [bool]($text -match $pat)
    }
    catch {
        return $false
    }
}

function Find-LegacyRcloneConfig {
    param(
        [string]$TargetSection,
        [string]$ExcludePath
    )
    $candidates = @()
    if ($env:APPDATA) {
        $candidates += (Join-Path $env:APPDATA "rclone\rclone.conf")
    }
    if ($env:USERPROFILE) {
        $candidates += (Join-Path $env:USERPROFILE ".config\rclone\rclone.conf")
    }
    $candidates += "C:\Windows\System32\config\systemprofile\AppData\Roaming\rclone\rclone.conf"
    $candidates += "C:\Windows\System32\config\systemprofile\.config\rclone\rclone.conf"
    if (Test-Path "C:\Users") {
        $skipUsers = @("Public", "Default", "Default User", "All Users")
        $userDirs = Get-ChildItem -Path "C:\Users" -Directory -ErrorAction SilentlyContinue | Where-Object { $skipUsers -notcontains $_.Name }
        foreach ($ud in $userDirs) {
            $candidates += (Join-Path $ud.FullName "AppData\Roaming\rclone\rclone.conf")
            $candidates += (Join-Path $ud.FullName ".config\rclone\rclone.conf")
        }
    }

    $seen = @{}
    $uniqueCandidates = @()
    foreach ($cand in $candidates) {
        if (-not $cand) { continue }
        $norm = $cand.Trim()
        if ($ExcludePath -and ($norm -ieq $ExcludePath.Trim())) { continue }
        $key = $norm.ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        if (Test-Path $norm -PathType Leaf) {
            $uniqueCandidates += $norm
        }
    }

    if ($TargetSection) {
        foreach ($cand in $uniqueCandidates) {
            if (Test-RcloneConfigHasSection -Path $cand -Section $TargetSection) {
                return $cand
            }
        }
    }
    foreach ($cand in $uniqueCandidates) {
        if (Test-RcloneConfigHasSection -Path $cand -Section "") {
            return $cand
        }
    }
    return ""
}

# Standardize legacy v1.2.0 per-user or systemprofile rclone.conf into DataRoot\rclone.conf
# so the LocalSystem Pit Agent service can always find its Google Shared Drive token.
$effectiveRcloneEnabled = [bool]$EnableRclone
$effectiveRcloneRemote = $RcloneRemote
$explicitRcloneCfg = ""
if (Test-Path $ConfigPath -PathType Leaf) {
    try {
        $effectiveCfgText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8)
        if ($effectiveCfgText -match '(?m)^rclone_enabled\s*:\s*(true|false)\b') {
            $effectiveRcloneEnabled = ($Matches[1].ToLowerInvariant() -eq "true")
        }
        if ($effectiveCfgText -match '(?m)^rclone_remote\s*:\s*"?([^"\r\n#]+)"?') {
            $parsedRemote = $Matches[1].Trim()
            if ($parsedRemote -and $parsedRemote -ne "null") {
                $effectiveRcloneRemote = $parsedRemote
            }
        }
        if ($effectiveCfgText -match '(?m)^rclone_config_file\s*:\s*"?([^"\r\n#]+)"?') {
            $parsedCfgFile = $Matches[1].Trim()
            if ($parsedCfgFile -and $parsedCfgFile -ne "null") {
                $explicitRcloneCfg = $parsedCfgFile
            }
        }
    }
    catch {}
}

if ($effectiveRcloneEnabled -and (-not $explicitRcloneCfg) -and ($effectiveRcloneRemote -notmatch '(?i)^local:')) {
    $effectiveRemoteSection = (($effectiveRcloneRemote -split ':')[0]).Trim()
    if (-not $effectiveRemoteSection) { $effectiveRemoteSection = "team118-gdrive" }
    $rcloneCfgDst = Join-Path $DataRoot "rclone.conf"
    if (-not (Test-RcloneConfigHasSection -Path $rcloneCfgDst -Section "")) {
        $legacyRcloneCfg = Find-LegacyRcloneConfig -TargetSection $effectiveRemoteSection -ExcludePath $rcloneCfgDst
        if ($legacyRcloneCfg) {
            Invoke-Step "Migrate legacy rclone.conf to $rcloneCfgDst" {
                Copy-Item -Path $legacyRcloneCfg -Destination $rcloneCfgDst -Force
            }
        }
    }
    if (-not (Test-RcloneConfigHasSection -Path $rcloneCfgDst -Section $effectiveRemoteSection)) {
        $rcloneHintBin = if ($RcloneExe) { "`"$RcloneExe`"" } else { "rclone" }
        Write-Warning "Google Shared Drive remote '$effectiveRemoteSection' is not configured in $rcloneCfgDst. Run: $rcloneHintBin config --config `"$rcloneCfgDst`""
    }
}

if (-not $SkipPower) {
    if ($IsAdmin) {
        Invoke-Step -Optional "Disable sleep and USB selective suspend on Pit PC" {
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
        Invoke-Step -Optional "Ensure Firewall rule for mDNS discovery (UDP 5353)" {
            # A new/re-plugged LAN is classified Public by Windows, which would silently block
            # a Private,Domain-only rule and stop the Pit from seeing Cart Hub announcements.
            # Match every profile; bind to the pit adapter when one was chosen.
            $existing = @(Get-NetFirewallRule -DisplayName "Team118-PitAgent-mDNS" -ErrorAction SilentlyContinue)
            if (-not $PitNicName -and ($existing | Where-Object { [string]$_.Profile -match "Any" })) {
                # Never downgrade an existing -Profile Any rule back to Private,Domain when NIC alias is omitted on reconfigure.
            }
            else {
                $ruleArgs = @{
                    DisplayName = "Team118-PitAgent-mDNS"
                    Direction   = "Inbound"
                    Protocol    = "UDP"
                    LocalPort   = 5353
                    Action      = "Allow"
                    Profile     = if ($PitNicName) { @("Any") } else { @("Private", "Domain") }
                }
                if ($PitNicName) { $ruleArgs["InterfaceAlias"] = $PitNicName }
                $existing | Remove-NetFirewallRule -ErrorAction SilentlyContinue
                New-NetFirewallRule @ruleArgs | Out-Null
            }
        }
    }
    else {
        Write-Host "[SKIP] Firewall rule requires Administrator privileges." -ForegroundColor DarkGray
    }
}

if (-not $SkipSsh -and $IsAdmin) {
    # Add-WindowsCapability pulls the OpenSSH Feature-on-Demand from Windows Update, so this
    # legitimately fails on an offline pit PC (0x80240438). It must not abort provisioning.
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

Write-Host "`nChecking Pit external tools:"
# Report the binary the service will actually run: when the wizard resolved an absolute path
# (because the LocalSystem service cannot see a user's PATH) a bare Get-Command would lie.
foreach ($tool in @("rclone")) {
    $probe = if ($tool -eq "rclone" -and $RcloneExe) { $RcloneExe } else { $tool }
    $found = Get-Command $probe -ErrorAction SilentlyContinue
    if ($null -ne $found) {
        Write-Host "  [OK] $tool -> $($found.Source)" -ForegroundColor Green
    }
    else {
        Write-Warning "  [MISSING] $tool not found. Install with: winget install Rclone.Rclone (or copy rclone.exe to C:\ProgramData\Team118\bin and set rclone_executable in the config)"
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
            $xmlBody = [System.IO.File]::ReadAllText($WinSwXmlSrc, [System.Text.Encoding]::UTF8)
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
            $wrapperPath = Join-Path $InstallRoot "run-pitagent.ps1"
            $wrapperBody = @"
`$env:PYTHONUNBUFFERED = "1"
`$env:PATH = "$CurrentBin;" + `$env:PATH
`$env:RCLONE_CONFIG = "$DataRoot\rclone.conf"
& "$pyExe" -m pit_agent.app --config "$ConfigPath"
exit `$LASTEXITCODE
"@
            [System.IO.File]::WriteAllText($wrapperPath, $wrapperBody, (New-Object System.Text.UTF8Encoding($false)))
            $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wrapperPath`"" -WorkingDirectory $CurrentDir
            # A headless pit PC has to start uploading without anyone logging in.
            $trigger = if ($IsAdmin) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn }
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
            $taskParams = @{
                TaskName    = "Team118-PitAgent"
                Action      = $action
                Trigger     = $trigger
                Settings    = $settings
                Description = "Team 118 FRC Pit Sync & Google Shared Drive Uploader"
                Force       = $true
            }
            if ($IsAdmin) {
                $taskParams["Principal"] = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
            }
            Register-ScheduledTask @taskParams | Out-Null
        }
    }
}

$DashboardUrl = "http://127.0.0.1:$DashboardPort"
$DashboardLauncher = Join-Path $DataRoot "launch-pit-dashboard.ps1"
if (-not $SkipDashboardAutoLaunch) {
    Invoke-Step "Register Pit Dashboard auto-launch task (Team118-PitDashboard)" {
        $launcherBody = @"
`$ErrorActionPreference = "SilentlyContinue"
`$url = "http://127.0.0.1:$DashboardPort"
`$healthUrl = "`$url/api/health"
for (`$i = 0; `$i -lt 30; `$i++) {
    try {
        `$resp = Invoke-WebRequest -Uri `$healthUrl -UseBasicParsing -TimeoutSec 2
        if (`$resp.StatusCode -eq 200) { break }
    }
    catch {}
    Start-Sleep -Seconds 1
}
`$browserCandidates = @(
    "`${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "`$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "`$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "`$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
)
`$browser = `$browserCandidates | Where-Object { `$_ -and (Test-Path `$_) } | Select-Object -First 1
if (-not `$browser) {
    `$cmd = Get-Command msedge, chrome -ErrorAction SilentlyContinue | Select-Object -First 1
    if (`$cmd) { `$browser = `$cmd.Source }
}
if (`$browser) {
    Start-Process -FilePath `$browser -ArgumentList "--app=`$url"
}
else {
    Start-Process `$url
}
"@
        [System.IO.File]::WriteAllText($DashboardLauncher, $launcherBody, (New-Object System.Text.UTF8Encoding($false)))
        $dashAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$DashboardLauncher`""
        $dashTrigger = New-ScheduledTaskTrigger -AtLogOn
        $dashSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName "Team118-PitDashboard" -Action $dashAction -Trigger $dashTrigger -Settings $dashSettings -Description "Team 118 Pit Sync Dashboard Auto-Launch" -Force | Out-Null
    }
}
$DeployDir = Join-Path $CurrentDir "deploy"

if ($CreateDesktopShortcuts) {
    Invoke-Step "Create Desktop shortcuts (Pit Dashboard & Match Archive)" {
        $Desktop = [Environment]::GetFolderPath("Desktop")
        New-AppUrlShortcut -Directory $Desktop -Name "Team 118 Pit Dashboard" -Url $DashboardUrl -Description "Open Team 118 Pit Sync Dashboard"
        New-FolderShortcut -Directory $Desktop -Name "Team 118 Match Archive" -FolderPath $ArchiveRoot -Description "Open local FRC match telemetry & video archive"
    }
}

if ($CreateStartMenuShortcuts) {
    Invoke-Step "Create Start Menu shortcuts (Team 118 MARS)" {
        $StartPrograms = [Environment]::GetFolderPath("Programs")
        $MenuDir = Join-Path $StartPrograms "Team 118 MARS"
        New-AppUrlShortcut -Directory $MenuDir -Name "Pit Sync Dashboard" -Url $DashboardUrl -Description "Open Team 118 MARS Pit Sync Dashboard"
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
            New-PowerShellShortcut -Directory $MenuDir -Name "Uninstall Team 118 MARS" -ScriptPath $uninstallScript -Arguments "-InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`"" -Description "Uninstall Team 118 MARS services and shortcuts"
        }
    }
}

# Pit LAN addressing (Admin only).
# Runs LAST on purpose: changing an adapter's address can remove internet access, which would
# otherwise break the Windows Update / winget steps above. Set-TeamLanAddress (deploy/lan-address.ps1)
# owns the policy: add 10.TE.AM.x without losing the DHCP gateway/DNS, verify the internet, and
# roll back rather than leave this PC isolated. On Windows builds that cannot hold DHCP and a
# secondary address together it pins the current LAN lease as static so both still work.
if ($PitNicName) {
    if ($IsAdmin) {
        $LanHelper = Join-Path $DeployDir "lan-address.ps1"
        if (-not (Test-Path $LanHelper)) { $LanHelper = Join-Path $PSScriptRoot "lan-address.ps1" }
        if (-not (Test-Path $LanHelper)) { throw "lan-address.ps1 not found next to $PSCommandPath" }
        . $LanHelper

        Invoke-Step -Optional "Configure Pit Ethernet '$PitNicName' to $PitIp/24 (keeping internet access)" {
            $hadDefaultRoute = @(Get-NetRoute -InterfaceAlias $PitNicName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue).Count -gt 0
            Write-NetworkBackup -AdapterName $PitNicName -StaticIp $PitIp
            $backup = $null
            $backupPath = Join-Path $DataRoot "network-backup.json"
            if (Test-Path $backupPath) { try { $backup = Get-Content -Path $backupPath -Raw | ConvertFrom-Json } catch { $backup = $null } }

            $statePath = Join-Path $DataRoot "network-state.json"
            $lan = Set-TeamLanAddress -AdapterName $PitNicName -TeamIp $PitIp -PrefixLength 24 -Backup $backup -StatePath $statePath -ReplaceAddress:$ReplaceAddress
            Write-TeamLanState -Path $statePath -Result $lan
            Set-NetConnectionProfile -InterfaceAlias $PitNicName -NetworkCategory Private -ErrorAction SilentlyContinue

            switch ($lan.Mode) {
                "already" { Write-Host "       $($lan.Detail)." -ForegroundColor DarkGray }
                "alias"   { Write-Host "       $($lan.Detail)." -ForegroundColor Green }
                "repaired" { Write-Host "       $($lan.Detail)." -ForegroundColor Green }
                "team-only" {
                    Write-Host "       $($lan.Detail)." -ForegroundColor DarkGray
                }
                "pinned"  {
                    Write-Host "       $($lan.Detail)." -ForegroundColor Yellow
                    Write-Host "       DHCP is now off on '$PitNicName': $($lan.LanIp) is static. Reserve that address" -ForegroundColor Yellow
                    Write-Host "       for this PC in the lab/router DHCP server so it can never be handed to another device." -ForegroundColor Yellow
                }
                "replaced" {
                    Write-Warning "'$PitNicName' now has only $PitIp/24: this PC has no internet, so Google Drive uploads pause until you restore it."
                    Write-Host "       Undo: netsh interface ipv4 set address name=`"$PitNicName`" source=dhcp" -ForegroundColor Yellow
                }
                default {
                    # 'rolled-back' and 'failed' reach here on purpose: the internet must never
                    # be left broken, so this optional step fails loudly instead of passing.
                    if ($hadDefaultRoute) {
                        Write-Warning "'$PitNicName' no longer carries this PC's default route: $($lan.Detail)"
                    }
                    throw "Pit LAN addressing failed ($($lan.Mode)): $($lan.Detail)"
                }
            }
        }
    }
    else {
        Write-Warning "Skipping NIC configuration for '$PitNicName' (requires Administrator privileges)."
    }
}
elseif ($WarnMissingNic) {
    Write-Warning "Pit LAN address NOT configured: this PC has no $PitIp/24 address, so anything on the 10.TE.AM.0/24 wired network (Cart, switch) is unreachable from it."
    Write-Host "       Add it now (keeps internet) by re-running the wizard and picking the adapter, or from deploy/lan-address.ps1:" -ForegroundColor Yellow
    Write-Host "         Set-TeamLanAddress -AdapterName '<adapter name>' -TeamIp $PitIp" -ForegroundColor Yellow
}

if ($script:OptionalFailures.Count -gt 0) {
    Write-Host "`nPit Station provisioning finished with $($script:OptionalFailures.Count) optional step(s) skipped:" -ForegroundColor Yellow
    foreach ($f in $script:OptionalFailures) { Write-Host "  - $f" -ForegroundColor Yellow }
    Write-Host "The Pit Agent service and shortcuts were still installed. Fix the items above and re-run the wizard." -ForegroundColor DarkGray
    exit 1
}

Write-Host "`nPit Station provisioning finished." -ForegroundColor Green
