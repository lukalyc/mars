<#
.SYNOPSIS
Starts the real production Cart Hub pointed at the Competition-in-a-Box Simulator.
Optional flags:
  -SimIp "10.1.18.200"           IP of the simulator laptop.
  -ConfigureNic "<AdapterName>"  (Run as Admin) Sets static 10.1.18.250/24 + TCP 8080 firewall rule.
  -ResetData                     Clears ./data/drill_cart_hub before starting.
  -Kiosk                         Opens Edge in fullscreen kiosk mode.
#>
param(
    [string]$SimIp = "10.1.18.200",
    [string]$ConfigureNic = "",
    [switch]$ResetData,
    [switch]$Kiosk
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
    Write-Host "Configuring Cart adapter '$ConfigureNic' to 10.1.18.250/24 via lan-address policy..." -ForegroundColor Cyan
    . (Join-Path (Join-Path $RepoRoot "deploy") "lan-address.ps1")
    $lanResult = Set-TeamLanAddress -AdapterName $ConfigureNic -TeamIp "10.1.18.250" -PrefixLength 24
    if (-not $lanResult.Ok) {
        throw "Failed to configure adapter '$ConfigureNic' for 10.1.18.250/24: $($lanResult.Detail)"
    }
    Write-Host "  [OK] LAN mode=$($lanResult.Mode): $($lanResult.Detail)" -ForegroundColor Green

    Get-NetFirewallRule -DisplayName "Team118-CartHub-8080" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Any -InterfaceAlias $ConfigureNic | Out-Null
}

$DataDir = Join-Path $RepoRoot "data\drill_cart_hub"
if ($ResetData -and (Test-Path $DataDir)) {
    Write-Host "Resetting Cart drill data at $DataDir..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $DataDir
}
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$CfgPath = Join-Path $DataDir "cart-drill.yaml"
$YamlLines = @(
    "team_number: 118",
    "default_event_code: TXSIM",
    "cart_robot_ip: 10.1.18.250",
    "http_host: 0.0.0.0",
    "http_port: 8080",
    "control_allowed_ips:",
    "  - $SimIp",
    "roborio_host: $SimIp",
    "roborio_port: 2222",
    "roborio_username: lvuser",
    "roborio_password: `"`"",
    "roborio_log_paths:",
    "  - /U/logs",
    "  - /media/sda1/logs",
    "  - /home/lvuser/logs",
    "  - /U/ctre-logs",
    "  - /media/sda1/ctre-logs",
    "  - /home/lvuser/ctre-logs",
    "limelights:",
    "  - name: limelight-front",
    "    host: $SimIp",
    "    port: 5801",
    "  - name: limelight-back",
    "    host: $SimIp",
    "    port: 5802",
    "auto_pull_fms_logs: true",
    "auto_pull_non_fms_logs: true",
    "auto_pull_hoot_logs: true",
    "auto_pull_limelights: true",
    "auto_pull_media: true",
    "ffmpeg_enabled: true",
    "scan_system_drives: true",
    "enable_mdns: true",
    "data_dir: $($DataDir -replace '\\', '/')"
) -join "`n"

$Utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($CfgPath, $YamlLines + "`n", $Utf8NoBom)

if (Test-Path (Join-Path $RepoRoot "shared")) {
    $env:PYTHONPATH = "$(Join-Path $RepoRoot 'shared');$(Join-Path $RepoRoot 'cart-hub\backend');$(Join-Path $RepoRoot 'pit-agent')"
}

if ($Kiosk) {
    Start-Job -ScriptBlock {
        Start-Sleep -Seconds 2
        Start-Process "msedge.exe" -ArgumentList "--kiosk http://127.0.0.1:8080 --edge-kiosk-type=fullscreen"
    } | Out-Null
} else {
    Start-Job -ScriptBlock {
        Start-Sleep -Seconds 2
        Start-Process "http://127.0.0.1:8080"
    } | Out-Null
}

Write-Host "Starting Production Cart Hub (Drill Config: $CfgPath)..." -ForegroundColor Green
& $PythonExe -m cart_hub.app --config $CfgPath
