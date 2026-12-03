<#
.SYNOPSIS
Starts Cart Hub on this laptop (acting as the Robot Cart PC at 10.1.18.250).
Optional flags:
  -ConfigureNic "<AdapterName>"  (Run as Admin) Sets static 10.1.18.250/24 (no gateway) + TCP 8080 firewall rule.
  -ResetData                     Clears ./data/mock_cart_hub before starting for a clean test run.
  -Kiosk                         Opens Edge in fullscreen kiosk mode to mimic the cart touchscreen.
#>
param(
    [string]$ConfigureNic = "",
    [switch]$ResetData,
    [switch]$Kiosk
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RepoRoot

$ConfigPath = Join-Path $RepoRoot "mock-test\cart-mock-config.yaml"
$PythonExe = Join-Path $env:USERPROFILE ".conda\envs\pit-advantagescope\python.exe"
if (-not (Test-Path $PythonExe)) {
    throw "Conda env python not found at $PythonExe. Run 'conda activate pit-advantagescope' first."
}

if ($ConfigureNic) {
    Write-Host "Configuring wired adapter '$ConfigureNic' to static 10.1.18.250/24 (no gateway)..." -ForegroundColor Cyan
    & netsh interface ipv4 set address name="$ConfigureNic" source=static address=10.1.18.250 mask=255.255.255.0 gateway=none | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Set-NetIPInterface -InterfaceAlias $ConfigureNic -AddressFamily IPv4 -Dhcp Disabled -ErrorAction SilentlyContinue
        Get-NetIPAddress -InterfaceAlias $ConfigureNic -AddressFamily IPv4 -PolicyStore PersistentStore -ErrorAction SilentlyContinue |
            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        New-NetIPAddress -InterfaceAlias $ConfigureNic -IPAddress "10.1.18.250" -PrefixLength 24 -PolicyStore PersistentStore | Out-Null
    }
    Set-NetConnectionProfile -InterfaceAlias $ConfigureNic -NetworkCategory Private -ErrorAction SilentlyContinue

    if (-not (Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP-8080" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "Team118-CartHub-HTTP-8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Any | Out-Null
        Write-Host "Added Windows Firewall rule allowing TCP 8080 for Pit PC sync." -ForegroundColor Green
    }
    Write-Host "Adapter '$ConfigureNic' configured successfully!" -ForegroundColor Green
}

if ($ResetData) {
    $MockDataDir = Join-Path $RepoRoot "data\mock_cart_hub"
    if (Test-Path $MockDataDir) {
        Write-Host "Clearing previous mock cart data ($MockDataDir)..." -ForegroundColor Yellow
        Remove-Item -Path $MockDataDir -Recurse -Force
    }
}

Write-Host "`n=== Team 118 Mock Test — Laptop as Cart Hub ===" -ForegroundColor Green
$hasCartIp = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -eq "10.1.18.250" }
$hasCartIpPersist = Get-NetIPAddress -AddressFamily IPv4 -PolicyStore PersistentStore -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -eq "10.1.18.250" }
if ($hasCartIp) {
    Write-Host "[OK] Cart IP 10.1.18.250 is active on adapter: $($hasCartIp.InterfaceAlias)" -ForegroundColor Green
} elseif ($hasCartIpPersist) {
    Write-Host "[OK] Cart IP 10.1.18.250 is configured on '$($hasCartIpPersist.InterfaceAlias)' (waiting for Ethernet cable link-up)." -ForegroundColor Green
} else {
    Write-Warning "IP 10.1.18.250 is NOT currently assigned to any adapter on this laptop!"
    Write-Host "Plug in your USB-Ethernet dongle, find its name with 'Get-NetAdapter', and run (as Admin):" -ForegroundColor Yellow
    Write-Host "  powershell -ExecutionPolicy Bypass -File .\mock-test\start-cart-laptop.ps1 -ConfigureNic `"Ethernet`"" -ForegroundColor White
    Write-Host ""
}

$fw = Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP-8080" -ErrorAction SilentlyContinue
if (-not $fw) {
    Write-Warning "Firewall rule 'Team118-CartHub-HTTP-8080' not found. If the Pit PC cannot reach http://10.1.18.250:8080, run once as Admin with -ConfigureNic or allow TCP 8080."
}

Write-Host "Cart UI        : http://127.0.0.1:8080" -ForegroundColor Cyan
Write-Host "DS Browser View: http://10.1.18.250:8080/ds" -ForegroundColor Cyan
Write-Host "Press Ctrl+C in this window to stop Cart Hub.`n" -ForegroundColor DarkGray

# Open browser after brief delay so uvicorn binds port 8080
Start-Job -ScriptBlock {
    param($UseKiosk)
    Start-Sleep -Seconds 2
    if ($UseKiosk) {
        Start-Process "msedge.exe" "--kiosk http://127.0.0.1:8080 --edge-kiosk-type=fullscreen --no-first-run"
    } else {
        Start-Process "http://127.0.0.1:8080"
    }
} -ArgumentList $Kiosk.IsPresent | Out-Null

& $PythonExe -m cart_hub.app --config $ConfigPath
