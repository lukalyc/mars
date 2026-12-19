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
    [ValidateSet("", "Cart", "Pit", "Debrief")]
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
    param(
        [string]$ServiceType = "_frc-carthub._tcp.local",
        [int]$TimeoutMs = 4000,
        # Send the query out this local IPv4 address. Without it Windows picks the egress
        # interface from the route table, which on a multi-homed PC (Wi-Fi, Tailscale, a second
        # NIC) is often NOT the wire the Cart is on - a silent false "no mDNS replies".
        [string]$LocalAddress = ""
    )
    $query = New-Object System.Collections.Generic.List[byte]
    foreach ($b in [byte[]]@(0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0)) { $query.Add($b) }
    foreach ($label in $ServiceType.Split('.') | Where-Object { $_ }) {
        $query.Add([byte]$label.Length)
        foreach ($b in [Text.Encoding]::ASCII.GetBytes($label)) { $query.Add($b) }
    }
    $query.Add(0)
    foreach ($b in [byte[]]@(0, 12, 0, 1)) { $query.Add($b) }   # PTR, IN

    $udp = New-Object System.Net.Sockets.UdpClient
    $replies = @()
    $sentFrom = "the default interface (Windows chose it)"
    $bindAddress = [System.Net.IPAddress]::Any
    $ifaceAddress = $null
    if ($LocalAddress) {
        try { $ifaceAddress = [System.Net.IPAddress]::Parse($LocalAddress) } catch { $ifaceAddress = $null }
    }
    try {
        $udp.Client.SetSocketOption([System.Net.Sockets.SocketOptionLevel]::Socket, [System.Net.Sockets.SocketOptionName]::ReuseAddress, $true)
        if ($null -ne $ifaceAddress) {
            # Pin BOTH the multicast egress interface and the bind address so the query can
            # only leave through the adapter we mean to test.
            try {
                $udp.Client.SetSocketOption([System.Net.Sockets.SocketOptionLevel]::IP, [System.Net.Sockets.SocketOptionName]::MulticastInterface, $ifaceAddress.GetAddressBytes())
            }
            catch { }
            $bindAddress = $ifaceAddress
            $sentFrom = $LocalAddress
        }
        $udp.Client.Bind((New-Object System.Net.IPEndPoint($bindAddress, 0)))
        $group = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Parse("224.0.0.251"), 5353)
        $udp.Send($query.ToArray(), $query.Count, $group) | Out-Null
        $deadline = (Get-Date).AddMilliseconds($TimeoutMs)
        while ((Get-Date) -lt $deadline) {
            $udp.Client.ReceiveTimeout = 700
            try {
                $remote = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)
                $data = $udp.Receive([ref]$remote)
            }
            catch { continue }
            # Only DNS *responses* count: QR is the high bit of byte 2. A socket bound to a
            # specific address also receives its own query echo, and counting that would claim
            # a Cart Hub answered when nothing is on the wire.
            $isResponse = ($data.Length -ge 12) -and (($data[2] -band 0x80) -ne 0)
            if (-not $isResponse) { continue }
            $ascii = [Text.Encoding]::ASCII.GetString($data)
            $what = if ($ascii -match "_frc-carthub") { "CART HUB ANNOUNCEMENT" } else { "other mDNS traffic" }
            $replies += "  $($remote.Address) -> $what ($($data.Length) bytes)"
        }
    }
    finally { $udp.Close() }
    return [pscustomobject]@{ SentFrom = $sentFrom; Replies = @($replies) }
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
    $deadline = [DateTime]::UtcNow.AddMilliseconds($TimeoutMs)
    foreach ($p in $pending) {
        try {
            $remainingMs = [math]::Max(0, [int]($deadline - [DateTime]::UtcNow).TotalMilliseconds)
            if ($p.Async -and $p.Async.AsyncWaitHandle.WaitOne($remainingMs) -and $p.Client.Connected) {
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
$timeZone = Get-TimeZone -ErrorAction SilentlyContinue
if ($null -ne $timeZone) {
    Write-Host ("Clock  : timezone {0} (UTC{1}) - compare this line between Pit and Cart; two nodes with" -f $timeZone.Id, $timeZone.BaseUtcOffset)
    Write-Host "         different clocks make match timestamps and bundle ordering disagree"
}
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

# DHCP is the field that explains most "lost internet after the install" reports: adding the
# 10.TE.AM.x address can silently turn it off and release the lease.
Write-Section "DHCP / interface state (Disabled means no lease, no gateway, no DNS)"
Get-NetIPInterface -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Select-Object InterfaceAlias, Dhcp, ConnectionState, InterfaceMetric |
    Format-Table -AutoSize | Out-String | Write-Host

Write-Section "DNS servers"
Get-DnsClientServerAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.ServerAddresses } |
    Select-Object InterfaceAlias, @{ Name = "ServerAddresses"; Expression = { $_.ServerAddresses -join ", " } } |
    Format-Table -AutoSize | Out-String | Write-Host

Write-Section "Default routes (gateway = internet)"
Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
    Select-Object InterfaceAlias, NextHop, RouteMetric |
    Format-Table -AutoSize | Out-String | Write-Host

Write-Section "Internet (default route + gateway + a real DNS answer)"
$LanHelper = Join-Path (Split-Path -Parent $PSCommandPath) "lan-address.ps1"
if (Test-Path $LanHelper) { . $LanHelper }
$defaultRoute = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue) | Select-Object -First 1
if ($null -eq $defaultRoute) {
    Write-Host "  no default route - this PC cannot reach the internet or Google Shared Drive" -ForegroundColor Yellow
}
elseif (Get-Command Test-TeamLanInternet -ErrorAction SilentlyContinue) {
    $internet = Test-TeamLanInternet -AdapterName $defaultRoute.InterfaceAlias -Gateway ([string]$defaultRoute.NextHop)
    $color = if ($internet.Ok) { "Green" } else { "Yellow" }
    Write-Host ("  {0} -> {1}: {2}" -f $defaultRoute.InterfaceAlias, $defaultRoute.NextHop, $internet.Detail) -ForegroundColor $color
    Write-Host ("  gateway ping: {0}   DNS: {1}" -f $internet.GatewayPingOk, $internet.DnsDetail)
}
else {
    $gatewayPing = [bool](Test-Connection -ComputerName ([string]$defaultRoute.NextHop) -Count 2 -Quiet -ErrorAction SilentlyContinue)
    Write-Host ("  {0} -> {1}: gateway ping {2}" -f $defaultRoute.InterfaceAlias, $defaultRoute.NextHop, $gatewayPing)
}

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
foreach ($svcName in @("Team118-CartHub", "Team118-PitAgent", "Team118-DebriefAgent")) {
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
$debriefCfgPath = Join-Path $DataRoot "debrief-config.yaml"
$cartCfg = if (Test-Path $cartCfgPath) { Get-Content -Path $cartCfgPath -Raw } else { "" }
$pitCfg = if (Test-Path $pitCfgPath) { Get-Content -Path $pitCfgPath -Raw } else { "" }
$debriefCfg = if (Test-Path $debriefCfgPath) { Get-Content -Path $debriefCfgPath -Raw } else { "" }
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
if ($debriefCfg) {
    Write-Host "  debrief-config.yaml:"
    foreach ($k in @("team_number", "unit_number", "debrief_ip", "cart_url", "player_port")) {
        $v = Get-ConfigValue -Text $debriefCfg -Key $k
        if ($v) { Write-Host ("    {0}: {1}" -f $k, $v) }
    }
}
else { Write-Host "  debrief-config.yaml: not present" }

$teamNumber = 118
$fromCfg = Get-ConfigValue -Text $cartCfg -Key "team_number"
if (-not $fromCfg) { $fromCfg = Get-ConfigValue -Text $pitCfg -Key "team_number" }
if (-not $fromCfg) { $fromCfg = Get-ConfigValue -Text $debriefCfg -Key "team_number" }
if ($fromCfg -match '^\d+$') { $teamNumber = [int]$fromCfg }
$robotPrefix = "10.$([math]::Floor($teamNumber / 100)).$($teamNumber % 100)"

if (-not $Role) {
    if ($cartCfg) { $Role = "Cart" }
    elseif ($pitCfg) { $Role = "Pit" }
    elseif ($debriefCfg) { $Role = "Debrief" }
    else { $Role = "unknown" }
}
Write-Host "  detected role: $Role (team $teamNumber, robot LAN $robotPrefix.0/24)"

# What the installer decided when it configured the NIC, and whether the internet survived it.
$statePath = Join-Path $DataRoot "network-state.json"
if (Test-Path $statePath) {
    Write-Host "  network-state.json (written by the setup wizard):"
    try {
        $state = Get-Content -Path $statePath -Raw | ConvertFrom-Json
        foreach ($k in @("mode", "ok", "team_ip", "lan_ip", "gateway", "dhcp", "internet_ok", "recorded_at")) {
            Write-Host ("    {0}: {1}" -f $k, $state.$k)
        }
        if ($state.mode -eq "pinned") {
            Write-Host ("    note: LAN address is static by design on this Windows build - reserve {0} in the DHCP server" -f $state.lan_ip) -ForegroundColor Yellow
        }
    }
    catch { Write-Host "    (unreadable: $($_.Exception.Message))" }
}
else { Write-Host "  network-state.json: not present" }

Write-Section "Local API"
$debriefPortCfg = Get-ConfigValue -Text $debriefCfg -Key "player_port"
$localPort = if ($Role -eq "Cart") {
    8080
}
elseif ($Role -eq "Debrief") {
    if ($debriefPortCfg -match '^\d+$') { [int]$debriefPortCfg } else { 8095 }
}
else {
    8090
}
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
# Probe out the adapter that owns a 10.TE.AM.x address; if nothing has one yet, probe the
# adapter that carries the default route. Binding the socket to that address is what makes a
# "no replies" result mean "nothing on THIS wire" instead of "Windows sent it elsewhere".
$teamPattern = "^" + $robotPrefix.Replace('.', '\.') + "\."
$probeAddress = ""
$teamNic = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -match $teamPattern -and $_.IPAddress -notlike "169.254.*" } |
    Select-Object -First 1)
if ($teamNic) { $probeAddress = [string]$teamNic.IPAddress }
elseif ($null -ne $defaultRoute) {
    $routeNic = @(Get-NetIPAddress -InterfaceAlias $defaultRoute.InterfaceAlias -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "169.254.*" -and $_.IPAddress -notlike "127.*" } |
        Select-Object -First 1)
    if ($routeNic) { $probeAddress = [string]$routeNic.IPAddress }
}
if (-not $probeAddress) { Write-Host "  using the default interface (no 10.TE.AM.x and no default-route address to bind to)" }
$mdns = Invoke-MdnsProbe -LocalAddress $probeAddress
Write-Host "  query sent from: $($mdns.SentFrom)"
if ($mdns.Replies.Count -eq 0) { Write-Host "  no mDNS replies in 4s - no discovery possible from here" }
else { $mdns.Replies | ForEach-Object { Write-Host $_ } }

Write-Section "Cart Hub reachability"
$cartTargets = @()
$configured = Get-ConfigValue -Text $pitCfg -Key "cart_hub_url"
if (-not $configured -or $configured -eq "null") {
    $configured = Get-ConfigValue -Text $debriefCfg -Key "cart_url"
}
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

Write-Section "Team LAN neighbours ($robotPrefix.0/24)"
# Who answers on the shared wire. ICMP may be firewalled on a healthy peer, so treat a reply
# as proof of presence and silence as "unknown", never as proof of absence. Keep the list short:
# each probe costs up to a second and this script is meant to be quick to paste.
$neighbourTargets = @(1, 2, 4, 240, 245, 246, 247, 250)
foreach ($last in $neighbourTargets) {
    $ip = "$robotPrefix.$last"
    $alive = Test-Connection -ComputerName $ip -Count 1 -Quiet -ErrorAction SilentlyContinue
    $label = if ($alive) { "replies" } else { "no reply (may still be up - Windows blocks ICMP by default)" }
    $color = if ($alive) { "Green" } else { "DarkGray" }
    Write-Host ("  {0,-12} {1}" -f $ip, $label) -ForegroundColor $color
}
$arp = @(Get-NetNeighbor -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -match $teamPattern -and $_.LinkLayerAddress -ne "00-00-00-00-00-00" } |
    Select-Object IPAddress, LinkLayerAddress, State)
if ($arp.Count -gt 0) {
    Write-Host "  ARP entries (a MAC here proves the peer is on this wire):"
    $arp | Format-Table -AutoSize | Out-String | Write-Host
}
else { Write-Host "  no ARP entries for $robotPrefix.0/24" }

if ($Scan) {
    Write-Section "LAN scan for :8080 / :8090 / :8095"
    $candidates = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixLength -le 24 })
    $lan = $candidates | Where-Object { $_.IPAddress -match ('^' + [regex]::Escape("$robotPrefix.")) } | Select-Object -First 1
    if ($null -eq $lan) { $lan = $candidates | Select-Object -First 1 }
    if ($null -eq $lan) {
        Write-Host "  no suitable /24 interface found"
    }
    else {
        $prefix = ($lan.IPAddress -split '\.')[0..2] -join '.'
        Write-Host "  scanning $prefix.0/24 (this takes a few seconds)..."
        $found = Test-TcpPorts -Prefix $prefix -Ports @(8080, 8090, 8095)
        if ($found.Count -eq 0) { Write-Host "  nothing listening on 8080/8090/8095" }
        else { $found | ForEach-Object { Write-Host "  $_ OPEN" -ForegroundColor Green } }
    }
}

Write-Section "Recent service log"
$logDir = Join-Path $DataRoot "logs"
$logCandidates = if ($Role -eq "Cart") {
    @("Team118-CartHub.err.log", "Team118-CartHub.out.log", "cart-hub.log")
}
elseif ($Role -eq "Debrief") {
    @("Team118-DebriefAgent.err.log", "Team118-DebriefAgent.out.log", "debrief-agent.log")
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
