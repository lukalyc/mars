<#
.SYNOPSIS
Single source of truth for "one wired NIC carries the team LAN address and, when the wire
provides one, this PC's internet/DHCP configuration" - Pit Station and Cart Hub.

.DESCRIPTION
Two invariants drive every decision here:

  1. The team address (10.TE.AM.x/24) is the machine's identity on the pit/cart LAN and must end
     up present - it is the only way to reach the Cart Hub, the roboRIO, the radio and the
     Limelights.
  2. The internet is opportunistic: it must never be WORSE after this call than before it. A
     wire with no DHCP server and no gateway (the robot/cart switch) has no internet to protect,
     and that is a normal, documented state.

The documented way to add the team address is to keep DHCP and add it as a secondary ("alias")
address. That only holds when Windows leaves DHCP alone.

Verified on Windows 11 10.0.26300 (the ASUS mini-PCs used for Pit/Cart): adding a manual IPv4
address to a DHCP-enabled adapter immediately sets Dhcp=Disabled, releases the lease, drops the
default gateway and clears the DNS servers. New-NetIPAddress, `netsh interface ipv4 add address`
and `store=active` all behave that way; re-enabling DHCP restores the lease but wipes the manual
address. That is what broke a real Pit install - rclone failed with
"lookup www.googleapis.com: no such host" after `New-NetIPAddress 10.1.18.240/24`.

So this file measures instead of assuming:

  1. add the team address;
  2. check the team address is there, and whether internet that existed before still works;
  3. if the internet was fine before and the OS dropped the lease, re-enable DHCP and re-add it;
  4. if DHCP and the team address cannot coexist on this build, PIN the lease (same IP, mask,
     gateway, DNS) as static so both work - proven to keep gateway, DNS and internet up next to
     10.TE.AM.x;
  5. if even that cannot keep the internet up, restore DHCP and report failure honestly, so a
     wizard run never leaves a machine worse than it found it.

Internet probes pass -Server to Resolve-DnsName, which bypasses the DNS client cache: a cached
answer still resolves after the DNS servers are gone, which is how a broken Pit passed its own
health check.

Windows PowerShell 5.1 compatible.
#>

function Convert-PrefixLengthToNetmask {
    param([Parameter(Mandatory = $true)][int]$PrefixLength)
    if ($PrefixLength -lt 1 -or $PrefixLength -gt 32) { $PrefixLength = 24 }
    $mask = [uint32]0
    for ($i = 0; $i -lt $PrefixLength; $i++) { $mask = $mask -bor ([uint32]1 -shl (31 - $i)) }
    $bytes = [BitConverter]::GetBytes($mask)
    [array]::Reverse($bytes)
    return ($bytes -join '.')
}

function Get-TeamLanSubnet {
    param([Parameter(Mandatory = $true)][string]$TeamIp)
    return (($TeamIp -split '\.')[0..2] -join '.')
}

function Get-TeamLanSnapshot {
    <#
    .SYNOPSIS
    Read-only view of one adapter: addresses, DHCP state, default route, gateway, DNS.
    .DESCRIPTION
    -TeamIp separates the team address from the "LAN" (internet-side) address, so callers can
    tell "this NIC only has 10.TE.AM.x" from "this NIC has its internet address".
    #>
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [string]$TeamIp = ""
    )
    $all = @(Get-NetIPAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -ErrorAction SilentlyContinue)
    $usable = @($all | Where-Object { $_.IPAddress -notlike '169.254.*' })
    $lanAddress = @($usable | Where-Object { $_.IPAddress -ne $TeamIp }) | Select-Object -First 1

    $routes = @(Get-NetRoute -InterfaceAlias $AdapterName -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue)
    $gateway = ""
    if ($routes.Count -gt 0) { $gateway = [string]$routes[0].NextHop }

    $dns = @(Get-DnsClientServerAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        ForEach-Object { $_.ServerAddresses } | Where-Object { $_ })

    $ipif = Get-NetIPInterface -InterfaceAlias $AdapterName -AddressFamily IPv4 -ErrorAction SilentlyContinue

    $result = [ordered]@{
        Adapter         = $AdapterName
        Addresses       = @($all | ForEach-Object { $_.IPAddress })
        UsableAddresses = @($usable | ForEach-Object { $_.IPAddress })
        HasTeamIp       = @($usable | Where-Object { $_.IPAddress -eq $TeamIp }).Count -gt 0
        LanIp           = ""
        LanPrefixLength = 0
        HasDefaultRoute = $routes.Count -gt 0
        Gateway         = $gateway
        DnsServers      = @($dns)
        Dhcp            = [string]$ipif.Dhcp
        HasApipa        = @($all | Where-Object { $_.IPAddress -like '169.254.*' }).Count -gt 0
    }
    if ($null -ne $lanAddress) {
        $result.LanIp = [string]$lanAddress.IPAddress
        $result.LanPrefixLength = [int]$lanAddress.PrefixLength
    }
    return [pscustomobject]$result
}

function Test-TeamLanInternet {
    <#
    .SYNOPSIS
    Does this adapter carry working internet right now? Default route + (gateway ping OR a DNS
    query the server itself answered).
    .DESCRIPTION
    Ok=$false means "this wire has no internet" - which is normal on the robot/cart LAN and must
    be interpreted by the caller relative to the state before the change.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [string]$Gateway = "",
        [string[]]$DnsServers = @()
    )
    $snapshot = Get-TeamLanSnapshot -AdapterName $AdapterName
    if (-not $Gateway) { $Gateway = $snapshot.Gateway }
    if (@($DnsServers).Count -eq 0) { $DnsServers = @($snapshot.DnsServers) }

    $pingOk = $false
    if ($Gateway) {
        $pingOk = [bool](Test-Connection -ComputerName $Gateway -Count 2 -Quiet -ErrorAction SilentlyContinue)
    }

    $dnsOk = $false
    $dnsDetail = "no DNS server configured on '$AdapterName'"
    $dnsTargets = New-Object System.Collections.Generic.List[string]
    foreach ($srv in @($DnsServers)) {
        $s = [string]$srv
        if ($s -and -not $dnsTargets.Contains($s)) { $dnsTargets.Add($s) }
    }
    if ($dnsTargets.Count -eq 0 -and $Gateway) { $dnsTargets.Add([string]$Gateway) }
    $dnsErrors = New-Object System.Collections.Generic.List[string]
    foreach ($dnsTarget in $dnsTargets) {
        try {
            $answer = Resolve-DnsName -Name 'www.googleapis.com' -Type A -Server $dnsTarget -DnsOnly -QuickTimeout -ErrorAction Stop
            if (@($answer | Where-Object { $_.IPAddress }).Count -gt 0) {
                $dnsOk = $true
                $dnsDetail = "$dnsTarget answered www.googleapis.com"
                break
            }
            $dnsErrors.Add("$dnsTarget returned no A record")
        }
        catch {
            # "does not exist" still means the server answered, which is all we need to know.
            if ($_.Exception.Message -match 'does not exist|Non-Existent') {
                $dnsOk = $true
                $dnsDetail = "$dnsTarget answered the query"
                break
            }
            $dnsErrors.Add("$dnsTarget did not answer: $($_.Exception.Message)")
        }
    }
    if (-not $dnsOk -and $dnsErrors.Count -gt 0) {
        $dnsDetail = $dnsErrors -join "; "
    }

    $ok = $snapshot.HasDefaultRoute -and ($pingOk -or $dnsOk)
    if ($ok) {
        $detail = "default route $($snapshot.Gateway) reachable"
    }
    elseif (-not $snapshot.HasDefaultRoute) {
        $detail = "no default route on '$AdapterName' (this wire has no internet - normal on the robot/cart LAN)"
    }
    else {
        $detail = "default route $($snapshot.Gateway) present but unusable"
    }
    return [pscustomobject]@{
        Ok              = $ok
        HasDefaultRoute = $snapshot.HasDefaultRoute
        Gateway         = $snapshot.Gateway
        GatewayPingOk   = $pingOk
        DnsOk           = $dnsOk
        DnsDetail       = $dnsDetail
        Detail          = $detail
    }
}

function Wait-TeamLanInternet {
    <#
    .SYNOPSIS
    Poll until the adapter carries a usable default route again.
    .DESCRIPTION
    Re-addressing an adapter tears the address/route state down and back up; the first probe
    after a pin or a renew can hit an 'unreachable host' window for a few seconds.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [int]$TimeoutSeconds = 10,
        [int]$PollSeconds = 2,
        [switch]$RequireDns
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ($true) {
        $snapshot = Get-TeamLanSnapshot -AdapterName $AdapterName
        $internet = Test-TeamLanInternet -AdapterName $AdapterName -Gateway $snapshot.Gateway -DnsServers $snapshot.DnsServers
        if ($internet.Ok -and (-not $RequireDns -or $internet.DnsOk)) { return $internet }
        if ((Get-Date) -ge $deadline) { return $internet }
        Start-Sleep -Seconds $PollSeconds
    }
}

function Test-TeamLanInternetPreserved {
    <#
    .SYNOPSIS
    Verify internet is still usable after an adapter change; gateway ping must never mask broken DNS.
    #>
    param($After, $Before)
    if ($null -eq $After -or -not $After.Ok) { return $false }
    if ($null -ne $Before -and $Before.DnsOk -and -not $After.DnsOk) { return $false }
    return $true
}

function Add-TeamLanIpv4 {
    <#
    .SYNOPSIS
    Idempotently add an address to an adapter (never a gateway). Returns $true when present.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [Parameter(Mandatory = $true)][string]$Ip,
        [int]$PrefixLength = 24
    )
    if (Get-NetIPAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -IPAddress $Ip -ErrorAction SilentlyContinue) {
        return $true
    }
    try {
        New-NetIPAddress -InterfaceAlias $AdapterName -IPAddress $Ip -PrefixLength $PrefixLength -ErrorAction Stop | Out-Null
        return $true
    }
    catch {
        # Some third-party/USB NICs reject the cmdlet but accept the netsh equivalent.
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $mask = Convert-PrefixLengthToNetmask -PrefixLength $PrefixLength
            & netsh interface ipv4 add address name="$AdapterName" address=$Ip mask=$mask 2>&1 | Out-Null
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        return [bool](Get-NetIPAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -IPAddress $Ip -ErrorAction SilentlyContinue)
    }
}

function Remove-TeamLanIpv4 {
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [Parameter(Mandatory = $true)][string]$Ip
    )
    $existing = Get-NetIPAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -IPAddress $Ip -ErrorAction SilentlyContinue
    if ($existing) {
        $existing | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
    }
}

function Reset-AdapterToDhcp {
    <#
    .SYNOPSIS
    Put an adapter back on DHCP and wait for the lease, default route and DNS to return.
    .DESCRIPTION
    Order matters: Remove-NetIPAddress alone does not restore DHCP - the interface keeps
    Dhcp=Disabled until it is set explicitly - and ipconfig /renew is what re-acquires the lease.
    Explicitly remove static unicast IPv4 addresses and static 0.0.0.0/0 default routes first so
    rollback and uninstall.ps1 leave zero stale static IPs or routes.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [string]$TeamIp = "",
        [int]$WaitSeconds = 25
    )
    Get-NetIPAddress -InterfaceAlias $AdapterName -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.PrefixOrigin -ne "WellKnown" } |
        Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
    Get-NetRoute -InterfaceAlias $AdapterName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
        Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & netsh interface ipv4 set address name="$AdapterName" source=dhcp 2>&1 | Out-Null
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    Set-NetIPInterface -InterfaceAlias $AdapterName -AddressFamily IPv4 -Dhcp Enabled -ErrorAction SilentlyContinue
    Set-DnsClientServerAddress -InterfaceAlias $AdapterName -ResetServerAddresses -ErrorAction SilentlyContinue
    & ipconfig /renew $AdapterName | Out-Null
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
        $snapshot = Get-TeamLanSnapshot -AdapterName $AdapterName -TeamIp $TeamIp
        if ($snapshot.Dhcp -eq 'Enabled' -and $snapshot.LanIp) { break }
    }
    return (Get-TeamLanSnapshot -AdapterName $AdapterName -TeamIp $TeamIp)
}

function Set-AdapterPinnedLan {
    <#
    .SYNOPSIS
    Convert the adapter to a static configuration that mirrors the current LAN lease (same IP,
    mask, gateway and DNS servers). Only called after DHCP and the team address refused to
    coexist. Returns the netsh exit code so the caller can report a rejected configuration.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [Parameter(Mandatory = $true)][string]$Ip,
        [int]$PrefixLength = 24,
        [string]$Gateway = "",
        [string[]]$DnsServers = @()
    )
    $mask = Convert-PrefixLengthToNetmask -PrefixLength $PrefixLength
    $output = @()
    $exit = 1
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($Gateway) {
            # No gwmetric override: the route metric stays whatever Windows assigns for this adapter,
            # so a dual-homed PC does not see this NIC steal an existing default route.
            $output = & netsh interface ipv4 set address name="$AdapterName" source=static address=$Ip mask=$mask gateway=$Gateway 2>&1
        }
        else {
            $output = & netsh interface ipv4 set address name="$AdapterName" source=static address=$Ip mask=$mask gateway=none 2>&1
        }
        $exit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    if (@($DnsServers).Count -gt 0) {
        Set-DnsClientServerAddress -InterfaceAlias $AdapterName -ServerAddresses ([string[]]$DnsServers) -ErrorAction SilentlyContinue
    }
    return [pscustomobject]@{
        ExitCode = $exit
        Output   = (@($output) -join ' ').Trim()
    }
}

function New-TeamLanResult {
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [Parameter(Mandatory = $true)][string]$TeamIp,
        [bool]$Ok,
        [string]$Mode,
        [string]$Detail,
        [string[]]$Actions = @(),
        $Internet = $null
    )
    $snapshot = Get-TeamLanSnapshot -AdapterName $AdapterName -TeamIp $TeamIp
    $internetOk = $false
    if ($null -ne $Internet) { $internetOk = [bool]$Internet.Ok }
    return [pscustomobject]@{
        Ok         = $Ok
        Mode       = $Mode
        Detail     = $Detail
        Adapter    = $AdapterName
        TeamIp     = $TeamIp
        LanIp      = $snapshot.LanIp
        Gateway    = $snapshot.Gateway
        DnsServers = @($snapshot.DnsServers)
        Dhcp       = $snapshot.Dhcp
        InternetOk = $internetOk
        Actions    = @($Actions)
    }
}

function Set-TeamLanAddress {
    <#
    .SYNOPSIS
    Give one adapter the team address without making anything worse. Returns what happened.
    .OUTPUTS
    PSCustomObject: Ok, Mode, Detail, Adapter, TeamIp, LanIp, Gateway, DnsServers, Dhcp,
    InternetOk, Actions.
    Mode is one of:
      already      - team address was already there (nothing was changed)
      alias        - added as a secondary address, DHCP and internet untouched
      repaired     - the OS dropped DHCP, it was re-enabled and the lease came back
      pinned       - the LAN lease was pinned as static so it can coexist with the team address
      team-only    - no internet on this wire before or after (normal on the robot/cart LAN)
      replaced     - the operator asked to replace the adapter's settings (no gateway)
      rolled-back  - the internet could not be kept; DHCP restored, team address removed
      failed       - the address could not be configured, or nothing could be restored
    #>
    param(
        [Parameter(Mandatory = $true)][string]$AdapterName,
        [Parameter(Mandatory = $true)][string]$TeamIp,
        [int]$PrefixLength = 24,
        # network-backup.json payload: the LAN config captured before any change was made.
        $Backup = $null,
        # network-state.json path: lets a stale pin be re-examined instead of trusted forever.
        [string]$StatePath = "",
        # Operator explicitly chose to replace the adapter's settings (already warned).
        [switch]$ReplaceAddress,
        # Guard against infinite recursion on stale-pin re-examination.
        [switch]$NoRecurse
    )

    $actions = New-Object System.Collections.Generic.List[string]
    $teamSubnet = Get-TeamLanSubnet -TeamIp $TeamIp

    if ($ReplaceAddress) {
        $replace = Set-AdapterPinnedLan -AdapterName $AdapterName -Ip $TeamIp -PrefixLength $PrefixLength -Gateway "" -DnsServers @()
        if ($replace.ExitCode -eq 0) {
            Add-TeamLanIpv4 -AdapterName $AdapterName -Ip $TeamIp -PrefixLength $PrefixLength | Out-Null
            $actions.Add("replaced adapter settings with static $TeamIp/$PrefixLength (no gateway)")
            $detail = "adapter replaced with static $TeamIp/$PrefixLength as requested - this PC has no internet on '$AdapterName'"
            return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $true -Mode 'replaced' -Detail $detail -Actions $actions.ToArray())
        }
        $actions.Add("failed to replace adapter settings (netsh exit $($replace.ExitCode): $($replace.Output))")
        $detail = "failed to replace '$AdapterName' with static $TeamIp/$PrefixLength (netsh exit $($replace.ExitCode))"
        return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $false -Mode 'failed' -Detail $detail -Actions $actions.ToArray())
    }

    $before = Get-TeamLanSnapshot -AdapterName $AdapterName -TeamIp $TeamIp
    $internetBefore = Test-TeamLanInternet -AdapterName $AdapterName -Gateway $before.Gateway -DnsServers $before.DnsServers
    $hadInternet = [bool]$internetBefore.Ok
    $requireDns = [bool]$internetBefore.DnsOk

    # Candidate LAN configuration to pin if DHCP and the team address cannot coexist.
    $pinIp = $before.LanIp
    $pinPrefix = $before.LanPrefixLength
    $pinGateway = $before.Gateway
    $pinDns = @($before.DnsServers)
    if (-not $pinIp -and $null -ne $Backup -and [string]$Backup.adapter -eq $AdapterName) {
        $backupAddresses = @($Backup.addresses)
        if ($backupAddresses.Count -gt 0 -and $backupAddresses[0].ip) {
            $pinIp = [string]$backupAddresses[0].ip
            $pinPrefix = if ($backupAddresses[0].prefix_length) { [int]$backupAddresses[0].prefix_length } else { 24 }
        }
        $backupGateways = @($Backup.gateways | Where-Object { $_ })
        if (-not $pinGateway -and $backupGateways.Count -gt 0) { $pinGateway = [string]$backupGateways[0] }
        if (@($pinDns).Count -eq 0) { $pinDns = @($Backup.dns_servers | Where-Object { $_ }) }
    }
    # Never pin an address that belongs to the team/robot subnet or to APIPA space.
    if ($pinIp -like "$teamSubnet.*" -or $pinIp -like '169.254.*') { $pinIp = "" }

    # 1. Already configured: never disturb a working adapter. The one exception is a pin that
    # has gone stale (DHCP off, no internet) - re-examine it instead of trusting the record.
    if ($before.HasTeamIp) {
        $recordedMode = ""
        if ($StatePath) {
            $previous = Read-TeamLanState -Path $StatePath
            if ($null -ne $previous) { $recordedMode = [string]$previous.mode }
        }
        if ($NoRecurse -or $hadInternet -or $before.Dhcp -eq 'Enabled' -or $recordedMode -ne 'pinned') {
            $detail = if ($hadInternet) {
                "$TeamIp already configured on '$AdapterName' and internet is up ($($internetBefore.Detail))"
            }
            else {
                "$TeamIp already configured on '$AdapterName'; this wire has no internet ($($internetBefore.Detail))"
            }
            return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $true -Mode 'already' -Detail $detail -Actions $actions.ToArray() -Internet $internetBefore)
        }
        # Stale pin: DHCP is off, the pinned gateway is unreachable. Try to get a real lease back.
        $actions.Add("recorded mode was 'pinned' but the internet is down - re-examining the adapter")
        $renewed = Reset-AdapterToDhcp -AdapterName $AdapterName -TeamIp $TeamIp -WaitSeconds 12
        if (-not $renewed.LanIp -or -not $renewed.HasDefaultRoute) {
            # No DHCP server on this wire: keep the team address and report it honestly.
            Add-TeamLanIpv4 -AdapterName $AdapterName -Ip $TeamIp -PrefixLength $PrefixLength | Out-Null
            $detail = "$TeamIp kept on '$AdapterName'; this wire has no DHCP lease or gateway, so the pinned internet address cannot be repaired here (docked/cart LAN) - re-run the wizard on the internet wire"
            return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $true -Mode 'team-only' -Detail $detail -Actions $actions.ToArray())
        }
        return (Set-TeamLanAddress -AdapterName $AdapterName -TeamIp $TeamIp -PrefixLength $PrefixLength -Backup $Backup -StatePath $StatePath -NoRecurse)
    }

    # 2. Add the team address as a secondary address.
    Add-TeamLanIpv4 -AdapterName $AdapterName -Ip $TeamIp -PrefixLength $PrefixLength | Out-Null
    $actions.Add("added $TeamIp/$PrefixLength to '$AdapterName'")
    $afterAdd = Get-TeamLanSnapshot -AdapterName $AdapterName -TeamIp $TeamIp
    if (-not $afterAdd.HasTeamIp) {
        $detail = "$TeamIp could not be added to '$AdapterName' - check the adapter name and re-run with Administrator rights"
        return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $false -Mode 'failed' -Detail $detail -Actions $actions.ToArray())
    }
    $internetAfter = Wait-TeamLanInternet -AdapterName $AdapterName -TimeoutSeconds 6 -RequireDns:$requireDns

    # 3. No internet existed here before the change: nothing to protect, keep the team address.
    #    (The robot/cart switch has no DHCP server or gateway by design.)
    if (-not $hadInternet) {
        $apipaText = if ($afterAdd.HasApipa) { ", APIPA lease present - no DHCP server on this wire" } else { "" }
        $detail = "team LAN only: $TeamIp/$PrefixLength is set on '$AdapterName' (no internet here before or after; DHCP $($afterAdd.Dhcp)$apipaText)"
        return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $true -Mode 'team-only' -Detail $detail -Actions $actions.ToArray() -Internet $internetAfter)
    }

    # 4. Internet existed before: losing it is a regression this function must undo.
    if ((Test-TeamLanInternetPreserved -After $internetAfter -Before $internetBefore) -and ($afterAdd.Dhcp -eq 'Enabled' -or $before.Dhcp -ne 'Enabled')) {
        $detail = "$TeamIp/$PrefixLength added as a secondary address; connection and internet untouched"
        return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $true -Mode 'alias' -Detail $detail -Actions $actions.ToArray() -Internet $internetAfter)
    }

    if ($before.Dhcp -eq 'Enabled' -and ($afterAdd.Dhcp -ne 'Enabled' -or -not (Test-TeamLanInternetPreserved -After $internetAfter -Before $internetBefore))) {
        $renewed = Reset-AdapterToDhcp -AdapterName $AdapterName -TeamIp $TeamIp -WaitSeconds 15
        $actions.Add("the address change turned DHCP off; re-enabled the adapter and renewed the lease")
        Add-TeamLanIpv4 -AdapterName $AdapterName -Ip $TeamIp -PrefixLength $PrefixLength | Out-Null
        $internetRenewed = Wait-TeamLanInternet -AdapterName $AdapterName -TimeoutSeconds 10 -RequireDns:$requireDns
        $both = Get-TeamLanSnapshot -AdapterName $AdapterName -TeamIp $TeamIp
        if ($both.HasTeamIp -and $both.Dhcp -eq 'Enabled' -and (Test-TeamLanInternetPreserved -After $internetRenewed -Before $internetBefore)) {
            $detail = "$TeamIp/$PrefixLength added; DHCP lease, gateway and internet re-established"
            return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $true -Mode 'repaired' -Detail $detail -Actions $actions.ToArray() -Internet $internetRenewed)
        }
        if ($renewed.LanIp -and $renewed.LanIp -notlike "$teamSubnet.*" -and $renewed.LanIp -notlike '169.254.*') {
            $pinIp = $renewed.LanIp
            $pinPrefix = $renewed.LanPrefixLength
            $pinGateway = $renewed.Gateway
            $pinDns = @($renewed.DnsServers)
        }
    }

    # 5. DHCP and the team address are mutually exclusive on this Windows build: pin the LAN
    #    configuration statically so gateway, DNS and internet survive next to the team address.
    if ($pinIp) {
        $pin = Set-AdapterPinnedLan -AdapterName $AdapterName -Ip $pinIp -PrefixLength $pinPrefix -Gateway $pinGateway -DnsServers $pinDns
        $actions.Add("pinned the LAN configuration as static $pinIp/$pinPrefix (gateway $pinGateway)")
        if ($pin.ExitCode -ne 0) { $actions.Add("netsh reported exit $($pin.ExitCode): $($pin.Output)") }
        Add-TeamLanIpv4 -AdapterName $AdapterName -Ip $TeamIp -PrefixLength $PrefixLength | Out-Null
        $internetPinned = Wait-TeamLanInternet -AdapterName $AdapterName -TimeoutSeconds 12 -RequireDns:$requireDns
        $pinned = Get-TeamLanSnapshot -AdapterName $AdapterName -TeamIp $TeamIp
        if ($pin.ExitCode -eq 0 -and $pinned.HasTeamIp -and (Test-TeamLanInternetPreserved -After $internetPinned -Before $internetBefore)) {
            $detail = "$pinIp/$pinPrefix pinned as static because Windows will not hold DHCP and $TeamIp together - internet and the team LAN both work; reserve $pinIp for this PC in the DHCP server"
            return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $true -Mode 'pinned' -Detail $detail -Actions $actions.ToArray() -Internet $internetPinned)
        }
    }

    # 6. Nothing kept the internet up: restore what the machine had before this call.
    Remove-TeamLanIpv4 -AdapterName $AdapterName -Ip $TeamIp
    if ($before.Dhcp -ne 'Enabled' -and $pinIp) {
        $restorePin = Set-AdapterPinnedLan -AdapterName $AdapterName -Ip $pinIp -PrefixLength $pinPrefix -Gateway $pinGateway -DnsServers $pinDns
        $internetRestored = Wait-TeamLanInternet -AdapterName $AdapterName -TimeoutSeconds 10 -RequireDns:$requireDns
        $actions.Add("rolled back to original static $pinIp/$pinPrefix without $TeamIp")
        if ($restorePin.ExitCode -eq 0 -and (Test-TeamLanInternetPreserved -After $internetRestored -Before $internetBefore)) {
            $detail = "could not keep $TeamIp and the internet together; restored original static $pinIp/$pinPrefix and internet is back, so the team LAN is not configured on this adapter"
            return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $false -Mode 'rolled-back' -Detail $detail -Actions $actions.ToArray() -Internet $internetRestored)
        }
        $detail = "internet was reachable on '$AdapterName' before the change and is not reachable after restoring static $pinIp/$pinPrefix (exit $($restorePin.ExitCode))"
        return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $false -Mode 'failed' -Detail $detail -Actions $actions.ToArray() -Internet $internetRestored)
    }

    $restored = Reset-AdapterToDhcp -AdapterName $AdapterName -TeamIp $TeamIp -WaitSeconds 15
    $internetRestored = Wait-TeamLanInternet -AdapterName $AdapterName -TimeoutSeconds 10 -RequireDns:$requireDns
    $actions.Add("rolled back to DHCP without $TeamIp")
    if (Test-TeamLanInternetPreserved -After $internetRestored -Before $internetBefore) {
        $restoredIp = if ($restored.LanIp) { $restored.LanIp } else { "no lease yet" }
        $detail = "could not keep $TeamIp and the internet together; DHCP restored ($restoredIp) and internet is back, so the team LAN is not configured on this adapter - run the wizard again on the wire that has the pit/cart LAN"
        return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $false -Mode 'rolled-back' -Detail $detail -Actions $actions.ToArray() -Internet $internetRestored)
    }
    $dhcpState = $restored.Dhcp
    $detail = "internet was reachable on '$AdapterName' before the change and is not reachable after restoring DHCP (Dhcp=$dhcpState, address=$(if ($restored.LanIp) { $restored.LanIp } else { 'none' })) - check the cable/switch and run 'ipconfig /renew'"
    return (New-TeamLanResult -AdapterName $AdapterName -TeamIp $TeamIp -Ok $false -Mode 'failed' -Detail $detail -Actions $actions.ToArray() -Internet $internetRestored)
}

function Read-TeamLanState {
    <#
    .SYNOPSIS
    Parse network-state.json written by Write-TeamLanState. Returns $null when absent/unreadable.
    #>
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path $Path)) { return $null }
    try {
        return (Get-Content -Path $Path -Raw | ConvertFrom-Json)
    }
    catch {
        return $null
    }
}

function Test-TeamLanStateHealthy {
    <#
    .SYNOPSIS
    Did the recorded addressing decision actually leave this machine usable?
    #>
    param($State)
    if ($null -eq $State) { return $false }
    return -not ($State.mode -eq 'rolled-back' -or $State.mode -eq 'failed')
}

function Write-TeamLanState {
    <#
    .SYNOPSIS
    Persist what Set-TeamLanAddress decided so diagnose-link.ps1 / verify-node.ps1 can report
    (and re-examine) it without guessing from current addresses.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)]$Result
    )
    $payload = [ordered]@{
        adapter     = $Result.Adapter
        mode        = $Result.Mode
        ok          = [bool]$Result.Ok
        team_ip     = $Result.TeamIp
        lan_ip      = $Result.LanIp
        gateway     = $Result.Gateway
        dns_servers = @($Result.DnsServers)
        dhcp        = $Result.Dhcp
        internet_ok = [bool]$Result.InternetOk
        detail      = $Result.Detail
        actions     = @($Result.Actions)
        recorded_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    }
    try {
        $dir = Split-Path -Path $Path -Parent
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        [System.IO.File]::WriteAllText($Path, ($payload | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
    }
    catch {
        Write-Warning "Could not write $Path : $($_.Exception.Message)"
    }
}
