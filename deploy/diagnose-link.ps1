<#
.SYNOPSIS
Read-only network + service diagnostic for the Team 118 MARS Pit <-> Cart link.

DESCRIPTION
Prints everything needed to explain "the pit and the cart cannot see each other":
interface addresses, DHCP/static origin, network profiles (which decide the firewall),
default routes, the Team118 firewall rules, the relevant config keys, service state,
the local API's own view (including mDNS registration), plus a live mDNS probe and an
optional /24 TCP scan for the Cart Hub.

Changes nothing on the machine. Safe to run on a Pit station or a Cart Hub.
Windows PowerShell 5.1 compatible.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\diagnose-link.ps1
.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\diagnose-link.ps1 -Scan
#>
param(
    [ValidateSet("", "Cart", "Pit")]
    [string]$Role = "",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$InstallRoot = "C:\Team118",
    [switch]$Scan
)

$ErrorActionPreference = "Continue"

function Write-Section {
    param([string]$Title)
    Write-Host ""
    Write-Host "=== $Title ===" -ForegroundColor Cyan
}

function Get-ConfigValue {
    param([string]$Text, [string]$Key)
    if ($Text -and $Text -match "(?m)^\s*$([regex]::Escape($Key))\s*:\s*(.+?)\s*$") {
        return ($Matches[1] -replace '^["'']|["'']$', '').Trim()
    }
    return ""
}

function Invoke-MdnsProbe {
    param([string]$ServiceType = "_frc-carthub._tcp.local", [int]$TimeoutMs = 4000)
    $packets = New-Object System.Collections.Generic.List[byte]
    foreach ($b in [byte[]]@(0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0)) { $packets.Add($b) }
    foreach ($label in $ServiceType.Split('.') | Where-Object { $_ }) {
        $packets.Add([byte]$label.Length)
        foreach ($b in [Text.Encoding]::ASCII.GetBytes($label)) { $packets.Add($b) }
    }
    $packets.Add(0)
    foreach ($b in [byte[]]@(0, 12, 0, 1)) { $packets.Add($b) }   # PTR, IN

    $udp = New-Object System.Net.Sockets.UdpClient
    $replies = @()
    try {
        $udp.Client.SetSocketOption([System.Net.Sockets.SocketOptionLevel]::Socket, [System.Net.Sockets.SocketOptionName]::ReuseAddress, $true)
        $udp.Client.Bind((New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)))
        $group = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Parse("224.0.0.251"), 5353)
        $udp.Send($packets.ToArray(), $packets.Count, $group) | Out-Null
        $deadline = (Get-Date).AddMilliseconds($TimeoutMs)
        while ((Get-Date) -lt $deadline) {
            $udp.Client.ReceiveTimeout = 700
            try {
                $remote = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)
                $data = $udp.Receive([ref]$remote)
            }
            catch { continue }
            $ascii = [Text.Encoding]::ASCII.GetString($data)
            $what = if ($ascii -match "_frc-carthub") { "CART HUB ANNOUNCEMENT" } else { "other mDNS traffic" }
            $replies += "  $($remote.Address) -> $what ($($data.Length) bytes)"
        }
    }
    finally { $udp.Close() }
    return $replies
}

function Test-TcpPorts {
    param([string]$Prefix, [int[]]$Ports = @(8080), [int]$TimeoutMs = 300)
    $open = @()
    $pending = @()
    foreach ($i in 1..254) {
        foreach ($port in $Ports) {
            $client = New-Object System.Net.Sockets.TcpClient
            try {
                $async = $client.BeginConnect("$Prefix.$i", $port, $null, $null)
                $pending += [pscustomobject]@{ Host = "$Prefix.$i"; Port = $port; Client = $client; Async = $async }
            }
            catch { $pending += [pscustomobject]@{ Host = "$Prefix.$i"; Port = $port; Client = $client; Async = $null } }
        }
    }
    foreach ($p in $pending) {
        try {
            if ($p.Async -and $p.Async.AsyncWaitHandle.WaitOne($TimeoutMs) -and $p.Client.Connected) {
                $open += "$($p.Host):$($p.Port)"
            }
        }
        catch {}
        finally { $p.Client.Close() }
    }
    return $open
}

# ----------------------------------------------------------------------------------
Write-Host "Team 118 MARS - Pit <-> Cart link diagnostic" -ForegroundColor Green
Write-Host "Host   : $env:COMPUTERNAME"
Write-Host "When   : $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
Write-Host "DataRoot: $DataRoot"
Write-Host "This script is read-only; it changes nothing."

Write-Section "Adapters"
Get-NetAdapter -ErrorAction SilentlyContinue |
    Select-Object Name, Status, LinkSpeed, MacAddress |
    Format-Table -AutoSize | Out-String | Write-Host

Write-Section "IPv4 addresses (PrefixOrigin D=DHCP, M=manual/static)"
Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike "127.*" } |
    Select-Object InterfaceAlias, IPAddress, PrefixLength, PrefixOrigin, SkipAsSource |
    Format-Table -AutoSize | Out-String | Write-Host

Write-Section "Default routes (gateway = internet)"
Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
    Select-Object InterfaceAlias, NextHop, RouteMetric |
    Format-Table -AutoSize | Out-String | Write-Host

Write-Section "Network profiles (Public blocks the Private-only firewall rules)"
Get-NetConnectionProfile -ErrorAction SilentlyContinue |
    Select-Object InterfaceAlias, NetworkCategory, IPv4Connectivity |
    Format-Table -AutoSize | Out-String | Write-Host

Write-Section "Team118 firewall rules"
$rules = @(Get-NetFirewallRule -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -like "Team118-*" })
if ($rules.Count -eq 0) {
    Write-Host "  (none - inbound Cart Hub / mDNS traffic will be blocked)"
}
else {
    $rules | Select-Object DisplayName, Enabled, Profile, Direction, Action |
        Format-Table -AutoSize | Out-String | Write-Host
}

Write-Section "Services"
foreach ($svcName in @("Team118-CartHub", "Team118-PitAgent")) {
    $svc = Get-Service -Name $svcName -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        Write-Host ("  {0}: {1} (StartType {2})" -f $svcName, $svc.Status, $svc.StartType)
    }
    $task = Get-ScheduledTask -TaskName $svcName -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Write-Host ("  {0}: Scheduled Task state {1}" -f $svcName, $task.State)
    }
    if ($null -eq $svc -and $null -eq $task) {
        Write-Host "  ${svcName}: not installed"
    }
}

Write-Section "Config keys"
$cartCfgPath = Join-Path $DataRoot "cart-config.yaml"
$pitCfgPath = Join-Path $DataRoot "pit-config.yaml"
$cartCfg = if (Test-Path $cartCfgPath) { Get-Content -Path $cartCfgPath -Raw } else { "" }
$pitCfg = if (Test-Path $pitCfgPath) { Get-Content -Path $pitCfgPath -Raw } else { "" }
if ($cartCfg) {
    Write-Host "  cart-config.yaml:"
    foreach ($k in @("team_number", "http_host", "http_port", "enable_mdns", "ffmpeg_executable")) {
        $v = Get-ConfigValue -Text $cartCfg -Key $k
        if ($v) { Write-Host ("    {0}: {1}" -f $k, $v) }
    }
}
else { Write-Host "  cart-config.yaml: not present" }
if ($pitCfg) {
    Write-Host "  pit-config.yaml:"
    foreach ($k in @("team_number", "dashboard_host", "dashboard_port", "enable_mdns", "cart_hub_url", "rclone_executable")) {
        $v = Get-ConfigValue -Text $pitCfg -Key $k
        if ($v) { Write-Host ("    {0}: {1}" -f $k, $v) }
    }
}
else { Write-Host "  pit-config.yaml: not present" }

$teamNumber = 118
$fromCfg = Get-ConfigValue -Text $cartCfg -Key "team_number"
if (-not $fromCfg) { $fromCfg = Get-ConfigValue -Text $pitCfg -Key "team_number" }
if ($fromCfg -match '^\d+$') { $teamNumber = [int]$fromCfg }
$robotPrefix = "10.$([math]::Floor($teamNumber / 100)).$($teamNumber % 100)"

if (-not $Role) {
    if ($cartCfg) { $Role = "Cart" } elseif ($pitCfg) { $Role = "Pit" } else { $Role = "unknown" }
}
Write-Host "  detected role: $Role (team $teamNumber, robot LAN $robotPrefix.0/24)"

Write-Section "Local API"
$localPort = if ($Role -eq "Cart") { 8080 } else { 8090 }
foreach ($port in @($localPort)) {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 4
        Write-Host ("  /api/health on :{0} -> {1}" -f $port, ($health | ConvertTo-Json -Depth 4 -Compress))
    }
    catch {
        Write-Host ("  /api/health on :{0} FAILED: {1}" -f $port, $_.Exception.Message)
    }
}

Write-Section "mDNS probe (does a Cart Hub answer on this wire?)"
$mdns = Invoke-MdnsProbe
if ($mdns.Count -eq 0) { Write-Host "  no mDNS replies in 4s - no discovery possible from here" }
else { $mdns | ForEach-Object { Write-Host $_ } }

Write-Section "Cart Hub reachability"
$cartTargets = @()
$configured = Get-ConfigValue -Text $pitCfg -Key "cart_hub_url"
if ($configured -and $configured -ne "null") { $cartTargets += $configured.TrimEnd("/") }
$cartTargets += "http://$robotPrefix.250:8080"
$seen = @()
foreach ($target in $cartTargets) {
    if ($seen -contains $target) { continue }
    $seen += $target
    try {
        $h = Invoke-RestMethod -Uri "$target/api/health" -TimeoutSec 4
        Write-Host ("  OK    {0} -> v{1} (team {2})" -f $target, $h.version, $h.team_number) -ForegroundColor Green
    }
    catch {
        Write-Host ("  FAIL  {0} -> {1}" -f $target, $_.Exception.Message) -ForegroundColor Yellow
    }
}

if ($Scan) {
    Write-Section "LAN scan for :8080 / :8090"
    $lan = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixLength -le 24 } |
        Select-Object -First 1
    if ($null -eq $lan) {
        Write-Host "  no suitable /24 interface found"
    }
    else {
        $prefix = ($lan.IPAddress -split '\.')[0..2] -join '.'
        Write-Host "  scanning $prefix.0/24 (this takes a few seconds)..."
        $found = Test-TcpPorts -Prefix $prefix -Ports @(8080, 8090)
        if ($found.Count -eq 0) { Write-Host "  nothing listening on 8080/8090" }
        else { $found | ForEach-Object { Write-Host "  $_ OPEN" -ForegroundColor Green } }
    }
}

Write-Section "Recent service log"
$logDir = Join-Path $DataRoot "logs"
$logCandidates = if ($Role -eq "Cart") {
    @("Team118-CartHub.err.log", "Team118-CartHub.out.log", "cart-hub.log")
}
else {
    @("Team118-PitAgent.err.log", "Team118-PitAgent.out.log", "pit-agent.log")
}
foreach ($name in $logCandidates) {
    $path = Join-Path $logDir $name
    if (Test-Path $path) {
        Write-Host "  --- $name (last 15 lines) ---"
        Get-Content -Path $path -Tail 15 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" }
    }
}

Write-Host ""
Write-Host "Done. Paste this whole output when reporting a Pit <-> Cart link problem." -ForegroundColor Green
