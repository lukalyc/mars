<#
.SYNOPSIS
Offline policy test for deploy/lan-address.ps1 (Set-TeamLanAddress).

.DESCRIPTION
Set-TeamLanAddress decides how one wired NIC ends up holding both the team address and this
PC's internet configuration. The OS behaviour it compensates for was measured (see the header
of deploy/lan-address.ps1), so this test stubs the OS-facing cmdlets and walks the topologies a
Pit and a Cart actually meet:

  - a wire with DHCP + internet where the secondary address is harmless (alias)
  - the same wire on a Windows build that drops DHCP (pinned)
  - the same wire where pinning still breaks the internet (rolled-back, internet restored)
  - a cart/robot switch with no DHCP server and no gateway (team-only)
  - an already-configured machine, a wizard re-run, an operator-chosen replacement
  - a stale pin that must be re-examined instead of trusted

Nothing here touches a real adapter. Run it directly or via tools/cut-release.ps1, which does.
Windows PowerShell 5.1 compatible.
#>

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
. (Join-Path (Join-Path $RepoRoot "deploy") "lan-address.ps1")

$script:TeamIp = "10.1.18.240"
$script:Sim = $null
$script:Failures = 0
$script:ScenarioCount = 0

function Reset-Sim {
    param([hashtable]$Overrides = @{})
    # Wire characteristics first, so the initial adapter state can be derived from them.
    $wire = @{
        DhcpServer           = $true
        LeaseIp              = "192.168.50.31"
        LeaseGateway         = "192.168.50.1"
        LeaseDns             = @("192.168.50.1")
        InternetReachable    = $true
        GatewayPingReachable = $null
        DnsReachable         = $null
        AddDisablesDhcp      = $true
        AddBreaksDns         = $false
        ResetKeepsManual     = $false
        ResetLeavesDhcpOff   = $false
        PinWorks             = $true
    }
    foreach ($key in $Overrides.Keys) { if ($wire.ContainsKey($key)) { $wire[$key] = $Overrides[$key] } }

    # Pre-change state: a DHCP lease when the wire has a server, nothing otherwise.
    $state = [ordered]@{
        Addresses  = @()
        Dhcp       = "Enabled"
        Gateway    = ""
        Dns        = @()
        HasApipa   = $false
    }
    if ($wire.DhcpServer) {
        $state.Addresses = @([string]$wire.LeaseIp)
        $state.Gateway = [string]$wire.LeaseGateway
        $state.Dns = @($wire.LeaseDns)
    }
    else {
        $state.HasApipa = $true
    }
    foreach ($key in $Overrides.Keys) { if ($state.Contains($key)) { $state[$key] = $Overrides[$key] } }

    $script:Sim = [ordered]@{}
    foreach ($key in $state.Keys) { $script:Sim[$key] = $state[$key] }
    foreach ($key in $wire.Keys) { $script:Sim[$key] = $wire[$key] }
}

function Build-Snapshot {
    param([string]$AdapterName, [string]$TeamIp)
    $addresses = @($script:Sim.Addresses)
    $usable = @($addresses | Where-Object { $_ -notlike "169.254.*" })
    $lanIp = @($usable | Where-Object { $_ -ne $TeamIp }) | Select-Object -First 1
    $prefix = 0
    if ($lanIp) { $prefix = 24 }
    return [pscustomobject]@{
        Adapter         = $AdapterName
        Addresses       = $addresses
        UsableAddresses = $usable
        HasTeamIp       = (@($usable | Where-Object { $_ -eq $TeamIp }).Count -gt 0)
        LanIp           = if ($lanIp) { [string]$lanIp } else { "" }
        LanPrefixLength = $prefix
        HasDefaultRoute = [bool]$script:Sim.Gateway
        Gateway         = [string]$script:Sim.Gateway
        DnsServers      = @($script:Sim.Dns)
        Dhcp            = [string]$script:Sim.Dhcp
        HasApipa        = [bool]$script:Sim.HasApipa
    }
}

# ---- OS-facing stubs (override the real implementations for this run only) ----
function Get-TeamLanSnapshot {
    param([Parameter(Mandatory = $true)][string]$AdapterName, [string]$TeamIp = "")
    return (Build-Snapshot -AdapterName $AdapterName -TeamIp $TeamIp)
}

function Test-TeamLanInternet {
    param([Parameter(Mandatory = $true)][string]$AdapterName, [string]$Gateway = "", [string[]]$DnsServers = @())
    $snapshot = Build-Snapshot -AdapterName $AdapterName -TeamIp ""
    $pingReachable = if ($null -ne $script:Sim.GatewayPingReachable) { [bool]$script:Sim.GatewayPingReachable } else { [bool]$script:Sim.InternetReachable }
    $dnsReachable = if ($null -ne $script:Sim.DnsReachable) { [bool]$script:Sim.DnsReachable } else { [bool]$script:Sim.InternetReachable }
    $pingOk = $snapshot.HasDefaultRoute -and $pingReachable
    $dnsOk = $snapshot.HasDefaultRoute -and $dnsReachable
    $ok = $snapshot.HasDefaultRoute -and ($pingOk -or $dnsOk)
    return [pscustomobject]@{
        Ok              = $ok
        HasDefaultRoute = $snapshot.HasDefaultRoute
        Gateway         = $snapshot.Gateway
        GatewayPingOk   = $pingOk
        DnsOk           = $dnsOk
        DnsDetail       = if ($dnsOk) { "stub answered" } else { "stub: no answer" }
        Detail          = if ($ok) { "stub: route reachable" } else { "stub: no reachable route" }
    }
}

function Wait-TeamLanInternet {
    param([Parameter(Mandatory = $true)][string]$AdapterName, [int]$TimeoutSeconds = 10, [int]$PollSeconds = 2, [switch]$RequireDns)
    return (Test-TeamLanInternet -AdapterName $AdapterName)
}

function Add-TeamLanIpv4 {
    param([Parameter(Mandatory = $true)][string]$AdapterName, [Parameter(Mandatory = $true)][string]$Ip, [int]$PrefixLength = 24)
    if ($script:Sim.Addresses -contains $Ip) { return $true }
    if ($script:Sim.Dhcp -eq "Enabled" -and $script:Sim.AddDisablesDhcp) {
        # The measured failure: DHCP off, lease released, gateway and DNS gone.
        $script:Sim.Dhcp = "Disabled"
        $script:Sim.Addresses = @($script:Sim.Addresses | Where-Object { $_ -ne $script:Sim.LeaseIp })
        $script:Sim.Gateway = ""
        $script:Sim.Dns = @()
    }
    if ($script:Sim.AddBreaksDns) {
        $script:Sim.DnsReachable = $false
    }
    $script:Sim.Addresses = @(@($script:Sim.Addresses) + $Ip)
    return $true
}

function Remove-TeamLanIpv4 {
    param([Parameter(Mandatory = $true)][string]$AdapterName, [Parameter(Mandatory = $true)][string]$Ip)
    $script:Sim.Addresses = @($script:Sim.Addresses | Where-Object { $_ -ne $Ip })
}

function Reset-AdapterToDhcp {
    param([Parameter(Mandatory = $true)][string]$AdapterName, [string]$TeamIp = "", [int]$WaitSeconds = 25)
    $keep = @($script:Sim.Addresses | Where-Object { $_ -notlike "192.168.50.*" })
    $script:Sim.Dhcp = if ($script:Sim.ResetLeavesDhcpOff) { "Disabled" } else { "Enabled" }
    if ($script:Sim.ResetKeepsManual) { $script:Sim.Addresses = $keep } else { $script:Sim.Addresses = @() }
    $script:Sim.Gateway = ""
    $script:Sim.Dns = @()
    $script:Sim.HasApipa = $false
    if ($script:Sim.DhcpServer) {
        $script:Sim.Addresses = @(@($script:Sim.Addresses) + $script:Sim.LeaseIp)
        $script:Sim.Gateway = [string]$script:Sim.LeaseGateway
        $script:Sim.Dns = @($script:Sim.LeaseDns)
        # A live DHCP lease means this wire answers; the stub cannot infer that, so model it.
        $script:Sim.InternetReachable = $true
        if (-not $script:Sim.ResetLeavesDhcpOff) {
            $script:Sim.GatewayPingReachable = $null
            $script:Sim.DnsReachable = $null
        }
    }
    else {
        $script:Sim.Addresses = @(@($script:Sim.Addresses) + "169.254.10.10")
        $script:Sim.HasApipa = $true
    }
    return (Build-Snapshot -AdapterName $AdapterName -TeamIp $TeamIp)
}

function Set-AdapterPinnedLan {
    param([Parameter(Mandatory = $true)][string]$AdapterName, [Parameter(Mandatory = $true)][string]$Ip, [int]$PrefixLength = 24, [string]$Gateway = "", [string[]]$DnsServers = @())
    if (-not $script:Sim.PinWorks) {
        return [pscustomobject]@{ ExitCode = 1; Output = "stub: pin rejected" }
    }
    $script:Sim.Addresses = @($Ip)
    $script:Sim.Dhcp = "Disabled"
    $script:Sim.Gateway = [string]$Gateway
    $script:Sim.Dns = @($DnsServers)
    $script:Sim.HasApipa = $false
    $script:Sim.GatewayPingReachable = $null
    $script:Sim.DnsReachable = $null
    return [pscustomobject]@{ ExitCode = 0; Output = "stub: pinned" }
}

# ---- assertions ----
function Assert-Scenario {
    param([string]$Name, $Result, [string]$ExpectedMode, [bool]$ExpectedTeamIp, [bool]$ExpectedInternet = $false, $ExpectedOk = $null)
    $script:ScenarioCount++
    $present = @($script:Sim.Addresses | Where-Object { $_ -eq $script:TeamIp }).Count -gt 0
    $problems = @()
    if ($Result.Mode -ne $ExpectedMode) { $problems += "mode=$($Result.Mode), expected $ExpectedMode" }
    if ($null -ne $ExpectedOk -and ([bool]$Result.Ok -ne [bool]$ExpectedOk)) { $problems += "ok=$($Result.Ok), expected $ExpectedOk" }
    if ($present -ne $ExpectedTeamIp) { $problems += "team address present=$present, expected $ExpectedTeamIp" }
    if ($ExpectedInternet -and -not $Result.InternetOk) { $problems += "internet not reported up" }
    if ($Result.Mode -eq "pinned" -and -not $script:Sim.Gateway) { $problems += "pinned without a gateway" }
    if ($problems.Count -eq 0) {
        Write-Host ("[PASS] {0,-34} mode={1} team={2}" -f $Name, $Result.Mode, $present) -ForegroundColor Green
    }
    else {
        $script:Failures++
        Write-Host ("[FAIL] {0,-34} {1}" -f $Name, ($problems -join "; ")) -ForegroundColor Red
        Write-Host ("       detail: {0}" -f $Result.Detail) -ForegroundColor DarkGray
        Write-Host ("       actions: {0}" -f (($Result.Actions) -join " | ")) -ForegroundColor DarkGray
    }
}

function Invoke-Scenario {
    param([string]$Name, [hashtable]$Overrides = @{}, [string]$ExpectedMode, [bool]$ExpectedTeamIp, [bool]$ExpectedInternet = $false, [switch]$ReplaceAddress, [string]$StatePath = "", $Backup = $null, $ExpectedOk = $null)
    Reset-Sim -Overrides $Overrides
    $result = Set-TeamLanAddress -AdapterName "Ethernet Test" -TeamIp $script:TeamIp -PrefixLength 24 -Backup $Backup -StatePath $StatePath -ReplaceAddress:$ReplaceAddress
    Assert-Scenario -Name $Name -Result $result -ExpectedMode $ExpectedMode -ExpectedTeamIp $ExpectedTeamIp -ExpectedInternet $ExpectedInternet -ExpectedOk $ExpectedOk
    return $result
}

Write-Host "=== Team 118 MARS - LAN addressing policy test ===" -ForegroundColor Cyan

[void](Invoke-Scenario -Name "alias (DHCP survives)" -Overrides @{ AddDisablesDhcp = $false } -ExpectedMode "alias" -ExpectedTeamIp $true -ExpectedInternet $true)
[void](Invoke-Scenario -Name "pinned (OS drops DHCP)" -ExpectedMode "pinned" -ExpectedTeamIp $true -ExpectedInternet $true)
[void](Invoke-Scenario -Name "rolled-back (pin breaks net)" -Overrides @{ PinWorks = $false } -ExpectedMode "rolled-back" -ExpectedTeamIp $false -ExpectedInternet $true)
[void](Invoke-Scenario -Name "team-only (no DHCP server)" -Overrides @{ DhcpServer = $false; Dhcp = "Enabled" } -ExpectedMode "team-only" -ExpectedTeamIp $true)
[void](Invoke-Scenario -Name "already (configured, no net)" -Overrides @{ Addresses = @("10.1.18.240"); Dhcp = "Disabled" } -ExpectedMode "already" -ExpectedTeamIp $true)
[void](Invoke-Scenario -Name "already (configured, internet)" -Overrides @{ Addresses = @("192.168.50.31", "10.1.18.240"); Gateway = "192.168.50.1"; Dns = @("192.168.50.1") } -ExpectedMode "already" -ExpectedTeamIp $true -ExpectedInternet $true)
[void](Invoke-Scenario -Name "replaced (operator choice)" -Overrides @{ AddDisablesDhcp = $false } -ExpectedMode "replaced" -ExpectedTeamIp $true -ExpectedOk $true -ReplaceAddress)
$script:ScenarioCount++
if ((Test-TeamLanStateHealthy -State ([pscustomobject]@{ mode = "replaced" })) -and -not (Test-TeamLanStateHealthy -State ([pscustomobject]@{ mode = "rolled-back" }))) {
    Write-Host "[PASS] Test-TeamLanStateHealthy handles replaced & rolled-back" -ForegroundColor Green
}
else {
    $script:Failures++
    Write-Host "[FAIL] Test-TeamLanStateHealthy did not accept 'replaced' cleanly" -ForegroundColor Red
}
[void](Invoke-Scenario -Name "repaired (DHCP comes back)" -Overrides @{ ResetKeepsManual = $true } -ExpectedMode "repaired" -ExpectedTeamIp $true -ExpectedInternet $true)
[void](Invoke-Scenario -Name "never pin the robot subnet" -Overrides @{ LeaseIp = "10.1.18.50"; LeaseGateway = "10.1.18.4" } -ExpectedMode "rolled-back" -ExpectedTeamIp $false)

# A pin goes stale when the machine moves to a wire whose gateway is gone.
$statePath = Join-Path ([IO.Path]::GetTempPath()) "mars-lan-policy-state.json"
$state = [ordered]@{ mode = "pinned"; team_ip = $script:TeamIp; lan_ip = "192.168.50.31"; gateway = "192.168.50.1"; dhcp = "Disabled"; recorded_at = "2026-01-01T00:00:00Z" }
[System.IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))
[void](Invoke-Scenario -Name "stale pin repaired on net wire" -Overrides @{ Addresses = @("10.1.18.240"); Dhcp = "Disabled"; Gateway = ""; InternetReachable = $false } -ExpectedMode "pinned" -ExpectedTeamIp $true -ExpectedInternet $true -StatePath $statePath)
[void](Invoke-Scenario -Name "stale pin on docked wire" -Overrides @{ Addresses = @("10.1.18.240"); Dhcp = "Disabled"; DhcpServer = $false; Gateway = ""; InternetReachable = $false } -ExpectedMode "team-only" -ExpectedTeamIp $true -StatePath $statePath)
[void](Invoke-Scenario -Name "stale pin no infinite recursion" -Overrides @{ Addresses = @("10.1.18.240"); Dhcp = "Disabled"; Gateway = ""; InternetReachable = $false; ResetKeepsManual = $true; ResetLeavesDhcpOff = $true } -ExpectedMode "already" -ExpectedTeamIp $true -StatePath $statePath)
Remove-Item -Path $statePath -Force -ErrorAction SilentlyContinue

# Regression: gateway ping must never mask broken DNS; DHCP check on repaired; cross-adapter backup ignored; static IP rollback.
[void](Invoke-Scenario -Name "dns fails despite gateway ping" -Overrides @{ AddDisablesDhcp = $false; AddBreaksDns = $true; PinWorks = $false } -ExpectedMode "rolled-back" -ExpectedTeamIp $false -ExpectedInternet $true)
[void](Invoke-Scenario -Name "repaired fails if DHCP disabled" -Overrides @{ ResetKeepsManual = $true; ResetLeavesDhcpOff = $true } -ExpectedMode "pinned" -ExpectedTeamIp $true -ExpectedInternet $true)
[void](Invoke-Scenario -Name "static IP restored on rollback" -Overrides @{ Dhcp = "Disabled"; Addresses = @("192.168.50.31"); Gateway = "192.168.50.1"; Dns = @("192.168.50.1"); AddBreaksDns = $true; DhcpServer = $false; PinWorks = $true } -ExpectedMode "rolled-back" -ExpectedTeamIp $false -ExpectedInternet $true)
$script:ScenarioCount++
if ($script:Sim.Dhcp -eq "Disabled" -and ($script:Sim.Addresses -contains "192.168.50.31")) {
    Write-Host "[PASS] static IP preserved after rollback without DHCP reset" -ForegroundColor Green
}
else {
    $script:Failures++
    Write-Host ("[FAIL] static IP lost during rollback: Dhcp={0} Addresses={1}" -f $script:Sim.Dhcp, ($script:Sim.Addresses -join ",")) -ForegroundColor Red
}

$wrongBackup = [pscustomobject]@{
    adapter           = "Other Adapter"
    dhcp              = "Enabled"
    addresses         = @([pscustomobject]@{ ip = "192.168.99.42"; prefix_length = 24 })
    gateways          = @("192.168.99.1")
    dns_servers       = @("192.168.99.1")
    configured_static = "10.1.18.240"
}
[void](Invoke-Scenario -Name "cross-adapter backup ignored" -Overrides @{ Addresses = @(); Gateway = "192.168.50.1"; Dns = @("192.168.50.1"); DhcpServer = $false; InternetReachable = $true } -ExpectedMode "failed" -ExpectedTeamIp $false -Backup $wrongBackup)
if ($script:Sim.Addresses -contains "192.168.99.42") {
    $script:Failures++
    Write-Host "[FAIL] cross-adapter backup leaked 192.168.99.42 onto Ethernet Test" -ForegroundColor Red
}

Write-Host ""
if ($script:Failures -gt 0) {
    Write-Host ("{0} of {1} scenarios FAILED." -f $script:Failures, $script:ScenarioCount) -ForegroundColor Red
    exit 1
}
Write-Host ("All {0} scenarios passed." -f $script:ScenarioCount) -ForegroundColor Green
exit 0
