<#
.SYNOPSIS
Automated preflight verification checklist for a deployed Team 118 Cart Hub or Pit Station node.
Distinguishes critical core checks (exit code 1) from optional advisory warnings unless -Strict is passed.
Windows PowerShell 5.1 compatible.
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Cart", "Pit", "Debrief", "FieldRecorder", "DriverStation")]
    [string]$Role,
    [int]$Port = 0,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$ArchiveRoot = "C:\FRC_MatchData",
    [int]$TeamNumber = 0,
    [switch]$Strict,
    [switch]$Json
)

$ErrorActionPreference = "Stop"

if ($Port -eq 0) {
    $Port = switch ($Role) {
        "Cart" { 8080 }
        "Debrief" { 8095 }
        "FieldRecorder" { 1185 }
        "DriverStation" { 0 }
        default { 8090 }
    }
}
if (-not $PSBoundParameters.ContainsKey("ArchiveRoot")) {
    if ($Role -eq "Debrief") {
        $ArchiveRoot = "C:\FRC_DebriefData"
        $cfgEarlyPath = Join-Path $DataRoot "debrief-config.yaml"
    }
    elseif ($Role -eq "FieldRecorder") {
        $ArchiveRoot = "C:\FRC_FieldFootage"
        $cfgEarlyPath = ""
        $frCfgEarly = Join-Path $DataRoot "field-recorder-config.json"
        if (Test-Path $frCfgEarly) {
            try {
                $frObj = ([System.IO.File]::ReadAllText($frCfgEarly, [System.Text.Encoding]::UTF8)).TrimStart([char]0xFEFF) | ConvertFrom-Json
                if ($frObj.dataDir) { $ArchiveRoot = [string]$frObj.dataDir }
            }
            catch {}
        }
    }
    elseif ($Role -eq "DriverStation") {
        $cfgEarlyPath = ""
    }
    elseif ($Role -eq "Pit") {
        $cfgEarlyPath = Join-Path $DataRoot "pit-config.yaml"
    }
    else {
        $cfgEarlyPath = ""
    }
    if ($cfgEarlyPath -and (Test-Path $cfgEarlyPath)) {
        try {
            $earlyRaw = Get-Content -Path $cfgEarlyPath -Raw
            $parsedEarlyArchive = ""
            if ($earlyRaw -match '(?m)^\s*archive_root\s*:\s*"([^"\r\n]*)"') {
                $parsedEarlyArchive = ($Matches[1].Trim()) -replace '\\\\', '\'
            }
            elseif ($earlyRaw -match "(?m)^\s*archive_root\s*:\s*'([^'\r\n]*)'") {
                $parsedEarlyArchive = $Matches[1].Trim()
            }
            elseif ($earlyRaw -match '(?m)^\s*archive_root\s*:\s*([^\r\n#]+)') {
                $parsedEarlyArchive = $Matches[1].Trim()
            }
            if ($parsedEarlyArchive -and $parsedEarlyArchive -ne "null") {
                $ArchiveRoot = $parsedEarlyArchive
            }
        }
        catch {}
    }
}

$Checks = @()
$CriticalFailures = 0
$Warnings = 0

# Shared network policy helpers - the same file the provisioners use, so the health check
# judges the adapter with the identical DHCP/gateway/DNS logic that configured it.
$LanHelper = Join-Path (Split-Path -Parent $PSCommandPath) "lan-address.ps1"
if (Test-Path $LanHelper) { . $LanHelper }

function Add-Check {
    param(
        [string]$Name,
        [bool]$Passed,
        [string]$Detail,
        [bool]$Critical = $true
    )
    $status = if ($Passed) { "PASS" } elseif ($Critical -or $Strict) { "FAIL" } else { "WARN" }
    $script:Checks += [PSCustomObject]@{
        Check    = $Name
        Status   = $status
        Passed   = $Passed
        Critical = $Critical
        Detail   = $Detail
    }
    if ($status -eq "FAIL") {
        $script:CriticalFailures++
    }
    elseif ($status -eq "WARN") {
        $script:Warnings++
    }
}

function Find-ToolPath {
    param([string]$ExeName)
    # Get-Command resolves bare names on PATH and also accepts an absolute path.
    $cmd = Get-Command $ExeName -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) { return $cmd.Source }
    $fileName = if ($ExeName -match "\.exe$") { $ExeName } else { "$ExeName.exe" }
    # The service runs as LocalSystem, so tools the wizard installed outside this session's
    # PATH (bundled bin, ProgramData, WinGet links) are still valid - probe those dirs so this
    # check reports what the service actually sees instead of "not on PATH".
    $dirs = @(
        (Join-Path $InstallRoot "current\bin"),
        (Join-Path $DataRoot "bin"),
        (Join-Path $DataRoot "platform-tools"),
        # Machine-scope winget links live under Program Files; user-scope under the profile.
        (Join-Path $env:ProgramFiles "WinGet\Links"),
        "C:\ProgramData\Microsoft\WinGet\Links",
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links")
    )
    foreach ($dir in $dirs) {
        if ($dir -and (Test-Path (Join-Path $dir $fileName))) { return (Join-Path $dir $fileName) }
    }
    return ""
}

# Show installed release info if available
$ManifestPath = Join-Path (Join-Path $InstallRoot "current") "release-manifest.json"
$InstalledVersion = "unknown"
$ExpectedVersion = ""
if (Test-Path $ManifestPath) {
    try {
        $m = Get-Content -Path $ManifestPath -Raw | ConvertFrom-Json
        $ExpectedVersion = [string]$m.version
        $InstalledVersion = "$($m.version) (git $($m.git_commit))"
    }
    catch {}
}

$ServiceName = switch ($Role) {
    "Cart" { "Team118-CartHub" }
    "Debrief" { "Team118-DebriefAgent" }
    "FieldRecorder" { "Team118-FieldRecorder" }
    "DriverStation" { "Team118-DsCompanion" }
    default { "Team118-PitAgent" }
}
$svcObj = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
$taskObj = Get-ScheduledTask -TaskName $ServiceName -ErrorAction SilentlyContinue
if ($null -ne $svcObj) {
    Add-Check -Name "Background Service ($ServiceName)" -Passed ($svcObj.Status -eq "Running") `
        -Detail "Status=$($svcObj.Status), StartType=$($svcObj.StartType)" -Critical $false
}
elseif ($null -ne $taskObj) {
    Add-Check -Name "Background Service ($ServiceName)" -Passed ($taskObj.State -eq "Running") `
        -Detail "Scheduled Task State=$($taskObj.State)" -Critical $false
}
else {
    Add-Check -Name "Background Service ($ServiceName)" -Passed $false `
        -Detail "neither Windows Service nor Scheduled Task '$ServiceName' is registered" -Critical $false
}

$tz = Get-TimeZone -ErrorAction SilentlyContinue
if ($null -ne $tz) {
    Add-Check -Name "System Clock / Timezone" -Passed $true -Critical $false `
        -Detail "$($tz.Id) (UTC$($tz.BaseUtcOffset))"
}

if ($Role -ne "DriverStation" -and $Port -gt 0) {
    $BaseUrl = "http://127.0.0.1:$Port"

    # 1. Core HTTP Health Endpoints (Critical)
    $HealthEndpoints = switch ($Role) {
        "Debrief" { @("/api/health", "/api/events") }
        "FieldRecorder" { @("/api/health", "/api/library") }
        default { @("/api/health", "/api/status") }
    }
    $LiveVersion = ""
    foreach ($ep in $HealthEndpoints) {
        try {
            $resp = Invoke-WebRequest -Uri ($BaseUrl + $ep) -UseBasicParsing -TimeoutSec 5
            Add-Check -Name ("HTTP " + $ep) -Passed ($resp.StatusCode -eq 200) -Detail ("HTTP " + $resp.StatusCode) -Critical $true
            if ($ep -eq "/api/health" -and $resp.Content) {
                try {
                    $hJson = $resp.Content | ConvertFrom-Json
                    if ($hJson.version) { $LiveVersion = [string]$hJson.version }
                }
                catch {}
            }
        }
        catch {
            Add-Check -Name ("HTTP " + $ep) -Passed $false -Detail $_.Exception.Message -Critical $true
        }
    }
    # Diagnostics bundle is advisory so older v1.3.1 Debrief laptops without it do not falsely fail.
    try {
        $diagResp = Invoke-WebRequest -Uri ($BaseUrl + "/api/diagnostics/bundle") -UseBasicParsing -TimeoutSec 5
        Add-Check -Name "HTTP /api/diagnostics/bundle" -Passed ($diagResp.StatusCode -eq 200) -Detail ("HTTP " + $diagResp.StatusCode) -Critical $false
    }
    catch {
        $diagStatus = $null
        try {
            if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
                $diagStatus = [int]$_.Exception.Response.StatusCode
            }
        }
        catch {}
        if ($diagStatus -eq 404) {
            Add-Check -Name "HTTP /api/diagnostics/bundle" -Passed $true -Detail "Not exposed on this version (HTTP 404; advisory)" -Critical $false
        }
        else {
            Add-Check -Name "HTTP /api/diagnostics/bundle" -Passed $false -Detail $_.Exception.Message -Critical $false
        }
    }
    if ($ExpectedVersion -and $LiveVersion) {
        $verMatch = ($LiveVersion.Trim() -eq $ExpectedVersion.Trim())
        Add-Check -Name "Service Version Match" -Passed $verMatch -Critical $true `
            -Detail $(if ($verMatch) { "running v$LiveVersion matches manifest v$ExpectedVersion" } else { "STALE PROCESS: running v$LiveVersion but manifest is v$ExpectedVersion" })
    }
}
elseif ($Role -eq "DriverStation") {
    # 1. Core Companion Artifacts & Runtime Imports (Critical, non-HTTP)
    $dsCfgPath = Join-Path $DataRoot "ds-config.yaml"
    Add-Check -Name "DS Companion Config" -Passed (Test-Path $dsCfgPath) -Critical $true `
        -Detail $(if (Test-Path $dsCfgPath) { $dsCfgPath } else { "Missing $dsCfgPath" })

    $dsPusherPath = Join-Path (Join-Path $InstallRoot "current") "tools\ds_log_pusher.py"
    Add-Check -Name "DS Log Pusher Script" -Passed (Test-Path $dsPusherPath) -Critical $true `
        -Detail $(if (Test-Path $dsPusherPath) { $dsPusherPath } else { "Missing $dsPusherPath" })

    $dsVenvPy = Join-Path (Join-Path $InstallRoot "current") "venv\Scripts\python.exe"
    if (Test-Path $dsVenvPy) {
        $currentDir = Join-Path $InstallRoot "current"
        $prevPyPath = $env:PYTHONPATH
        $prevEap = $ErrorActionPreference
        try {
            $env:PYTHONPATH = if ($prevPyPath) { "$currentDir;$prevPyPath" } else { $currentDir }
            $ErrorActionPreference = "Continue"
            $global:LASTEXITCODE = 0
            $importOut = (& $dsVenvPy -c "import tools.ds_log_pusher, httpx, frc_match_core" 2>&1 | Out-String).Trim()
            $importOk = ($LASTEXITCODE -eq 0)
            $importDetail = if ($importOk) { "tools.ds_log_pusher, httpx, frc_match_core imported cleanly" } else { "Python import failed (exit $LASTEXITCODE): $importOut" }
        }
        catch {
            $importOk = $false
            $importDetail = "Python import check failed: $($_.Exception.Message)"
        }
        finally {
            $ErrorActionPreference = $prevEap
            if ($null -eq $prevPyPath) {
                Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
            }
            else {
                $env:PYTHONPATH = $prevPyPath
            }
        }
        Add-Check -Name "DS Companion Python Imports" -Passed $importOk -Critical $true -Detail $importDetail
    }
    else {
        Add-Check -Name "DS Companion Python Imports" -Passed $false -Critical $true `
            -Detail "Missing venv Python at $dsVenvPy"
    }
}

# 2. Disk Space Check (Critical < 5 GB, Warn < 50 GB / < 25 GB on Debrief)
$CheckPath = if ($Role -in @("Cart", "DriverStation")) { $DataRoot } else { $ArchiveRoot }
if (-not (Test-Path $CheckPath)) { $CheckPath = "C:\" }
try {
    $driveRoot = ([IO.Path]::GetPathRoot((Resolve-Path $CheckPath).Path)).TrimEnd("\")
    $vol = Get-CimInstance -ClassName Win32_LogicalDisk -Filter ("DeviceID='" + $driveRoot + "'")
    $freeGb = [math]::Round($vol.FreeSpace / 1GB, 1)
    $warnFloor = if ($Role -eq "Debrief") { 20.0 } else { 50.0 }
    if ($freeGb -lt 5.0) {
        Add-Check -Name "Disk Free Space ($driveRoot)" -Passed $false -Detail ("$freeGb GB free (< 5 GB critical minimum)") -Critical $true
    }
    elseif ($freeGb -lt $warnFloor) {
        Add-Check -Name "Disk Free Space ($driveRoot)" -Passed $false -Detail ("$freeGb GB free (recommend >= $warnFloor GB for competition)") -Critical $false
    }
    else {
        Add-Check -Name "Disk Free Space ($driveRoot)" -Passed $true -Detail ("$freeGb GB free") -Critical $true
    }
}
catch {
    Add-Check -Name "Disk Free Space" -Passed $false -Detail $_.Exception.Message -Critical $false
}

# 3. LAN interconnect reporting (advisory)
# A missing 10.TE.AM.x address or a Public network profile is the usual reason two nodes
# "cannot see each other" even when both services are healthy - report both up front.
if ($TeamNumber -le 0) {
    $TeamNumber = 118
    $roleConfigPath = switch ($Role) {
        "Cart" { Join-Path $DataRoot "cart-config.yaml" }
        "Debrief" { Join-Path $DataRoot "debrief-config.yaml" }
        "FieldRecorder" { Join-Path $DataRoot "field-recorder-config.json" }
        "DriverStation" { Join-Path $DataRoot "ds-config.yaml" }
        default { Join-Path $DataRoot "pit-config.yaml" }
    }
    if ($Role -ne "FieldRecorder" -and (Test-Path $roleConfigPath)) {
        $roleCfgText = Get-Content -Path $roleConfigPath -Raw
        if ($roleCfgText -match '(?m)^\s*team_number\s*:\s*(\d+)') { $TeamNumber = [int]$Matches[1] }
    }
}
$teamPrefix = "10.$([math]::Floor($TeamNumber / 100)).$($TeamNumber % 100)"
$teamPrefixPattern = '^' + [regex]::Escape("$teamPrefix.")

$ipv4 = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike "127.*" })
$addrSummary = ($ipv4 | ForEach-Object { "$($_.InterfaceAlias)=$($_.IPAddress)/$($_.PrefixLength)" }) -join ", "
$hasTeamLan = @($ipv4 | Where-Object { $_.IPAddress -match $teamPrefixPattern }).Count -gt 0
if ($Role -in @("Debrief", "FieldRecorder", "DriverStation") -and -not $hasTeamLan) {
    $lanDetail = switch ($Role) {
        "Debrief" { "Undocked / dynamic USB-C Ethernet auto-config enabled (dock to Cart to bind $teamPrefix.x)" }
        "DriverStation" { "DHCP managed by FMS / Cart (no static IP configured by MARS)" }
        default { "Offline / standalone capture mode (optional static $teamPrefix.248/24 for Cart Hub LAN push)" }
    }
    Add-Check -Name "Robot/Cart LAN ($teamPrefix.x)" -Passed $true -Critical $false -Detail $lanDetail
}
else {
    Add-Check -Name "Robot/Cart LAN ($teamPrefix.x)" -Passed $hasTeamLan -Critical $false `
        -Detail $(if ($hasTeamLan) { $addrSummary } else { "no $teamPrefix.x address - this node cannot reach the other side over the pit/robot LAN (found: $addrSummary)" })
}

if ($Role -in @("Debrief", "FieldRecorder", "DriverStation")) {
    $fwAdvDetail = if ($Role -eq "DriverStation") {
        "Outbound-only companion (no local HTTP server or inbound firewall rules)"
    }
    else {
        "Loopback-only service (no inbound firewall rules required)"
    }
    Add-Check -Name "Network Profile (firewall)" -Passed $true -Critical $false -Detail $fwAdvDetail
}
else {
    $profiles = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue |
        Where-Object { $_.InterfaceAlias })
    $profileSummary = ($profiles | ForEach-Object { "$($_.InterfaceAlias)=$($_.NetworkCategory)" }) -join ", "
    $hasPrivate = @($profiles | Where-Object { $_.NetworkCategory -ne "Public" }).Count -gt 0
    $publicRuleOk = $false
    if (-not $hasPrivate) {
        try {
            $teamRules = @(Get-NetFirewallRule -DisplayName "Team118-*" -ErrorAction SilentlyContinue |
                Where-Object { $_.Enabled -eq "True" -and $_.Direction -eq "Inbound" -and $_.Action -eq "Allow" })
            if ($teamRules.Count -gt 0) {
                $allAllowPublic = $true
                foreach ($r in $teamRules) {
                    if ([string]$r.Profile -notmatch '\b(Any|Public)\b') {
                        $allAllowPublic = $false
                        break
                    }
                }
                $publicRuleOk = $allAllowPublic
            }
        }
        catch {}
    }
    $fwPassed = $hasPrivate -or $publicRuleOk
    $fwDetail = if ($hasPrivate) {
        $profileSummary
    }
    elseif ($publicRuleOk) {
        "all interfaces Public, but Team118-* firewall rules allow Public ($profileSummary)"
    }
    else {
        "every connected interface is Public, so the Cart Hub/mDNS rules are blocked until a profile is Private ($profileSummary)"
    }
    Add-Check -Name "Network Profile (firewall)" -Passed $fwPassed -Critical $false -Detail $fwDetail
}

# Internet reachability. Only Pit uploads match bundles to Google Shared Drive; Cart,
# Debrief, and FieldRecorder are intentionally air-gapped during competition so offline is healthy there.
$defaultRoute = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue) | Select-Object -First 1
$internetOk = $false
$internetDetail = "no default route on any adapter - Google Shared Drive uploads stay paused until this PC has internet"
if ($null -ne $defaultRoute) {
    if (Get-Command Test-TeamLanInternet -ErrorAction SilentlyContinue) {
        $internet = Test-TeamLanInternet -AdapterName $defaultRoute.InterfaceAlias -Gateway ([string]$defaultRoute.NextHop)
        $internetOk = [bool]$internet.Ok
        $internetDetail = "$($defaultRoute.InterfaceAlias) -> $($defaultRoute.NextHop): $($internet.Detail); DNS: $($internet.DnsDetail)"
    }
    else {
        $gatewayPing = [bool](Test-Connection -ComputerName ([string]$defaultRoute.NextHop) -Count 2 -Quiet -ErrorAction SilentlyContinue)
        $internetOk = $gatewayPing
        $internetDetail = "$($defaultRoute.InterfaceAlias) -> $($defaultRoute.NextHop) (gateway $(if ($gatewayPing) { "answers" } else { "does not answer" }))"
    }
}
if ($Role -in @("Cart", "Debrief", "FieldRecorder", "DriverStation") -and -not $internetOk) {
    Add-Check -Name "Internet Access (route + DNS)" -Passed $true -Critical $false `
        -Detail "Offline (expected for air-gapped $Role node)"
}
else {
    Add-Check -Name "Internet Access (route + DNS)" -Passed $internetOk -Critical $false -Detail $internetDetail
}

# What the installer did to this adapter, checked against the live NIC rather than trusted:
# a days-old 'pinned' record must not report PASS while the pinned gateway is dead.
$lanStatePath = Join-Path $DataRoot "network-state.json"
$lanState = $null
if (Get-Command Read-TeamLanState -ErrorAction SilentlyContinue) { $lanState = Read-TeamLanState -Path $lanStatePath }
if ($Role -eq "DriverStation") {
    $hasLanState = Test-Path $lanStatePath
    Add-Check -Name "LAN addressing mode" -Passed (-not $hasLanState) -Critical $false `
        -Detail $(if ($hasLanState) { "Unexpected $lanStatePath present on DriverStation (MARS must not modify DS NIC settings)" } else { "No network-state.json present (expected: FMS/Cart DHCP untouched by MARS)" })
}
elseif ($null -eq $lanState) {
    if ($Role -eq "Debrief") {
        Add-Check -Name "LAN addressing mode" -Passed $true -Critical $false `
            -Detail "Dynamic USB-C Ethernet auto-config (no static NIC recorded)"
    }
    elseif ($Role -eq "FieldRecorder") {
        Add-Check -Name "LAN addressing mode" -Passed $true -Critical $false `
            -Detail "Optional static IP not configured (offline-safe capture mode)"
    }
    else {
        Add-Check -Name "LAN addressing mode" -Passed $false -Critical $false `
            -Detail "not recorded ($lanStatePath is missing) - the setup wizard records what it did to the NIC; re-run it so this machine's addressing is auditable"
    }
}
else {
    $recordedOk = if (Get-Command Test-TeamLanStateHealthy -ErrorAction SilentlyContinue) { [bool](Test-TeamLanStateHealthy -State $lanState) } else { $true }
    $liveTeamPresent = @($ipv4 | Where-Object { $_.IPAddress -eq [string]$lanState.team_ip }).Count -gt 0
    $teamText = if ($liveTeamPresent) { "present" } else { "MISSING from the adapter" }
    $internetText = if ($internetOk) { "up" } else { "down" }
    $modeOk = $recordedOk -and $liveTeamPresent
    $modeDetail = "mode=$($lanState.mode); team=$($lanState.team_ip) ($teamText); lan=$($lanState.lan_ip); dhcp=$($lanState.dhcp); internet=$internetText; recorded $($lanState.recorded_at)"
    if ($lanState.mode -eq "pinned") {
        # Pinning is deliberate on this Windows build, but it only works while the pinned
        # gateway is alive; a dead pin looks exactly like "the venue has no internet".
        $modeOk = $modeOk -and $internetOk
        $modeDetail += " - reserve $($lanState.lan_ip) for this PC in the DHCP server"
        if (-not $internetOk) { $modeDetail += "; the pinned gateway is unreachable, so re-run the wizard on the internet wire to repair it" }
    }
    Add-Check -Name "LAN addressing mode" -Passed $modeOk -Critical $false -Detail $modeDetail
}

# 4. Role-specific checks
if ($Role -eq "Cart") {
    $upWireless = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -match "Wi-Fi|Wireless|Bluetooth" -or $_.InterfaceDescription -match "Wi-Fi|Wireless|Bluetooth|802\.11") -and $_.Status -eq "Up"
    }
    Add-Check -Name "FRC Radio Compliance (Wi-Fi/BT off)" -Passed ($null -eq $upWireless -or @($upWireless).Count -eq 0) -Detail $(if ($upWireless) { "Active wireless adapter detected (disable before competition)" } else { "All Wi-Fi/BT disabled or down" }) -Critical $false

    $ipRouter = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" -Name "IPEnableRouter" -ErrorAction SilentlyContinue).IPEnableRouter
    Add-Check -Name "IP Forwarding Off" -Passed ($null -eq $ipRouter -or $ipRouter -eq 0) -Detail ("IPEnableRouter=" + $(if ($null -eq $ipRouter) { "0 (default)" } else { $ipRouter })) -Critical $true

    try {
        $cartHttpRule = Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $cartHttpRule) {
            $ifaceFilter = $cartHttpRule | Get-NetFirewallInterfaceFilter -ErrorAction SilentlyContinue
            $ifaceList = if ($ifaceFilter -and $ifaceFilter.InterfaceAlias) { (@($ifaceFilter.InterfaceAlias) -join ", ") } else { "Any" }
            Add-Check -Name "Cart HTTP Firewall Scope" -Passed ($cartHttpRule.Enabled -eq "True") -Critical $false `
                -Detail "Enabled=$($cartHttpRule.Enabled), InterfaceAlias=$ifaceList"
        }
    }
    catch {}

    # Honour the absolute path the wizard wrote into the config (that is what the service
    # actually runs), then fall back to PATH / known tool dirs.
    $ffmpegSetting = "ffmpeg"
    $cartConfigPath = Join-Path $DataRoot "cart-config.yaml"
    if (Test-Path $cartConfigPath) {
        $cartCfgText = Get-Content -Path $cartConfigPath -Raw
        if ($cartCfgText -match '(?m)^\s*ffmpeg_executable\s*:\s*"?([^"\r\n#]+)"?') {
            $ffmpegSetting = $Matches[1].Trim()
        }
    }

    $adbPath = Find-ToolPath -ExeName "adb"
    $adbOk = $false
    $adbDetail = "adb not found (optional: Android media tablet USB offload)"
    if ($adbPath) {
        $adbDll = Join-Path (Split-Path -Parent $adbPath) "AdbWinApi.dll"
        if (-not (Test-Path $adbDll)) {
            $adbDetail = "$adbPath found, but AdbWinApi.dll is missing beside it"
        }
        else {
            $prevEap = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                $global:LASTEXITCODE = 0
                $adbVer = (& $adbPath version 2>$null | Select-Object -First 1)
                $adbOk = ($LASTEXITCODE -eq 0)
                $adbDetail = if ($adbOk) { "$adbPath ($adbVer)" } else { "$adbPath failed to run (exit $LASTEXITCODE)" }
            }
            catch {
                $adbDetail = "$adbPath failed to execute: $($_.Exception.Message)"
            }
            finally {
                $ErrorActionPreference = $prevEap
            }
        }
    }
    Add-Check -Name "ADB Binary" -Passed $adbOk -Detail $adbDetail -Critical $false

    $ffmpegPath = Find-ToolPath -ExeName $ffmpegSetting
    $ffmpegOk = $false
    $ffmpegDetail = "not found (configured as '$ffmpegSetting') - REQUIRED for Limelight .avi -> .mp4 conversion"
    if ($ffmpegPath) {
        $prevEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $global:LASTEXITCODE = 0
            $ffVer = (& $ffmpegPath -version 2>$null | Select-Object -First 1)
            $ffmpegOk = ($LASTEXITCODE -eq 0)
            $ffmpegDetail = if ($ffmpegOk) { "$ffmpegPath ($ffVer)" } else { "$ffmpegPath failed to run (exit $LASTEXITCODE)" }
        }
        catch {
            $ffmpegDetail = "$ffmpegPath failed to execute: $($_.Exception.Message)"
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
    }
    Add-Check -Name "ffmpeg Binary" -Passed $ffmpegOk -Detail $ffmpegDetail -Critical $false
}
elseif ($Role -eq "Debrief") {
    $debriefTeam = if ($TeamNumber -gt 0) { $TeamNumber } else { 118 }
    $debriefUnit = "1"
    $debriefIpSetting = ""
    $cartUrlSetting = ""
    $debriefConfigPath = Join-Path $DataRoot "debrief-config.yaml"
    if (Test-Path $debriefConfigPath) {
        $debriefCfgText = Get-Content -Path $debriefConfigPath -Raw
        if ($debriefCfgText -match '(?m)^\s*team_number\s*:\s*(\d+)') { $debriefTeam = [int]$Matches[1] }
        if ($debriefCfgText -match '(?m)^\s*unit_number\s*:\s*(\d+)') { $debriefUnit = $Matches[1] }
        if ($debriefCfgText -match '(?m)^\s*debrief_ip\s*:\s*"?([^"\r\n#]+)"?') { $debriefIpSetting = $Matches[1].Trim() }
        if ($debriefCfgText -match '(?m)^\s*cart_url\s*:\s*"?([^"\r\n#]+)"?') { $cartUrlSetting = $Matches[1].Trim() }
    }
    if (-not $cartUrlSetting -or $cartUrlSetting -eq "null") {
        $cartUrlSetting = "http://10.$([math]::Floor($debriefTeam / 100)).$($debriefTeam % 100).250:8080"
    }
    $cartUrlSetting = $cartUrlSetting.TrimEnd("/")

    Add-Check -Name "Debrief Unit Identity" -Passed $true -Critical $false `
        -Detail "Unit $debriefUnit (IP $debriefIpSetting; verify each ThinkPad uses a unique unit_number / .245-.247)"

    $edgeCandidates = @()
    if ($env:ProgramFiles) {
        $edgeCandidates += (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe")
    }
    if (${env:ProgramFiles(x86)}) {
        $edgeCandidates += (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe")
    }
    if ($env:LOCALAPPDATA) {
        $edgeCandidates += (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
    }
    if (${env:ProgramFiles(x86)}) {
        $edgeCandidates += (Join-Path ${env:ProgramFiles(x86)} "Microsoft\Edge\Application\msedge.exe")
    }
    if ($env:ProgramFiles) {
        $edgeCandidates += (Join-Path $env:ProgramFiles "Microsoft\Edge\Application\msedge.exe")
    }
    if ($env:LOCALAPPDATA) {
        $edgeCandidates += (Join-Path $env:LOCALAPPDATA "Microsoft\Edge\Application\msedge.exe")
    }
    $foundBrowser = $edgeCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    Add-Check -Name "Debrief Video Browser (Edge/Chrome)" -Passed ([bool]$foundBrowser) -Critical $false `
        -Detail $(if ($foundBrowser) { $foundBrowser } else { "No Chrome/Edge executable found for disconnect auto-open" })

    Add-Check -Name "Debrief Archive Directory" -Passed (Test-Path $ArchiveRoot) `
        -Detail $(if (Test-Path $ArchiveRoot) { $ArchiveRoot } else { "$ArchiveRoot does not exist yet (created on first sync)" }) -Critical $false

    try {
        $cartHealth = Invoke-RestMethod -Uri "$cartUrlSetting/api/health" -TimeoutSec 5
        Add-Check -Name "Cart Hub reachable" -Passed $true -Critical $false `
            -Detail "$cartUrlSetting -> v$($cartHealth.version)"
    }
    catch {
        Add-Check -Name "Cart Hub reachable" -Passed $false -Critical $false `
            -Detail "$cartUrlSetting unreachable (normal when undocked; dock via USB-C Ethernet to sync)"
    }

    # Check Hibernation disabled (parse ONLY the available sleep states section of powercfg /a)
    $hiberFile = "C:\hiberfil.sys"
    $hiberOff = -not (Test-Path $hiberFile)
    try {
        $pcfgA = & powercfg /a 2>$null | Out-String
        if ($pcfgA -match '(?i)Hibernation has not been enabled') {
            $hiberOff = $true
        }
        else {
            $availSection = ($pcfgA -split '(?i)not available on this system')[0]
            if ($availSection -match '(?i)\bHibernate\b') {
                $hiberOff = $false
            }
        }
    }
    catch {}
    Add-Check -Name "Hibernation Disabled" -Passed $hiberOff -Critical $false `
        -Detail $(if ($hiberOff) { "Hibernation off (instant wake on 15-min battery display timeout)" } else { "Hibernation enabled - run deploy/provision-debrief-win11.ps1 or powercfg /h off" })

    $upWireless = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -match "Wi-Fi|Wireless|Bluetooth" -or $_.InterfaceDescription -match "Wi-Fi|Wireless|Bluetooth|802\.11") -and $_.Status -eq "Up"
    }
    Add-Check -Name "Competition Airplane Mode (Wi-Fi/BT off)" -Passed ($null -eq $upWireless -or @($upWireless).Count -eq 0) `
        -Detail $(if ($upWireless) { "Wireless adapter Up - turn Wi-Fi/Airplane Mode OFF for matches (kept toggleable for updates)" } else { "All Wi-Fi/BT down or disabled" }) -Critical $false
}
elseif ($Role -eq "FieldRecorder") {
    $frConfigPath = Join-Path $DataRoot "field-recorder-config.json"
    $frCartUrl = ""
    $frDeviceId = "field-recorder-1"
    $frConfigOk = Test-Path $frConfigPath
    if ($frConfigOk) {
        try {
            $frCfg = ([System.IO.File]::ReadAllText($frConfigPath, [System.Text.Encoding]::UTF8)).TrimStart([char]0xFEFF) | ConvertFrom-Json
            if ($frCfg.cartUrl) { $frCartUrl = ([string]$frCfg.cartUrl).Trim().TrimEnd("/") }
            if ($frCfg.deviceId) { $frDeviceId = [string]$frCfg.deviceId }
        }
        catch {
            $frConfigOk = $false
        }
    }
    Add-Check -Name "Field Recorder Config" -Passed $frConfigOk -Critical $false `
        -Detail $(if ($frConfigOk) { "$frConfigPath (device=$frDeviceId)" } else { "Missing or invalid $frConfigPath" })

    $nodePath = Find-ToolPath -ExeName "node"
    Add-Check -Name "Node.js Binary" -Passed ([bool]$nodePath) -Critical $true `
        -Detail $(if ($nodePath) { $nodePath } else { "node.exe not found in $InstallRoot\current\bin or PATH" })

    $ffmpegPath = Find-ToolPath -ExeName "ffmpeg"
    Add-Check -Name "ffmpeg Binary" -Passed ([bool]$ffmpegPath) -Critical $false `
        -Detail $(if ($ffmpegPath) { $ffmpegPath } else { "ffmpeg.exe not found (REQUIRED for MP4 title-card export)" })

    $ffprobePath = Find-ToolPath -ExeName "ffprobe"
    Add-Check -Name "ffprobe Binary" -Passed ([bool]$ffprobePath) -Critical $false `
        -Detail $(if ($ffprobePath) { $ffprobePath } else { "ffprobe.exe not found (REQUIRED for MP4 duration/audio probing)" })

    Add-Check -Name "Field Footage Directory" -Passed (Test-Path $ArchiveRoot) -Critical $false `
        -Detail $(if (Test-Path $ArchiveRoot) { $ArchiveRoot } else { "$ArchiveRoot does not exist yet (created on first run)" })

    if ($frCartUrl) {
        try {
            $cartHealth = Invoke-RestMethod -Uri "$frCartUrl/api/health" -TimeoutSec 5
            Add-Check -Name "Cart Hub reachable" -Passed $true -Critical $false `
                -Detail "$frCartUrl -> v$($cartHealth.version)"
        }
        catch {
            Add-Check -Name "Cart Hub reachable" -Passed $false -Critical $false `
                -Detail "$frCartUrl unreachable (normal when capturing standalone/offline)"
        }
    }
    else {
        Add-Check -Name "Cart Hub reachable" -Passed $true -Critical $false `
            -Detail "Cart LAN push disabled (cartUrl empty; standalone capture mode)"
    }
}
elseif ($Role -eq "DriverStation") {
    $dsCfgPath = Join-Path $DataRoot "ds-config.yaml"
    $dsCfgText = ""
    $dsCfgReadable = $false
    if (Test-Path $dsCfgPath) {
        try {
            $dsCfgText = ([System.IO.File]::ReadAllText($dsCfgPath, [System.Text.Encoding]::UTF8)).TrimStart([char]0xFEFF)
            $dsCfgReadable = $true
        }
        catch {}
    }
    Add-Check -Name "DS Config Readable" -Passed $dsCfgReadable -Critical $false `
        -Detail $(if ($dsCfgReadable) { $dsCfgPath } else { "Unable to read $dsCfgPath" })

    $dsTeam = if ($TeamNumber -gt 0) { $TeamNumber } else { 118 }
    $dsCartUrl = ""
    $dsLogDirs = @()
    if ($dsCfgReadable) {
        if ($dsCfgText -match '(?m)^\s*team_number\s*:\s*(\d+)') { $dsTeam = [int]$Matches[1] }
        if ($dsCfgText -match '(?m)^\s*cart_url\s*:\s*"([^"\r\n]*)"') {
            $dsCartUrl = ($Matches[1].Trim()) -replace '\\\\', '\'
        }
        elseif ($dsCfgText -match "(?m)^\s*cart_url\s*:\s*'([^'\r\n]*)'") {
            $dsCartUrl = $Matches[1].Trim()
        }
        elseif ($dsCfgText -match '(?m)^\s*cart_url\s*:\s*([^\r\n#]+)') {
            $dsCartUrl = $Matches[1].Trim()
        }

        if ($dsCfgText -match '(?m)^\s*log_dirs\s*:\s*\[([^\]]*)\]') {
            foreach ($entry in ($Matches[1] -split ",")) {
                $cleanEntry = $entry.Trim().Trim('"').Trim("'")
                if ($cleanEntry) { $dsLogDirs += ($cleanEntry -replace '\\\\', '\') }
            }
        }
        else {
            $inLogDirs = $false
            foreach ($line in ($dsCfgText -split "\r?\n")) {
                if ($line -match '^\s*log_dirs\s*:\s*$') {
                    $inLogDirs = $true
                    continue
                }
                if ($inLogDirs) {
                    if ($line -match '^\s*-\s*"([^"]+)"') {
                        $dsLogDirs += (($Matches[1].Trim()) -replace '\\\\', '\')
                        continue
                    }
                    if ($line -match "^\s*-\s*'([^']+)'") {
                        $dsLogDirs += $Matches[1].Trim()
                        continue
                    }
                    if ($line -match '^\s*-\s*([^#\r\n]+)') {
                        $dsLogDirs += $Matches[1].Trim()
                        continue
                    }
                    if ($line -notmatch '^\s*(#|$)') {
                        $inLogDirs = $false
                    }
                }
            }
        }
        if ($dsLogDirs.Count -eq 0) {
            if ($dsCfgText -match '(?m)^\s*log_dir\s*:\s*"([^"\r\n]*)"') {
                $dsLogDirs += (($Matches[1].Trim()) -replace '\\\\', '\')
            }
            elseif ($dsCfgText -match "(?m)^\s*log_dir\s*:\s*'([^'\r\n]*)'") {
                $dsLogDirs += $Matches[1].Trim()
            }
            elseif ($dsCfgText -match '(?m)^\s*log_dir\s*:\s*([^\r\n#]+)') {
                $singleDir = $Matches[1].Trim()
                if ($singleDir -and $singleDir -ne "null") { $dsLogDirs += $singleDir }
            }
        }
    }
    if ($dsLogDirs.Count -eq 0) {
        $dsLogDirs = @(
            "C:\Users\Public\Documents\FIRSTDriverStation\Logs",
            "C:\Users\Public\Documents\FRC\Log Files"
        )
    }
    $existingLogDirs = @($dsLogDirs | Where-Object { $_ -and (Test-Path $_) })
    Add-Check -Name "DS Log Directories" -Passed ($existingLogDirs.Count -gt 0) -Critical $false `
        -Detail $(if ($existingLogDirs.Count -gt 0) { "Found: $($existingLogDirs -join '; ')" } else { "None found yet (checked: $($dsLogDirs -join '; '))" })

    if (-not $dsCartUrl -or $dsCartUrl -eq "null") {
        $dsCartUrl = "http://10.$([math]::Floor($dsTeam / 100)).$($dsTeam % 100).250:8080"
    }
    $dsCartUrl = $dsCartUrl.TrimEnd("/")
    try {
        $cartHealth = Invoke-RestMethod -Uri "$dsCartUrl/api/health" -TimeoutSec 5
        Add-Check -Name "Cart Hub reachable" -Passed $true -Critical $false `
            -Detail "$dsCartUrl -> v$($cartHealth.version)"
    }
    catch {
        Add-Check -Name "Cart Hub reachable" -Passed $false -Critical $false `
            -Detail "$dsCartUrl unreachable (normal on the field; connect to Cart switch to sync)"
    }

    # Check Hibernation disabled (parse ONLY the available sleep states section of powercfg /a)
    $hiberFile = "C:\hiberfil.sys"
    $hiberOff = -not (Test-Path $hiberFile)
    try {
        $pcfgA = & powercfg /a 2>$null | Out-String
        if ($pcfgA -match '(?i)Hibernation has not been enabled') {
            $hiberOff = $true
        }
        else {
            $availSection = ($pcfgA -split '(?i)not available on this system')[0]
            if ($availSection -match '(?i)\bHibernate\b') {
                $hiberOff = $false
            }
        }
    }
    catch {}
    Add-Check -Name "Hibernation Disabled" -Passed $hiberOff -Critical $false `
        -Detail $(if ($hiberOff) { "Hibernation off" } else { "Hibernation enabled - run deploy/provision-driver-station-win11.ps1 or powercfg /h off" })

    $upWireless = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -match "Wi-Fi|Wireless|Bluetooth" -or $_.InterfaceDescription -match "Wi-Fi|Wireless|Bluetooth|802\.11") -and $_.Status -eq "Up"
    }
    Add-Check -Name "Competition Airplane Mode (Wi-Fi/BT off)" -Passed ($null -eq $upWireless -or @($upWireless).Count -eq 0) `
        -Detail $(if ($upWireless) { "Wireless adapter Up - turn Airplane Mode ON (Wi-Fi/BT OFF) for matches" } else { "All Wi-Fi/BT down or disabled" }) -Critical $false

    foreach ($helperName in @("ds-emergency-stop.ps1", "ds-start-companion.ps1")) {
        $helperFound = @(
            (Join-Path $InstallRoot $helperName),
            (Join-Path (Join-Path $InstallRoot "current\deploy") $helperName),
            (Join-Path $DataRoot $helperName)
        ) | Where-Object { Test-Path $_ } | Select-Object -First 1
        Add-Check -Name "DS Helper Script ($helperName)" -Passed ([bool]$helperFound) -Critical $false `
            -Detail $(if ($helperFound) { $helperFound } else { "$helperName not found in $InstallRoot or $InstallRoot\current\deploy" })
    }
}
else {
    # Check whether rclone is enabled in pit-config.yaml
    $rcloneEnabled = $true
    $rcloneRemote = "team118-gdrive:"
    $pitConfigPath = Join-Path $DataRoot "pit-config.yaml"
    if (Test-Path $pitConfigPath) {
        $cfgText = Get-Content -Path $pitConfigPath -Raw
        if ($cfgText -match "(?m)^\s*rclone_enabled\s*:\s*false\b") {
            $rcloneEnabled = $false
        }
        if ($cfgText -match '(?m)^\s*rclone_remote\s*:\s*"?([^"\r\n#]+)"?') {
            $rcloneRemote = $Matches[1].Trim()
        }
        if ($cfgText -match '(?m)^\s*rclone_executable\s*:\s*"?([^"\r\n#]+)"?') {
            $rcloneExeSetting = $Matches[1].Trim()
        }
    }

    $rcloneExeSetting = if ($rcloneExeSetting) { $rcloneExeSetting } else { "rclone" }
    $rclonePath = Find-ToolPath -ExeName $rcloneExeSetting
    Add-Check -Name "rclone Binary" -Passed ($rclonePath -ne "") -Detail $(if ($rclonePath) { $rclonePath } else { "not found (configured as '$rcloneExeSetting'; install via winget install Rclone.Rclone or copy rclone.exe to C:\ProgramData\Team118\bin)" }) -Critical $false

    if ($rcloneEnabled -and $rclonePath -ne "") {
        $rcloneConfigPath = if ($env:RCLONE_CONFIG) { $env:RCLONE_CONFIG } else { "" }
        if ((Test-Path $pitConfigPath) -and ($cfgText -match '(?m)^\s*rclone_config_file\s*:\s*"?([^"\r\n#]+)"?')) {
            $parsedCfg = $Matches[1].Trim()
            if ($parsedCfg -and $parsedCfg -ne "null" -and $parsedCfg -ne "~") {
                $rcloneConfigPath = $parsedCfg
            }
        }
        if (-not $rcloneConfigPath) {
            $defaultRcloneCfg = Join-Path $DataRoot "rclone.conf"
            if (Test-Path $defaultRcloneCfg) {
                $rcloneConfigPath = $defaultRcloneCfg
            }
        }
        try {
            $rcloneArgs = @("lsd", $rcloneRemote, "--max-depth", "1")
            if ($rcloneConfigPath) {
                $rcloneArgs += @("--config", $rcloneConfigPath)
            }
            & $rclonePath @rcloneArgs 2>$null | Out-Null
            Add-Check -Name "Google Shared Drive (rclone)" -Passed ($LASTEXITCODE -eq 0) -Detail $(if ($LASTEXITCODE -eq 0) {
                if ($rcloneConfigPath) { "$rcloneRemote reachable (config: $rcloneConfigPath)" } else { "$rcloneRemote reachable" }
            } else {
                "$rcloneRemote not configured or offline (run 'rclone config --config $DataRoot\rclone.conf')"
            }) -Critical $false
        }
        catch {
            Add-Check -Name "Google Shared Drive (rclone)" -Passed $false -Detail $_.Exception.Message -Critical $false
        }
    }
    elseif (-not $rcloneEnabled) {
        Add-Check -Name "Google Shared Drive (rclone)" -Passed $true -Detail "disabled in pit-config.yaml" -Critical $false
    }

    # Pit -> Cart reachability. The Pit initiates every sync, so this is THE link that has to
    # work. mDNS is multicast and frequently filtered by venue/lab switches; a configured
    # cart_hub_url always works, so report the URL that was actually probed.
    $cartTeam = 118
    if ($cfgText -match '(?m)^\s*team_number\s*:\s*(\d+)') { $cartTeam = [int]$Matches[1] }
    $cartUrlSetting = ""
    if ($cfgText -match '(?m)^\s*cart_hub_url\s*:\s*"?([^"\r\n#]+)"?') { $cartUrlSetting = $Matches[1].Trim() }
    if (-not $cartUrlSetting -or $cartUrlSetting -eq "null") {
        $cartUrlSetting = "http://10.$([math]::Floor($cartTeam / 100)).$($cartTeam % 100).250:8080"
    }
    $cartUrlSetting = $cartUrlSetting.TrimEnd("/")
    try {
        $cartHealth = Invoke-RestMethod -Uri "$cartUrlSetting/api/health" -TimeoutSec 5
        Add-Check -Name "Cart Hub reachable" -Passed $true -Critical $false `
            -Detail "$cartUrlSetting -> v$($cartHealth.version)"
    }
    catch {
        Add-Check -Name "Cart Hub reachable" -Passed $false -Critical $false `
            -Detail "$cartUrlSetting unreachable. If mDNS is filtered by the switch, set cart_hub_url: http://<cart-ip>:8080 in pit-config.yaml (cart ipconfig /all shows it)."
    }

    $ascopeSetting = ""
    if ($cfgText -match '(?m)^\s*advantagescope_exe\s*:\s*"?([^"\r\n#]+)"?') {
        $ascopeSetting = $Matches[1].Trim()
    }
    if (-not $ascopeSetting -or $ascopeSetting -eq "null") {
        Add-Check -Name "AdvantageScope Desktop" -Passed $false -Critical $false `
            -Detail "not configured in pit-config.yaml (set advantagescope_exe or install WPILib / AdvantageScope Desktop)"
    }
    else {
        $ascopeNormalized = $ascopeSetting -replace '\\\\', '\'
        $ascopeExists = Test-Path $ascopeNormalized
        Add-Check -Name "AdvantageScope Desktop" -Passed $ascopeExists -Critical $false `
            -Detail $(if ($ascopeExists) { $ascopeNormalized } else { "configured path not found on disk: $ascopeNormalized" })
    }
}

if ($Json) {
    [ordered]@{
        role              = $Role
        installed_version = $InstalledVersion
        critical_failures = $CriticalFailures
        warnings          = $Warnings
        checks            = $Checks
    } | ConvertTo-Json -Depth 4
}
else {
    Write-Host "`n=== Team 118 Verification ($Role | v$InstalledVersion) ===" -ForegroundColor Cyan
    foreach ($c in $Checks) {
        $tag = "[" + $c.Status + "]"
        $color = switch ($c.Status) {
            "PASS" { "Green" }
            "WARN" { "Yellow" }
            default { "Red" }
        }
        Write-Host ("{0,-6} {1,-36} {2}" -f $tag, $c.Check, $c.Detail) -ForegroundColor $color
    }
    if ($Warnings -gt 0 -and $CriticalFailures -eq 0) {
        Write-Host "`nCore service is healthy ($Warnings optional warning(s))." -ForegroundColor Yellow
    }
    elseif ($CriticalFailures -eq 0) {
        Write-Host "`nAll checks passed!" -ForegroundColor Green
    }
}

if ($CriticalFailures -gt 0) {
    exit 1
}
exit 0
