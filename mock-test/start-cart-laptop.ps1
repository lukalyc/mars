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

# Disable Windows Console QuickEdit so clicking inside the terminal never freezes Python!
try {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class ConsoleHelper {
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GetStdHandle(int nStdHandle);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GetConsoleMode(IntPtr hConsoleHandle, out uint lpMode);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetConsoleMode(IntPtr hConsoleHandle, uint dwMode);
    public static void DisableQuickEdit() {
        IntPtr handle = GetStdHandle(-10);
        if (GetConsoleMode(handle, out uint mode)) {
            mode &= ~0x0040u; // ENABLE_QUICK_EDIT_MODE
            mode |= 0x0080u;  // ENABLE_EXTENDED_FLAGS
            SetConsoleMode(handle, mode);
        }
    }
}
"@ -ErrorAction SilentlyContinue
    [ConsoleHelper]::DisableQuickEdit()
} catch {}

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RepoRoot

$ConfigPath = Join-Path $RepoRoot "mock-test\cart-mock-config.yaml"

function Resolve-PythonExe {
    $bundledPy = Join-Path (Join-Path $RepoRoot "python") "python.exe"
    if (Test-Path $bundledPy) { return $bundledPy }
    $venvPy = Join-Path (Join-Path (Join-Path $RepoRoot ".venv") "Scripts") "python.exe"
    if (Test-Path $venvPy) { return $venvPy }
    foreach ($envName in @("mars", "pit-advantagescope")) {
        $condaPy = Join-Path $env:USERPROFILE ".conda\envs\$envName\python.exe"
        if (Test-Path $condaPy) { return $condaPy }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $cmd) { return $cmd.Source }
    throw "Python executable not found. Bundle python\, create .venv, or install the 'mars' conda env."
}

$PythonExe = Resolve-PythonExe

if (Test-Path (Join-Path $RepoRoot "shared")) {
    $env:PYTHONPATH = "$(Join-Path $RepoRoot 'shared');$(Join-Path $RepoRoot 'cart-hub\backend');$(Join-Path $RepoRoot 'pit-agent');$RepoRoot"
}

if ($ConfigureNic) {
    Write-Host "Configuring wired adapter '$ConfigureNic' to 10.1.18.250/24 via lan-address policy..." -ForegroundColor Cyan
    . (Join-Path (Join-Path $RepoRoot "deploy") "lan-address.ps1")
    $lanResult = Set-TeamLanAddress -AdapterName $ConfigureNic -TeamIp "10.1.18.250" -PrefixLength 24
    if (-not $lanResult.Ok) {
        throw "Failed to configure adapter '$ConfigureNic' for 10.1.18.250/24: $($lanResult.Detail)"
    }
    Write-Host "  [OK] LAN mode=$($lanResult.Mode): $($lanResult.Detail)" -ForegroundColor Green

    Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP-8080" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Any -InterfaceAlias $ConfigureNic | Out-Null
    Write-Host "Added Windows Firewall rule 'Team118-CartHub-HTTP' (TCP 8080) for Pit PC sync." -ForegroundColor Green
    Write-Host "Adapter '$ConfigureNic' configured successfully!" -ForegroundColor Green
}

if ($ResetData) {
    $MockDataDir = Join-Path $RepoRoot "data\mock_cart_hub"
    if (Test-Path $MockDataDir) {
        Write-Host "Clearing previous mock cart data ($MockDataDir)..." -ForegroundColor Yellow
        Remove-Item -Path $MockDataDir -Recurse -Force
    }
}

Write-Host "`n=== Team 118 Mock Test - Laptop as Cart Hub ===" -ForegroundColor Green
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

$fw = Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -ErrorAction SilentlyContinue
if (-not $fw) {
    Write-Warning "Firewall rule 'Team118-CartHub-HTTP' not found. If the Pit PC cannot reach http://10.1.18.250:8080, run once as Admin with -ConfigureNic or allow TCP 8080."
}

$wifiConflict = Get-NetRoute -DestinationPrefix "10.1.18.0/24" -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.InterfaceAlias -like "*Wi-Fi*" }
if ($wifiConflict) {
    Write-Warning "Wi-Fi currently has a competing route for 10.1.18.0/24 (NextHop $($wifiConflict.NextHop), Metric $($wifiConflict.RouteMetric))."
    Write-Warning "Turn Wi-Fi OFF while plugged into the testbed/Pit switch so Windows always routes 10.1.18.x out your wired Ethernet adapter!"
}

Write-Host "Cart UI        : http://127.0.0.1:8080" -ForegroundColor Cyan
Write-Host "DS Browser View: http://10.1.18.250:8080/ds" -ForegroundColor Cyan
Write-Host "Log File       : .\logs\mock_cart_hub\cart-hub.log" -ForegroundColor Cyan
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
