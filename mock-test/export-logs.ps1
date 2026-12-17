<#
.SYNOPSIS
Exports full rotating logs + live diagnostics JSON + network routing snapshot
from either the Cart Hub (port 8080) or Pit Agent (port 8090) into a single folder
you can share for debugging.
Example:
  powershell -ExecutionPolicy Bypass -File .\export-logs.ps1 -OutDir .\debug-logs
#>
param(
    [string]$OutDir = ""
)

$ErrorActionPreference = "Continue"
$Stamp = (Get-Date).ToString("yyyyMMdd-HHmmss")
$HostName = $env:COMPUTERNAME
if (-not $OutDir) {
    $OutDir = Join-Path (Get-Location).Path "debug-$HostName-$Stamp"
}
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null

# 1. Copy rotating log files if present
$logCandidates = @(
    ".\logs\mock_cart_hub\cart-hub.log*",
    "C:\FRC_MatchData_MockTest\logs\pit-agent.log*",
    "C:\ProgramData\Team118\logs\*.log*"
)
foreach ($pattern in $logCandidates) {
    $matches = Get-ChildItem -Path $pattern -ErrorAction SilentlyContinue
    foreach ($f in $matches) {
        Copy-Item -Path $f.FullName -Destination $OutDir -Force
        Write-Host "Copied log: $($f.FullName) ($($f.Length) bytes)" -ForegroundColor Green
    }
}

# 2. Fetch live /api/diagnostics/bundle from Cart Hub (8080) and/or Pit Agent (8090)
foreach ($svc in @(
    @{ Name = "cart-hub"; Url = "http://127.0.0.1:8080/api/diagnostics/bundle" },
    @{ Name = "pit-agent"; Url = "http://127.0.0.1:8090/api/diagnostics/bundle" }
)) {
    try {
        $resp = Invoke-WebRequest -Uri $svc.Url -UseBasicParsing -TimeoutSec 3
        $dest = Join-Path $OutDir "$($svc.Name)-diagnostics.json"
        $resolvedDest = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($dest)
        [System.IO.File]::WriteAllText($resolvedDest, [string]$resp.Content + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "Saved live diagnostics: $dest" -ForegroundColor Green
    } catch {
        # Service not running on this machine
    }
}

# 3. Capture network adapters, IPs, and 10.x routes
$netFile = Join-Path $OutDir "network-state.txt"
@(
    "=== Timestamp: $(Get-Date -Format o) | Host: $HostName ===",
    "`n--- Get-NetAdapter ---",
    (Get-NetAdapter | Format-Table Name,InterfaceDescription,Status,LinkSpeed -AutoSize | Out-String),
    "`n--- Get-NetIPAddress (IPv4) ---",
    (Get-NetIPAddress -AddressFamily IPv4 | Format-Table InterfaceAlias,IPAddress,PrefixLength,PrefixOrigin -AutoSize | Out-String),
    "`n--- Get-NetRoute (10.* & default) ---",
    (Get-NetRoute -AddressFamily IPv4 | Where-Object { $_.DestinationPrefix -like "10.*" -or $_.DestinationPrefix -eq "0.0.0.0/0" } | Format-Table ifIndex,InterfaceAlias,DestinationPrefix,NextHop,RouteMetric -AutoSize | Out-String)
) -join [Environment]::NewLine | ForEach-Object {
    $resolvedNet = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($netFile)
    [System.IO.File]::WriteAllText($resolvedNet, $_ + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
}

Write-Host "`nDiagnostics exported to: $OutDir" -ForegroundColor Cyan
