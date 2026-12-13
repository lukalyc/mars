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

$PythonExe = Join-Path $env:USERPROFILE ".conda\envs\mars\python.exe"
if (-not (Test-Path $PythonExe)) {
    throw "Conda env python not found at $PythonExe."
}

if ($ConfigureNic) {
    Write-Host "Configuring Cart adapter '$ConfigureNic' to static 10.1.18.250/24..." -ForegroundColor Cyan
    & netsh interface ipv4 set address name="$ConfigureNic" source=static address=10.1.18.250 mask=255.255.255.0 gateway=none | Out-Null
    $rule = "Team118-CartHub-8080"
    & netsh advfirewall firewall delete rule name="$rule" | Out-Null
    & netsh advfirewall firewall add rule name="$rule" dir=in action=allow protocol=TCP localport=8080 | Out-Null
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
    "roborio_host: $SimIp",
    "roborio_port: 2222",
    "roborio_username: lvuser",
    "roborio_password: `"`"",
    "roborio_log_paths:",
    "  - /U/logs",
    "  - /home/lvuser/logs",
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

$env:PYTHONPATH = "$(Join-Path $RepoRoot 'shared');$(Join-Path $RepoRoot 'cart-hub\backend');$(Join-Path $RepoRoot 'pit-agent')"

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
