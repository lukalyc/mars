<#
.SYNOPSIS
Make a Cart Hub PC boot straight into the fullscreen Cart Hub kiosk, with no login prompt.

.DESCRIPTION
The cart already runs Team118-CartHub as a service from boot, and Team118-CartKiosk opens the
browser - but that task is triggered AtLogOn, so a cart that reboots sits on the Windows sign-in
screen until somebody logs in. This script closes that gap:

  1. enables Windows auto-logon for the kiosk account (Winlogon AutoAdminLogon);
  2. keeps the sign-in/lock screen out of the way and stops the display timeout from asking for
     a password again;
  3. makes sure C:\Team118\launch-kiosk.ps1 and the Team118-CartKiosk task exist, point at that
     launcher, run without a time limit (the default kills the kiosk after 3 days) and start at
     logon;
  4. verifies Team118-CartHub is set to Automatic so the page it opens is already answering;
  5. prints what the next reboot will do, and how to undo it.

Re-run it any time; it is idempotent. Run as Administrator on the Cart Hub. Use -Revert to put
the sign-in screen back.

.SECURITY
The auto-logon password is stored in HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon
(DefaultPassword). That key is ACL'd to SYSTEM and Administrators, and the machine is a
physically-controlled cart PC, but anyone with local admin can read it. If that is not
acceptable, do not use auto-logon: log in manually and launch the kiosk shortcut instead.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\enable-cart-kiosk.ps1
.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\enable-cart-kiosk.ps1 -Revert
#>
param(
    [string]$UserName = "",
    [securestring]$Password,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [int]$Port = 8080,
    # Stay logged in even if somebody signs out or the session otherwise ends.
    [switch]$ForceOnLogoff,
    [switch]$Revert,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

$IsAdmin = Test-IsAdmin
$WinlogonKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
$EdgePolicyKey = "HKLM:\SOFTWARE\Policies\Microsoft\Edge"
$PersonalizationKey = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization"
$ConsoleLockKey = "HKLM:\SOFTWARE\Policies\Microsoft\Power\PowerSettings\0e796bdb-100d-47d6-a2d5-f7d2daa51f51"
$KioskLauncher = Join-Path $InstallRoot "launch-kiosk.ps1"
$CartUrl = "http://127.0.0.1:$Port"
$TaskName = "Team118-CartKiosk"
$ServiceName = "Team118-CartHub"

function Write-Step {
    param([string]$Label)
    if ($DryRun) { Write-Host "[DRY-RUN] $Label" -ForegroundColor Yellow }
    else { Write-Host "[APPLY]   $Label" -ForegroundColor Cyan }
}

Write-Host "=== Team 118 MARS - Cart Hub kiosk boot ===" -ForegroundColor Green
Write-Host "InstallRoot : $InstallRoot"
Write-Host "Cart URL    : $CartUrl"
Write-Host "Privileges  : $(if ($IsAdmin) { 'Administrator' } else { 'standard user (cannot change auto-logon)' })"
Write-Host "This script modifies Winlogon auto-logon, Edge/power policy and the kiosk task."

if (-not $IsAdmin -and -not $DryRun) {
    throw "Run this in an elevated PowerShell (auto-logon lives under HKLM)."
}

# ---------------------------------------------------------------- revert
if ($Revert) {
    Write-Step "Disable auto-logon and restore the sign-in screen"
    if (-not $DryRun) {
        Set-ItemProperty -Path $WinlogonKey -Name "AutoAdminLogon" -Value "0" -Type String
        foreach ($name in @("DefaultPassword", "DefaultUserName", "DefaultDomainName", "ForceAutoLogon")) {
            Remove-ItemProperty -Path $WinlogonKey -Name $name -ErrorAction SilentlyContinue
        }
        Remove-ItemProperty -Path $PersonalizationKey -Name "NoLockScreen" -ErrorAction SilentlyContinue
        Remove-ItemProperty -Path $ConsoleLockKey -Name "ACSettingIndex" -ErrorAction SilentlyContinue
        Remove-ItemProperty -Path $ConsoleLockKey -Name "DCSettingIndex" -ErrorAction SilentlyContinue
    }
    Write-Host "`nAuto-logon disabled. The next boot shows the normal Windows sign-in screen." -ForegroundColor Green
    Write-Host "The Team118-CartKiosk task is left in place; it still opens the kiosk after a manual logon." -ForegroundColor DarkGray
    exit 0
}

# ------------------------------------------------------- resolve the account
# The kiosk must run as the user that will be logged in, not necessarily the admin
# running this script - default to whoever is signed in on the console.
if (-not $UserName) {
    $UserName = (Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue).UserName
    if (-not $UserName) { $UserName = [Environment]::UserName }
}
if ($UserName -match '\\') {
    $domain = ($UserName -split '\\')[0]
    $account = ($UserName -split '\\')[1]
}
else {
    $domain = $env:COMPUTERNAME
    $account = $UserName
}
if ($domain -eq "MicrosoftAccount") {
    throw "'$UserName' is a Microsoft account. Auto-logon for an MSA needs the Microsoft password and breaks when it changes - create a local account for the cart instead (e.g. CartKiosk) and re-run with -UserName $env:COMPUTERNAME\CartKiosk."
}

$localUser = $null
try { $localUser = Get-LocalUser -Name $account -ErrorAction Stop } catch { $localUser = $null }
if ($null -eq $localUser) {
    Write-Warning "'$account' is not a local account on this PC. Auto-logon stores a local password, so a domain/MSA account may not work."
}
elseif (-not $localUser.Enabled) {
    throw "Local account '$account' is disabled - enable it before enabling auto-logon."
}

# --------------------------------------------------------------- password
$plainPassword = ""
if (-not $DryRun) {
    if (-not $Password) {
        Write-Host "`nEnter the Windows password for $domain\$account (needed for auto-logon):" -ForegroundColor Cyan
        $first = Read-Host -AsSecureString "  Password"
        $second = Read-Host -AsSecureString "  Confirm "
        $a = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($first))
        $b = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($second))
        if ($a -ne $b) { throw "Passwords did not match." }
        if ([string]::IsNullOrEmpty($a)) { throw "An empty password cannot be used for auto-logon." }
        $plainPassword = $a
    }
    else {
        $plainPassword = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($Password))
    }
}

# ------------------------------------------------------------- launcher
if (-not (Test-Path $KioskLauncher)) {
    Write-Step "Recreate $KioskLauncher (missing)"
    if (-not $DryRun) {
        $body = @"
`$ErrorActionPreference = "SilentlyContinue"
`$edge = "`$(`$env:ProgramFiles(x86))\Microsoft\Edge\Application\msedge.exe"
if (-not (Test-Path `$edge)) { `$edge = "`$(`$env:ProgramFiles)\Microsoft\Edge\Application\msedge.exe" }
`$chrome = "`$(`$env:ProgramFiles)\Google\Chrome\Application\chrome.exe"
`$browser = if (Test-Path `$edge) { `$edge } elseif (Test-Path `$chrome) { `$chrome } else { `$null }
if (`$null -eq `$browser) { throw "No Edge or Chrome binary found for kiosk mode." }
for (`$i = 0; `$i -lt 30; `$i++) {
    try {
        `$r = Invoke-WebRequest -Uri "$CartUrl/api/health" -UseBasicParsing -TimeoutSec 2
        if (`$r.StatusCode -eq 200) { break }
    } catch {}
    Start-Sleep -Seconds 1
}
& `$browser --kiosk "$CartUrl" --noerrdialogs --disable-infobars --disable-pinch --overscroll-history-navigation=0
"@
        [System.IO.File]::WriteAllText($KioskLauncher, $body, (New-Object System.Text.UTF8Encoding($false)))
    }
}

# --------------------------------------------------------- auto-logon keys
Write-Step "Enable auto-logon for $domain\$account"
if (-not $DryRun) {
    if (-not (Test-Path $WinlogonKey)) { New-Item -Path $WinlogonKey -Force | Out-Null }
    Set-ItemProperty -Path $WinlogonKey -Name "AutoAdminLogon" -Value "1" -Type String
    Set-ItemProperty -Path $WinlogonKey -Name "DefaultUserName" -Value $account -Type String
    Set-ItemProperty -Path $WinlogonKey -Name "DefaultDomainName" -Value $domain -Type String
    Set-ItemProperty -Path $WinlogonKey -Name "DefaultPassword" -Value $plainPassword -Type String
    if ($ForceOnLogoff) {
        Set-ItemProperty -Path $WinlogonKey -Name "ForceAutoLogon" -Value "1" -Type String
    }
    else {
        Remove-ItemProperty -Path $WinlogonKey -Name "ForceAutoLogon" -ErrorAction SilentlyContinue
    }
}

# --------------------------------------------- no lock screen, no re-auth
Write-Step "Keep the lock screen and display-timeout sign-in out of the way"
if (-not $DryRun) {
    if (-not (Test-Path $PersonalizationKey)) { New-Item -Path $PersonalizationKey -Force | Out-Null }
    Set-ItemProperty -Path $PersonalizationKey -Name "NoLockScreen" -Value 1 -Type DWord
    # Unlock after the screen sleeps without demanding credentials again.
    if (-not (Test-Path $ConsoleLockKey)) { New-Item -Path $ConsoleLockKey -Force | Out-Null }
    Set-ItemProperty -Path $ConsoleLockKey -Name "ACSettingIndex" -Value 0 -Type DWord
    Set-ItemProperty -Path $ConsoleLockKey -Name "DCSettingIndex" -Value 0 -Type DWord
}

# ------------------------------------------------------- Edge first run noise
Write-Step "Suppress Edge first-run / restore-pages prompts"
if (-not $DryRun) {
    if (-not (Test-Path $EdgePolicyKey)) { New-Item -Path $EdgePolicyKey -Force | Out-Null }
    Set-ItemProperty -Path $EdgePolicyKey -Name "HideFirstRunExperience" -Value 1 -Type DWord
    Set-ItemProperty -Path $EdgePolicyKey -Name "RestoreOnStartup" -Value 4 -Type DWord  # open a new tab, never restore
}

# ------------------------------------------------------------- kiosk task
Write-Step "Register $TaskName (runs at logon, no time limit)"
if (-not $DryRun) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$KioskLauncher`""
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    # Default execution time limit is 3 days: that would kill a cart left running over a weekend.
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    $principal = New-ScheduledTaskPrincipal -UserId "$domain\$account" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
}

# ---------------------------------------------------------------- service
Write-Step "Ensure $ServiceName starts at boot"
$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($null -eq $svc) {
    Write-Warning "$ServiceName is not installed - the kiosk will open on a page that never answers. Re-run the MARS cart installer first."
}
elseif (-not $DryRun) {
    if ($svc.StartType -ne "Automatic") { Set-Service -Name $ServiceName -StartupType Automatic }
    if ($svc.Status -ne "Running") { Start-Service -Name $ServiceName }
}

# ------------------------------------------------------------ verification
if (-not $DryRun) {
    $values = Get-ItemProperty -Path $WinlogonKey -Name "AutoAdminLogon", "DefaultUserName", "DefaultDomainName"
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Write-Host "`n=== Verification ===" -ForegroundColor Cyan
    Write-Host ("  AutoAdminLogon    : {0}" -f $values.AutoAdminLogon)
    Write-Host ("  Auto-logon user   : {0}\{1}" -f $values.DefaultDomainName, $values.DefaultUserName)
    Write-Host ("  Password stored   : {0}" -f $(if ((Get-ItemProperty -Path $WinlogonKey -Name "DefaultPassword" -ErrorAction SilentlyContinue).DefaultPassword) { "yes (HKLM Winlogon, admin-readable)" } else { "no" }))
    Write-Host ("  Kiosk task        : {0}" -f $(if ($task) { "$($task.State)" } else { "MISSING" }))
    Write-Host ("  Kiosk launcher    : {0}" -f $(if (Test-Path $KioskLauncher) { $KioskLauncher } else { "MISSING" }))
    $edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
    if (-not (Test-Path $edge)) { $edge = "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe" }
    Write-Host ("  Browser           : {0}" -f $(if (Test-Path $edge) { $edge } else { "Edge not found (Chrome fallback only)" }))
}

Write-Host "`nDone. Next reboot: Windows signs in as $account automatically, then $TaskName opens" -ForegroundColor Green
Write-Host "$CartUrl fullscreen. Undo with: $PSCommandPath -Revert" -ForegroundColor Green
