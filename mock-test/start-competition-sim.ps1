<#
.SYNOPSIS
Starts the Team 118 MARS Competition-in-a-Box Simulator & Director Console on a 3rd laptop.
Optional flags:
  -SimIp "10.1.18.200"           Static IP for this simulator laptop on the lab switch.
  -ConfigureNic "<AdapterName>"  (Run as Admin) Sets static $SimIp/24 + firewall rules.
  -CartUrl "http://10.1.18.250:8080"
  -PitUrl "http://10.1.18.240:8090"
  -RealLogsDir "<Path>"          Optional folder of real .wpilog files (defaults to $env:MARS_REAL_LOGS_DIR or ..\match-logs).
  -MockDriveDir "C:\FRC_MockDrive"
  -ConnectRobot                  Auto-connect simulated roboRIO + Limelights on startup.
  -ResetData                     Clears ./data/comp_sim before starting.
  -NoBrowser                     Do not auto-open the Director Console browser window.
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$SimIp = "10.1.18.200",
    [string]$ConfigureNic = "",
    [string]$CartUrl = "http://10.1.18.250:8080",
    [string]$PitUrl = "http://10.1.18.240:8090",
    [string]$RealLogsDir = "",
    [string]$MockDriveDir = "C:\FRC_MockDrive",
    [switch]$ConnectRobot,
    [switch]$ResetData,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RepoRoot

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

if (-not $RealLogsDir) {
    if ($env:MARS_REAL_LOGS_DIR) {
        $RealLogsDir = $env:MARS_REAL_LOGS_DIR
    }
    else {
        $RealLogsDir = Join-Path (Split-Path -Parent $RepoRoot) "match-logs"
    }
}

if ($ConfigureNic) {
    Write-Host "Configuring wired adapter '$ConfigureNic' to $SimIp/24 via lan-address policy..." -ForegroundColor Cyan
    . (Join-Path (Join-Path $RepoRoot "deploy") "lan-address.ps1")
    $lanResult = Set-TeamLanAddress -AdapterName $ConfigureNic -TeamIp $SimIp -PrefixLength 24
    if (-not $lanResult.Ok) {
        throw "Failed to configure adapter '$ConfigureNic' for $SimIp/24: $($lanResult.Detail)"
    }
    Write-Host "  [OK] LAN mode=$($lanResult.Mode): $($lanResult.Detail)" -ForegroundColor Green

    foreach ($p in @(8099, 2222, 5801, 5802)) {
        $rule = "Team118-CompSim-$p"
        Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
        New-NetFirewallRule -DisplayName $rule -Direction Inbound -Protocol TCP -LocalPort $p -Action Allow -Profile Any -InterfaceAlias $ConfigureNic | Out-Null
    }
}

$WorkDir = Join-Path $RepoRoot "data\comp_sim"
if ($ResetData -and (Test-Path $WorkDir)) {
    Write-Host "Resetting simulator data at $WorkDir..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $WorkDir
}

if (Test-Path (Join-Path $RepoRoot "shared")) {
    $env:PYTHONPATH = "$(Join-Path $RepoRoot 'shared');$(Join-Path $RepoRoot 'cart-hub\backend');$(Join-Path $RepoRoot 'pit-agent');$RepoRoot"
}

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        Start-Sleep -Seconds 2
        Start-Process "http://127.0.0.1:8099"
    } | Out-Null
}

Write-Host "Starting Team 118 Competition Simulator (Director Console: http://127.0.0.1:8099)..." -ForegroundColor Green
$argsList = @(
    "-m", "tools.competition_sim",
    "--work-dir", $WorkDir,
    "--host", "0.0.0.0",
    "--port", "8099",
    "--cart-url", $CartUrl,
    "--pit-url", $PitUrl,
    "--mock-drive-dir", $MockDriveDir
)
if ($RealLogsDir -and (Test-Path $RealLogsDir)) {
    $argsList += @("--real-logs-dir", $RealLogsDir)
}
if ($ConnectRobot) {
    $argsList += "--connect-robot"
}

& $PythonExe @argsList
