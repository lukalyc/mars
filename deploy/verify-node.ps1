<#
.SYNOPSIS
Automated preflight verification checklist for a deployed Team 118 Cart Hub or Pit Station node.
Windows PowerShell 5.1 compatible.
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Cart", "Pit")]
    [string]$Role,
    [int]$Port = 0,
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$ArchiveRoot = "C:\FRC_MatchData",
    [switch]$Json
)

$ErrorActionPreference = "Stop"

if ($Port -eq 0) {
    $Port = if ($Role -eq "Cart") { 8080 } else { 8090 }
}

$Checks = @()
$Failures = 0

function Add-Check {
    param([string]$Name, [bool]$Passed, [string]$Detail)
    $script:Checks += [PSCustomObject]@{
        Check  = $Name
        Passed = $Passed
        Detail = $Detail
    }
    if (-not $Passed) {
        $script:Failures++
    }
}

$BaseUrl = "http://127.0.0.1:$Port"

# 1. HTTP Health, Status, and Diagnostics Bundle
foreach ($ep in @("/api/health", "/api/status", "/api/diagnostics/bundle")) {
    try {
        $resp = Invoke-WebRequest -Uri ($BaseUrl + $ep) -UseBasicParsing -TimeoutSec 5
        Add-Check -Name ("HTTP " + $ep) -Passed ($resp.StatusCode -eq 200) -Detail ("HTTP " + $resp.StatusCode)
    }
    catch {
        Add-Check -Name ("HTTP " + $ep) -Passed $false -Detail $_.Exception.Message
    }
}

# 2. Disk Space Check (> 50 GB free on target drive)
$CheckPath = if ($Role -eq "Cart") { $DataRoot } else { $ArchiveRoot }
if (-not (Test-Path $CheckPath)) { $CheckPath = "C:\" }
try {
    $driveRoot = ([IO.Path]::GetPathRoot((Resolve-Path $CheckPath).Path)).TrimEnd("\")
    $vol = Get-CimInstance -ClassName Win32_LogicalDisk -Filter ("DeviceID='" + $driveRoot + "'")
    $freeGb = [math]::Round($vol.FreeSpace / 1GB, 1)
    Add-Check -Name "Disk Free Space ($driveRoot)" -Passed ($freeGb -ge 50.0) -Detail ("$freeGb GB free")
}
catch {
    Add-Check -Name "Disk Free Space" -Passed $false -Detail $_.Exception.Message
}

# 3. Role-specific checks
if ($Role -eq "Cart") {
    $upWireless = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -match "Wi-Fi|Wireless|Bluetooth" -or $_.InterfaceDescription -match "Wi-Fi|Wireless|Bluetooth|802\.11") -and $_.Status -eq "Up"
    }
    Add-Check -Name "FRC Radio Compliance (Wi-Fi/BT off)" -Passed ($null -eq $upWireless -or @($upWireless).Count -eq 0) -Detail (if ($upWireless) { "Active wireless adapter detected!" } else { "All Wi-Fi/BT disabled or down" })

    $ipRouter = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" -Name "IPEnableRouter" -ErrorAction SilentlyContinue).IPEnableRouter
    Add-Check -Name "Dual-NIC IP Forwarding Off" -Passed ($null -eq $ipRouter -or $ipRouter -eq 0) -Detail ("IPEnableRouter=" + $ipRouter)

    $adbCmd = Get-Command adb -ErrorAction SilentlyContinue
    Add-Check -Name "ADB Binary" -Passed ($null -ne $adbCmd) -Detail (if ($adbCmd) { $adbCmd.Source } else { "adb not on PATH (needed only for Android tablet)" })
}
else {
    $rcloneCmd = Get-Command rclone -ErrorAction SilentlyContinue
    Add-Check -Name "rclone Binary" -Passed ($null -ne $rcloneCmd) -Detail (if ($rcloneCmd) { $rcloneCmd.Source } else { "rclone missing" })

    $ffmpegCmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
    Add-Check -Name "ffmpeg Binary" -Passed ($null -ne $ffmpegCmd) -Detail (if ($ffmpegCmd) { $ffmpegCmd.Source } else { "ffmpeg missing" })

    if ($null -ne $rcloneCmd) {
        try {
            & $rcloneCmd.Source lsd team118-gdrive: --max-depth 1 | Out-Null
            Add-Check -Name "Google Shared Drive (rclone)" -Passed ($LASTEXITCODE -eq 0) -Detail (if ($LASTEXITCODE -eq 0) { "team118-gdrive: reachable" } else { "rclone lsd failed" })
        }
        catch {
            Add-Check -Name "Google Shared Drive (rclone)" -Passed $false -Detail $_.Exception.Message
        }
    }
}

if ($Json) {
    $Checks | ConvertTo-Json -Depth 4
}
else {
    Write-Host "`n=== Team 118 Verification ($Role) ===" -ForegroundColor Cyan
    foreach ($c in $Checks) {
        $tag = if ($c.Passed) { "[PASS]" } else { "[FAIL]" }
        $color = if ($c.Passed) { "Green" } else { "Red" }
        Write-Host ("{0} {1,-36} {2}" -f $tag, $c.Check, $c.Detail) -ForegroundColor $color
    }
}

if ($Failures -gt 0) {
    exit 1
}
exit 0
