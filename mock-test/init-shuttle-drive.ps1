<#
.SYNOPSIS
Marks any plugged-in USB flash drive or external SSD as a Team 118 Detachable Shuttle SSD
for mock testing (creates .frc-shuttle.json at the drive root without erasing existing files).
Example:
  powershell -ExecutionPolicy Bypass -File .\mock-test\init-shuttle-drive.ps1 -DriveLetter E
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern("^[A-Za-z]$")]
    [string]$DriveLetter
)

$ErrorActionPreference = "Stop"
$Root = "$($DriveLetter.ToUpper()):\"
if (-not (Test-Path $Root)) {
    throw "Drive $Root does not exist. Plug in your USB drive and check its drive letter."
}

$MarkerPath = Join-Path $Root ".frc-shuttle.json"
$Payload = @{
    role = "frc_shuttle"
    team_number = 118
    label = "FRC_SHUTTLE"
    created_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
} | ConvertTo-Json -Depth 3

$resolvedMarker = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($MarkerPath)
[System.IO.File]::WriteAllText($resolvedMarker, $Payload + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "Shuttle marker created at $MarkerPath" -ForegroundColor Green
Write-Host "Both Cart Hub and Pit Agent will now automatically detect $Root as the Detachable Shuttle SSD." -ForegroundColor Cyan
