<#
.SYNOPSIS
Collects a single structured diagnostics snapshot from Cart Hub or Pit Station (locally or over SSH)
for rapid troubleshooting.
Windows PowerShell 5.1 compatible.
#>
param(
    [ValidateSet("Auto", "Cart", "Pit")]
    [string]$Role = "Auto",
    [string]$SshTarget = "",
    [string]$OutputPath = "",
    [int]$Port = 0
)

$ErrorActionPreference = "Stop"

if ($SshTarget) {
    $remoteCmd = "powershell -ExecutionPolicy Bypass -File `"C:\Team118\current\deploy\collect-diag.ps1`" -Role $Role -Port $Port"
    $output = & ssh $SshTarget $remoteCmd
    if ($OutputPath) {
        $resolvedOut = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputPath)
        [System.IO.File]::WriteAllText($resolvedOut, (($output | Out-String).TrimEnd() + [Environment]::NewLine), (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "Saved remote diagnostics to $OutputPath"
    }
    else {
        $output
    }
    exit $LASTEXITCODE
}

$portCandidates = if ($Port -gt 0) {
    @($Port)
}
elseif ($Role -eq "Cart") {
    @(8080)
}
elseif ($Role -eq "Pit") {
    @(8090)
}
else {
    @(8080, 8090)
}

$apiBundles = @{}
foreach ($p in $portCandidates) {
    try {
        $resp = Invoke-RestMethod -Uri ("http://127.0.0.1:" + $p + "/api/diagnostics/bundle") -TimeoutSec 5
        $apiBundles[("port_" + $p)] = $resp
    }
    catch {
        $apiBundles[("port_" + $p)] = @{ error = $_.Exception.Message }
    }
}

$services = Get-Service -Name "Team118-*" -ErrorAction SilentlyContinue | Select-Object Name, Status, StartType
$tasks = Get-ScheduledTask -TaskName "Team118-*" -ErrorAction SilentlyContinue | Select-Object TaskName, State
$adapters = Get-NetAdapter -ErrorAction SilentlyContinue | Select-Object Name, InterfaceDescription, Status, LinkSpeed
$ipConfig = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object InterfaceAlias, IPAddress, PrefixLength
$routes = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Select-Object InterfaceAlias, NextHop, RouteMetric
$fwRules = Get-NetFirewallRule -DisplayName "Team118-*" -ErrorAction SilentlyContinue | Select-Object DisplayName, Enabled, Action
$drives = Get-CimInstance -ClassName Win32_LogicalDisk -ErrorAction SilentlyContinue | Select-Object DeviceID, VolumeName, FileSystem, @{Name="FreeGB";Expression={[math]::Round($_.FreeSpace/1GB,1)}}

$adbDevices = @()
$adbCmd = Get-Command adb -ErrorAction SilentlyContinue
if ($null -ne $adbCmd) {
    try {
        $adbDevices = @(& $adbCmd.Source devices -l 2>$null)
    }
    catch {}
}

$report = [ordered]@{
    collected_at_utc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    hostname         = $env:COMPUTERNAME
    api_bundles      = $apiBundles
    services         = $services
    scheduled_tasks  = $tasks
    network_adapters = $adapters
    ipv4_addresses   = $ipConfig
    default_routes   = $routes
    firewall_rules   = $fwRules
    logical_drives   = $drives
    adb_devices      = $adbDevices
}

$jsonText = $report | ConvertTo-Json -Depth 8
if ($OutputPath) {
    $resolvedOut = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputPath)
    [System.IO.File]::WriteAllText($resolvedOut, $jsonText + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Diagnostics saved to $OutputPath"
}
else {
    Write-Output $jsonText
}
