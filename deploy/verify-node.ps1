<#
.SYNOPSIS
Automated preflight verification checklist for a deployed Team 118 Cart Hub or Pit Station node.
Distinguishes critical core checks (exit code 1) from optional advisory warnings unless -Strict is passed.
Windows PowerShell 5.1 compatible.
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Cart", "Pit")]
    [string]$Role,
    [int]$Port = 0,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$ArchiveRoot = "C:\FRC_MatchData",
    [switch]$Strict,
    [switch]$Json
)

$ErrorActionPreference = "Stop"

if ($Port -eq 0) {
    $Port = if ($Role -eq "Cart") { 8080 } else { 8090 }
}

$Checks = @()
$CriticalFailures = 0
$Warnings = 0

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

# Show installed release info if available
$ManifestPath = Join-Path (Join-Path $InstallRoot "current") "release-manifest.json"
$InstalledVersion = "unknown"
if (Test-Path $ManifestPath) {
    try {
        $m = Get-Content -Path $ManifestPath -Raw | ConvertFrom-Json
        $InstalledVersion = "$($m.version) (git $($m.git_commit))"
    }
    catch {}
}

$BaseUrl = "http://127.0.0.1:$Port"

# 1. Core HTTP Health, Status, and Diagnostics Bundle (Critical)
foreach ($ep in @("/api/health", "/api/status", "/api/diagnostics/bundle")) {
    try {
        $resp = Invoke-WebRequest -Uri ($BaseUrl + $ep) -UseBasicParsing -TimeoutSec 5
        Add-Check -Name ("HTTP " + $ep) -Passed ($resp.StatusCode -eq 200) -Detail ("HTTP " + $resp.StatusCode) -Critical $true
    }
    catch {
        Add-Check -Name ("HTTP " + $ep) -Passed $false -Detail $_.Exception.Message -Critical $true
    }
}

# 2. Disk Space Check (Critical < 5 GB, Warn < 50 GB)
$CheckPath = if ($Role -eq "Cart") { $DataRoot } else { $ArchiveRoot }
if (-not (Test-Path $CheckPath)) { $CheckPath = "C:\" }
try {
    $driveRoot = ([IO.Path]::GetPathRoot((Resolve-Path $CheckPath).Path)).TrimEnd("\")
    $vol = Get-CimInstance -ClassName Win32_LogicalDisk -Filter ("DeviceID='" + $driveRoot + "'")
    $freeGb = [math]::Round($vol.FreeSpace / 1GB, 1)
    if ($freeGb -lt 5.0) {
        Add-Check -Name "Disk Free Space ($driveRoot)" -Passed $false -Detail ("$freeGb GB free (< 5 GB critical minimum)") -Critical $true
    }
    elseif ($freeGb -lt 50.0) {
        Add-Check -Name "Disk Free Space ($driveRoot)" -Passed $false -Detail ("$freeGb GB free (recommend >= 50 GB for competition)") -Critical $false
    }
    else {
        Add-Check -Name "Disk Free Space ($driveRoot)" -Passed $true -Detail ("$freeGb GB free") -Critical $true
    }
}
catch {
    Add-Check -Name "Disk Free Space" -Passed $false -Detail $_.Exception.Message -Critical $false
}

# 3. Role-specific checks
if ($Role -eq "Cart") {
    $upWireless = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -match "Wi-Fi|Wireless|Bluetooth" -or $_.InterfaceDescription -match "Wi-Fi|Wireless|Bluetooth|802\.11") -and $_.Status -eq "Up"
    }
    Add-Check -Name "FRC Radio Compliance (Wi-Fi/BT off)" -Passed ($null -eq $upWireless -or @($upWireless).Count -eq 0) -Detail $(if ($upWireless) { "Active wireless adapter detected (disable before competition)" } else { "All Wi-Fi/BT disabled or down" }) -Critical $false

    $ipRouter = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" -Name "IPEnableRouter" -ErrorAction SilentlyContinue).IPEnableRouter
    Add-Check -Name "IP Forwarding Off" -Passed ($null -eq $ipRouter -or $ipRouter -eq 0) -Detail ("IPEnableRouter=" + $(if ($null -eq $ipRouter) { "0 (default)" } else { $ipRouter })) -Critical $true

    $adbCmd = Get-Command adb -ErrorAction SilentlyContinue
    Add-Check -Name "ADB Binary" -Passed ($null -ne $adbCmd) -Detail $(if ($adbCmd) { $adbCmd.Source } else { "adb not on PATH (only needed for Android media tablet)" }) -Critical $false

    $ffmpegCmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
    Add-Check -Name "ffmpeg Binary" -Passed ($null -ne $ffmpegCmd) -Detail $(if ($ffmpegCmd) { $ffmpegCmd.Source } else { "not installed (install via: winget install Gyan.FFmpeg for debrief .mp4 conversion)" }) -Critical $false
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
    }

    $rcloneCmd = Get-Command rclone -ErrorAction SilentlyContinue
    Add-Check -Name "rclone Binary" -Passed ($null -ne $rcloneCmd) -Detail $(if ($rcloneCmd) { $rcloneCmd.Source } else { "not installed (install via: winget install Rclone.Rclone)" }) -Critical $false

    if ($rcloneEnabled -and $null -ne $rcloneCmd) {
        try {
            & $rcloneCmd.Source lsd $rcloneRemote --max-depth 1 2>$null | Out-Null
            Add-Check -Name "Google Shared Drive (rclone)" -Passed ($LASTEXITCODE -eq 0) -Detail $(if ($LASTEXITCODE -eq 0) { "$rcloneRemote reachable" } else { "$rcloneRemote not configured or offline (run 'rclone config')" }) -Critical $false
        }
        catch {
            Add-Check -Name "Google Shared Drive (rclone)" -Passed $false -Detail $_.Exception.Message -Critical $false
        }
    }
    elseif (-not $rcloneEnabled) {
        Add-Check -Name "Google Shared Drive (rclone)" -Passed $true -Detail "disabled in pit-config.yaml" -Critical $false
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
