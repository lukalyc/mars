<#
.SYNOPSIS
Zero-impact mock-test installer and runner for the existing Windows 11 Pit PC.
Copy this script, pit-mock-config.yaml, and team118-mars-0.1.0-mocktest.zip
to a folder on the Pit PC, then run:
  powershell -ExecutionPolicy Bypass -File .\setup-and-run-pit-pc.ps1

Optional flags:
  -ConfigureNic "<AdapterName>"  (Run as Admin) Sets Pit wired Ethernet to 10.1.18.240/24 (no gateway).
  -ResetData                     Clears C:\FRC_MatchData_MockTest before starting.
#>
param(
    [string]$PackageZip = "",
    [string]$InstallDir = "C:\Team118_MockTest",
    [string]$ConfigureNic = "",
    [switch]$ResetData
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

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $PackageZip) {
    $foundZip = Get-ChildItem -Path $ScriptDir -Filter "team118-mars-*.zip" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $foundZip) {
        $foundZip = Get-ChildItem -Path $ScriptDir -Filter "team118-pit-advantagescope-*.zip" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    }
    if (-not $foundZip) {
        $parentReleases = Join-Path (Split-Path -Parent $ScriptDir) "releases"
        if (Test-Path $parentReleases) {
            $foundZip = Get-ChildItem -Path $parentReleases -Filter "team118-mars-*.zip" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if (-not $foundZip) {
                $foundZip = Get-ChildItem -Path $parentReleases -Filter "team118-pit-advantagescope-*.zip" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
            }
        }
    }
    if (-not $foundZip) {
        throw "Could not find team118-mars-*.zip next to this script. Pass -PackageZip <path>."
    }
    $PackageZip = $foundZip.FullName
}

if ($ConfigureNic) {
    Write-Host "Configuring Pit wired adapter '$ConfigureNic' to static 10.1.18.240/24 (no gateway)..." -ForegroundColor Cyan
    & netsh interface ipv4 set address name="$ConfigureNic" source=static address=10.1.18.240 mask=255.255.255.0 gateway=none | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Set-NetIPInterface -InterfaceAlias $ConfigureNic -AddressFamily IPv4 -Dhcp Disabled -ErrorAction SilentlyContinue
        Get-NetIPAddress -InterfaceAlias $ConfigureNic -AddressFamily IPv4 -PolicyStore PersistentStore -ErrorAction SilentlyContinue |
            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        New-NetIPAddress -InterfaceAlias $ConfigureNic -IPAddress "10.1.18.240" -PrefixLength 24 -PolicyStore PersistentStore | Out-Null
    }
    Set-NetConnectionProfile -InterfaceAlias $ConfigureNic -NetworkCategory Private -ErrorAction SilentlyContinue
    Write-Host "Pit adapter '$ConfigureNic' set to 10.1.18.240/24 (no gateway)." -ForegroundColor Green
}

if ($ResetData -and (Test-Path "C:\FRC_MatchData_MockTest")) {
    Write-Host "Clearing C:\FRC_MatchData_MockTest..." -ForegroundColor Yellow
    Remove-Item -Path "C:\FRC_MatchData_MockTest" -Recurse -Force
}

$VenvPython = Join-Path $InstallDir "venv\Scripts\python.exe"
$ZipHash = (Get-FileHash -Path $PackageZip -Algorithm SHA256).Hash.ToLowerInvariant()
$StampFile = Join-Path $InstallDir ".installed-zip.sha256"
$InstalledHash = if (Test-Path $StampFile) { (Get-Content -Path $StampFile -Raw).Trim().ToLowerInvariant() } else { "" }

if (-not (Test-Path $VenvPython) -or ($InstalledHash -ne $ZipHash)) {
    Write-Host "Unpacking $PackageZip into $InstallDir..." -ForegroundColor Cyan
    if (Test-Path $InstallDir) {
        Remove-Item -Path $InstallDir -Recurse -Force
    }
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    Expand-Archive -Path $PackageZip -DestinationPath $InstallDir -Force

    $basePy = (Get-Command python -ErrorAction SilentlyContinue)
    if (-not $basePy) {
        throw "Python 3.10+ is required on the Pit PC. Install Python 3.12 (e.g. 'winget install Python.Python.3.12') and re-run."
    }
    Write-Host "Creating isolated venv at $InstallDir\venv using $($basePy.Source)..." -ForegroundColor Cyan
    & $basePy.Source -m venv (Join-Path $InstallDir "venv")
    if ($LASTEXITCODE -ne 0) { throw "Failed to create Python venv." }

    $WheelDir = Join-Path $InstallDir "wheelhouse"
    Write-Host "Installing Team 118 packages offline from wheelhouse..." -ForegroundColor Cyan
    & $VenvPython -m pip install --no-input --no-index --find-links $WheelDir frc-match-core pit-agent
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Offline wheelhouse install hit a Python version mismatch; falling back to source install..."
        & $VenvPython -m pip install --no-input (Join-Path $InstallDir "src\shared") (Join-Path $InstallDir "src\pit-agent")
        if ($LASTEXITCODE -ne 0) { throw "pip install failed." }
    }
    Set-Content -Path $StampFile -Value $ZipHash -Encoding ASCII
}

$ConfigSrc = Join-Path $ScriptDir "pit-mock-config.yaml"
$ConfigDst = Join-Path $InstallDir "pit-mock-config.yaml"
if (Test-Path $ConfigSrc) {
    Copy-Item -Path $ConfigSrc -Destination $ConfigDst -Force
}

Write-Host "`n=== Team 118 Mock Test — Pit Sync Agent ===" -ForegroundColor Green
$hasPitIp = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -eq "10.1.18.240" }
$hasPitIpPersist = Get-NetIPAddress -AddressFamily IPv4 -PolicyStore PersistentStore -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -eq "10.1.18.240" }
if ($hasPitIp) {
    Write-Host "[OK] Pit IP 10.1.18.240 is active on adapter: $($hasPitIp.InterfaceAlias)" -ForegroundColor Green
} elseif ($hasPitIpPersist) {
    Write-Host "[OK] Pit IP 10.1.18.240 is configured on '$($hasPitIpPersist.InterfaceAlias)' (waiting for Ethernet cable link-up)." -ForegroundColor Green
} else {
    Write-Warning "IP 10.1.18.240 is NOT currently assigned. Run once as Admin with -ConfigureNic `"Ethernet 2`" (find name via Get-NetAdapter)."
}

Write-Host "Pit Dashboard : http://127.0.0.1:8090" -ForegroundColor Cyan
Write-Host "Watching Cart : http://10.1.18.250:8080" -ForegroundColor Cyan
Write-Host "Archive Folder: C:\FRC_MatchData_MockTest" -ForegroundColor Cyan
Write-Host "Log File      : C:\FRC_MatchData_MockTest\logs\pit-agent.log" -ForegroundColor Cyan
Write-Host "Google Drive  : DISABLED (mock test mode)`n" -ForegroundColor Yellow

Start-Job -ScriptBlock {
    Start-Sleep -Seconds 2
    Start-Process "http://127.0.0.1:8090"
} | Out-Null

& $VenvPython -m pit_agent.app --config $ConfigDst
