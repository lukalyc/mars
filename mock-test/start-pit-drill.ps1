<#
.SYNOPSIS
Starts the real production Pit Agent pointed at the Competition-in-a-Box Simulator TBA & Local Mock Drive.
Optional flags:
  -SimIp "10.1.18.200"           IP of the simulator laptop.
  -CartUrl "http://10.1.18.250:8080"
  -MockDriveDir "C:\FRC_MockDrive"
  -UseRealDrive                  Use real rclone `team118-gdrive:` instead of local mock folder.
  -ConfigureNic "<AdapterName>"  (Run as Admin) Sets static 10.1.18.240/24 via lan-address policy.
  -EnableTba                     Opt in to polling the simulator TBA v3 endpoint (disabled by default in v1.2+).
  -ResetData                     Clears ./data/drill_pit_agent and C:\FRC_MatchData_Drill before starting.
#>
param(
    [string]$SimIp = "10.1.18.200",
    [string]$CartUrl = "http://10.1.18.250:8080",
    [string]$MockDriveDir = "C:\FRC_MockDrive",
    [switch]$UseRealDrive,
    [string]$ConfigureNic = "",
    [switch]$EnableTba,
    [switch]$ResetData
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

if ($ConfigureNic) {
    Write-Host "Configuring Pit adapter '$ConfigureNic' to 10.1.18.240/24 via lan-address policy..." -ForegroundColor Cyan
    . (Join-Path (Join-Path $RepoRoot "deploy") "lan-address.ps1")
    $lanResult = Set-TeamLanAddress -AdapterName $ConfigureNic -TeamIp "10.1.18.240" -PrefixLength 24
    if (-not $lanResult.Ok) {
        throw "Failed to configure adapter '$ConfigureNic' for 10.1.18.240/24: $($lanResult.Detail)"
    }
    Write-Host "  [OK] LAN mode=$($lanResult.Mode): $($lanResult.Detail)" -ForegroundColor Green
}

$DataDir = Join-Path $RepoRoot "data\drill_pit_agent"
$ArchiveRoot = "C:\FRC_MatchData_Drill"

if ($ResetData) {
    if (Test-Path $DataDir) { Remove-Item -Recurse -Force $DataDir }
    if (Test-Path $ArchiveRoot) { Remove-Item -Recurse -Force $ArchiveRoot }
    if (-not $UseRealDrive -and (Test-Path $MockDriveDir)) {
        $testRoot = Join-Path $MockDriveDir "FRC_MatchData_TEST"
        if (Test-Path $testRoot) { Remove-Item -Recurse -Force $testRoot }
    }
}

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path $ArchiveRoot | Out-Null
if (-not $UseRealDrive) {
    New-Item -ItemType Directory -Force -Path $MockDriveDir | Out-Null
}

$RemoteSpec = if ($UseRealDrive) { "team118-gdrive:" } else { "local:$($MockDriveDir -replace '\\', '/')" }
$EventYear = (Get-Date).ToUniversalTime().Year
$TbaEnabledStr = $EnableTba.IsPresent.ToString().ToLowerInvariant()
$CfgPath = Join-Path $DataDir "pit-drill.yaml"
$YamlLines = @(
    "team_number: 118",
    "archive_root: $($ArchiveRoot -replace '\\', '/')",
    "data_dir: $($DataDir -replace '\\', '/')",
    "dashboard_host: 127.0.0.1",
    "dashboard_port: 8090",
    "cart_hub_url: $CartUrl",
    "enable_mdns: true",
    "poll_interval_seconds: 2.0",
    "rclone_enabled: true",
    "rclone_remote: `"$RemoteSpec`"",
    "rclone_root_folder: FRC_MatchData_TEST",
    "active_event_code: TXSIM",
    "active_event_year: $EventYear",
    "tba_enabled: $TbaEnabledStr",
    "tba_api_key: sim-drill-key",
    "tba_base_url: http://$SimIp`:8099/api/v3",
    "tba_poll_interval_seconds: 15.0",
    "scan_system_drives: true"
) -join "`n"

$Utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($CfgPath, $YamlLines + "`n", $Utf8NoBom)

if (Test-Path (Join-Path $RepoRoot "shared")) {
    $env:PYTHONPATH = "$(Join-Path $RepoRoot 'shared');$(Join-Path $RepoRoot 'cart-hub\backend');$(Join-Path $RepoRoot 'pit-agent')"
}

Start-Job -ScriptBlock {
    Start-Sleep -Seconds 2
    Start-Process "http://127.0.0.1:8090"
} | Out-Null

Write-Host "Starting Production Pit Agent (Drill Config: $CfgPath, Drive: $RemoteSpec/FRC_MatchData_TEST)..." -ForegroundColor Green
& $PythonExe -m pit_agent.app --config $CfgPath
