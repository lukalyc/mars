<#
.SYNOPSIS
Starts the Team 118 MARS Competition-in-a-Box Simulator & Director Console on a 3rd laptop.
Optional flags:
  -SimIp "10.1.18.200"           Static IP for this simulator laptop on the lab switch.
  -ConfigureNic "<AdapterName>"  (Run as Admin) Sets static $SimIp/24 (no gateway) + firewall rules.
  -CartUrl "http://10.1.18.250:8080"
  -PitUrl "http://10.1.18.240:8090"
  -MockDriveDir "C:\FRC_MockDrive"
  -ResetData                     Clears ./data/comp_sim before starting.
  -NoBrowser                     Do not auto-open the Director Console browser window.
#>
param(
    [string]$SimIp = "10.1.18.200",
    [string]$ConfigureNic = "",
    [string]$CartUrl = "http://10.1.18.250:8080",
    [string]$PitUrl = "http://10.1.18.240:8090",
    [string]$RealLogsDir = "C:\Users\lryam\Documents\robonauts\software\match-logs",
    [string]$MockDriveDir = "C:\FRC_MockDrive",
    [switch]$ResetData,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RepoRoot

$PythonExe = Join-Path $env:USERPROFILE ".conda\envs\mars\python.exe"
if (-not (Test-Path $PythonExe)) {
    throw "Conda env python not found at $PythonExe. Run 'conda env create -f environment.yml' first."
}

if ($ConfigureNic) {
    Write-Host "Configuring wired adapter '$ConfigureNic' to static $SimIp/24..." -ForegroundColor Cyan
    & netsh interface ipv4 set address name="$ConfigureNic" source=static address=$SimIp mask=255.255.255.0 gateway=none | Out-Null
    foreach ($p in @(8099, 2222, 5801, 5802)) {
        $rule = "Team118-CompSim-$p"
        & netsh advfirewall firewall delete rule name="$rule" | Out-Null
        & netsh advfirewall firewall add rule name="$rule" dir=in action=allow protocol=TCP localport=$p | Out-Null
    }
}

$WorkDir = Join-Path $RepoRoot "data\comp_sim"
if ($ResetData -and (Test-Path $WorkDir)) {
    Write-Host "Resetting simulator data at $WorkDir..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $WorkDir
}

$env:PYTHONPATH = "$(Join-Path $RepoRoot 'shared');$(Join-Path $RepoRoot 'cart-hub\backend');$(Join-Path $RepoRoot 'pit-agent');$RepoRoot"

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

& $PythonExe @argsList
