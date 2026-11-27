<#
.SYNOPSIS
Idempotently provisions a Windows 11 ThinkCentre (or laptop) as the Team 118 Cart Hub appliance.
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$RobotNicName = "",
    [string]$PitNicName = "",
    [string]$RobotIp = "10.1.18.250",
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$AuthorizedSshKeyPath = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Invoke-Step {
    param([string]$Label, [scriptblock]$Action)
    if ($DryRun) {
        Write-Host "[DRY-RUN] $Label" -ForegroundColor Yellow
        return
    }
    Write-Host "[APPLY] $Label" -ForegroundColor Cyan
    & $Action
}

Write-Host "=== Team 118 Cart Hub Windows 11 Provisioner ===" -ForegroundColor Green
Write-Host "InstallRoot : $InstallRoot"
Write-Host "DataRoot    : $DataRoot"
Write-Host "RobotIp     : $RobotIp"
if ($DryRun) {
    Write-Host "Mode        : DRY-RUN (no system changes will be made)" -ForegroundColor Yellow
}

Write-Host "`nDetected Network Adapters:"
Get-NetAdapter -ErrorAction SilentlyContinue | Select-Object Name, InterfaceDescription, Status, LinkSpeed | Format-Table -AutoSize

# 1. Directories & Default Config
$LogsDir = Join-Path $DataRoot "logs"
$CartDataDir = Join-Path $DataRoot "cart_hub"
$ConfigPath = Join-Path $DataRoot "cart-config.yaml"
$FrontendDist = Join-Path (Join-Path (Join-Path $InstallRoot "current") "frontend") "cart-hub"

Invoke-Step "Create $InstallRoot, $DataRoot, $LogsDir, $CartDataDir" {
    foreach ($d in @($InstallRoot, $DataRoot, $LogsDir, $CartDataDir)) {
        if (-not (Test-Path $d)) {
            New-Item -ItemType Directory -Path $d -Force | Out-Null
        }
    }
}

if (-not (Test-Path $ConfigPath)) {
    $defaultYaml = @"
team_number: 118
default_event_code: TXHOU
cart_robot_ip: $RobotIp
http_host: 0.0.0.0
http_port: 8080
roborio_host: 10.1.18.2
roborio_port: 22
roborio_username: lvuser
roborio_password: ""
roborio_log_paths:
  - /U/logs
  - /media/sda1/logs
  - /home/lvuser/logs
limelights:
  - name: limelight-front
    host: 10.1.18.11
    port: 5801
  - name: limelight-back
    host: 10.1.18.12
    port: 5801
fms_log_max_age_days: 3
scan_system_drives: true
enable_mdns: true
enable_adb_adapter: true
enable_ifuse_adapter: false
enable_mass_storage_adapter: true
data_dir: $CartDataDir
log_dir: $LogsDir
frontend_dist_dir: $FrontendDist
"@
    Invoke-Step "Write default $ConfigPath" {
        Set-Content -Path $ConfigPath -Value $defaultYaml -Encoding UTF8
    }
}

# 2. Dual-NIC Configuration (Isolated Robot LAN with NO gateway + Pit DHCP)
if ($RobotNicName) {
    Invoke-Step "Configure Robot NIC '$RobotNicName' static $RobotIp/24 (no gateway)" {
        Get-NetIPAddress -InterfaceAlias $RobotNicName -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        Get-NetRoute -InterfaceAlias $RobotNicName -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
        Set-NetIPInterface -InterfaceAlias $RobotNicName -Dhcp Disabled | Out-Null
        New-NetIPAddress -InterfaceAlias $RobotNicName -IPAddress $RobotIp -PrefixLength 24 | Out-Null
        Set-NetConnectionProfile -InterfaceAlias $RobotNicName -NetworkCategory Private | Out-Null
    }
}
else {
    Write-Host "NOTE: Pass -RobotNicName '<Adapter>' to assign static $RobotIp/24." -ForegroundColor Yellow
}

if ($PitNicName) {
    Invoke-Step "Configure Pit NIC '$PitNicName' as DHCP (Private profile)" {
        Get-NetIPAddress -InterfaceAlias $PitNicName -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        Set-NetIPInterface -InterfaceAlias $PitNicName -Dhcp Enabled | Out-Null
        Set-NetConnectionProfile -InterfaceAlias $PitNicName -NetworkCategory Private | Out-Null
    }
}

# 3. FRC Radio Compliance (Disable Wi-Fi & Bluetooth + Ensure IP Routing Disabled)
Invoke-Step "Disable Wi-Fi and Bluetooth adapters & verify IPEnableRouter=0" {
    $wireless = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match "Wi-Fi|Wireless|Bluetooth" -or $_.InterfaceDescription -match "Wi-Fi|Wireless|Bluetooth|802\.11"
    }
    foreach ($adapter in $wireless) {
        if ($adapter.Status -ne "Disabled") {
            Disable-NetAdapter -Name $adapter.Name -Confirm:$false -ErrorAction SilentlyContinue
        }
    }
    Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" -Name "IPEnableRouter" -Value 0
}

# 4. Windows Firewall Rules
Invoke-Step "Ensure Firewall rules for Cart Hub HTTP (8080) and mDNS (UDP 5353)" {
    if (-not (Get-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "Team118-CartHub-HTTP" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Private,Domain | Out-Null
    }
    if (-not (Get-NetFirewallRule -DisplayName "Team118-CartHub-mDNS" -Direction Inbound -Protocol UDP -LocalPort 5353 -Action Allow -Profile Private,Domain | Out-Null)) {
        New-NetFirewallRule -DisplayName "Team118-CartHub-mDNS" -Direction Inbound -Protocol UDP -LocalPort 5353 -Action Allow -Profile Private,Domain | Out-Null
    }
}

# 5. Power & USB Selective Suspend Hardening
Invoke-Step "Disable sleep, hibernate, screen timeout, and USB selective suspend" {
    & powercfg /change standby-timeout-ac 0
    & powercfg /change standby-timeout-dc 0
    & powercfg /change monitor-timeout-ac 0
    & powercfg /change monitor-timeout-dc 0
    & powercfg /h off
    # Disable USB selective suspend (SUB_USB / USBSELECTSUSPEND) on AC and DC
    & powercfg /SETACVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
    & powercfg /SETDCVALUEINDEX SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
    & powercfg /SETACTIVE SCHEME_CURRENT
}

# 6. Built-in Windows OpenSSH Server for Wired AI/Maintainer Diagnostics
Invoke-Step "Enable Windows OpenSSH Server (sshd)" {
    $cap = Get-WindowsCapability -Online -Name "OpenSSH.Server~~~~0.0.1.0" -ErrorAction SilentlyContinue
    if ($null -ne $cap -and $cap.State -ne "Installed") {
        Add-WindowsCapability -Online -Name "OpenSSH.Server~~~~0.0.1.0" | Out-Null
    }
    Set-Service -Name sshd -StartupType Automatic -ErrorAction SilentlyContinue
    Start-Service -Name sshd -ErrorAction SilentlyContinue
    if ($AuthorizedSshKeyPath -and (Test-Path $AuthorizedSshKeyPath)) {
        $adminKeys = "C:\ProgramData\ssh\administrators_authorized_keys"
        $pubKey = (Get-Content -Path $AuthorizedSshKeyPath -Raw).Trim()
        Add-Content -Path $adminKeys -Value $pubKey
        & icacls $adminKeys /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null
    }
}

# 7. Kiosk Browser Launcher & Service Registration
$KioskLauncher = Join-Path $InstallRoot "launch-kiosk.ps1"
$KioskScriptBody = @'
$ErrorActionPreference = "SilentlyContinue"
$edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
if (-not (Test-Path $edge)) { $edge = "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe" }
$chrome = "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe"
$browser = if (Test-Path $edge) { $edge } elseif (Test-Path $chrome) { $chrome } else { $null }
if ($null -eq $browser) { throw "No Edge or Chrome binary found for kiosk mode." }
for ($i = 0; $i -lt 20; $i++) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:8080/api/health" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { break }
    } catch {}
    Start-Sleep -Seconds 1
}
& $browser --kiosk "http://127.0.0.1:8080" --noerrdialogs --disable-infobars --disable-pinch --overscroll-history-navigation=0
'@

Invoke-Step "Write $KioskLauncher and register kiosk logon task" {
    Set-Content -Path $KioskLauncher -Value $KioskScriptBody -Encoding UTF8
    $kioskAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$KioskLauncher`""
    $kioskTrigger = New-ScheduledTaskTrigger -AtLogOn
    Register-ScheduledTask -TaskName "Team118-CartKiosk" -Action $kioskAction -Trigger $kioskTrigger -Force | Out-Null
}

$CurrentBin = Join-Path (Join-Path $InstallRoot "current") "bin"
$WinSwExe = Join-Path $CurrentBin "winsw.exe"
$WinSwXmlSrc = Join-Path (Join-Path (Join-Path $InstallRoot "current") "deploy") "winsw\Team118-CartHub.xml"

Invoke-Step "Register Team118-CartHub service (WinSW or Scheduled Task)" {
    if ((Test-Path $WinSwExe) -and (Test-Path $WinSwXmlSrc)) {
        $svcExe = Join-Path $InstallRoot "Team118-CartHub.exe"
        $svcXml = Join-Path $InstallRoot "Team118-CartHub.xml"
        Copy-Item -Path $WinSwExe -Destination $svcExe -Force
        Copy-Item -Path $WinSwXmlSrc -Destination $svcXml -Force
        & $svcExe install | Out-Null
    }
    else {
        $pyExe = Join-Path (Join-Path (Join-Path $InstallRoot "current") "venv") "Scripts\python.exe"
        $action = New-ScheduledTaskAction -Execute $pyExe -Argument "-m cart_hub.app --config `"$ConfigPath`"" -WorkingDirectory (Join-Path $InstallRoot "current")
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName "Team118-CartHub" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    }
}

Write-Host "`nCart Hub provisioning finished." -ForegroundColor Green
