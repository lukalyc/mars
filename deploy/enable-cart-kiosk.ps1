<#
.SYNOPSIS
Make a Cart Hub PC boot straight into the fullscreen Cart Hub kiosk, with no login prompt and
no Windows taskbar.

.DESCRIPTION
The cart already runs Team118-CartHub as a service from boot, and Team118-CartKiosk opens the
browser - but that task is triggered AtLogOn, so a cart that reboots sits on the Windows sign-in
screen until somebody logs in. This script closes that gap and removes the shell around it:

  1. enables Windows auto-logon for the kiosk account (Winlogon AutoAdminLogon);
  2. keeps the sign-in/lock screen out of the way and stops the display timeout from asking for
     a password again;
  3. replaces the kiosk account's shell with C:\Team118\launch-kiosk.ps1, so Explorer - and with
     it the taskbar, Start menu, tray and notification area - never starts. Auto-hide is not
     enough on a touchscreen: a swipe from the bottom edge brings the taskbar back;
  4. makes sure the launcher waits for /api/health, relaunches the browser if it exits, and
     falls back to explorer.exe (recoverable desktop) if it cannot start at all;
  5. verifies Team118-CartHub is set to Automatic so the page it opens is already answering;
  6. prints what the next reboot will do, and how to undo it.

Re-run it any time; it is idempotent. Run as Administrator, signed in as the kiosk account.
Use -KeepTaskbar to keep Explorer (the AtLogOn task path), or -Revert to restore normal Windows.

.SECURITY
The auto-logon password is stored in HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon
(DefaultPassword). That key is ACL'd to SYSTEM and Administrators, and the machine is a
physically-controlled cart PC, but anyone with local admin can read it. If that is not
acceptable, do not use auto-logon: log in manually and launch the kiosk shortcut instead.

.RECOVERY
If the cart ever boots to a blank screen instead of the Hub: Ctrl+Alt+Del > Task Manager >
File > Run new task > explorer.exe (this gives a desktop back), then re-run this script with
-Revert. Ctrl+Alt+Del is handled by Windows itself, so it works with no shell loaded.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\enable-cart-kiosk.ps1
.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\enable-cart-kiosk.ps1 -Revert
#>
param(
    [string]$UserName = "",
    [securestring]$Password,
    # Only (re)write C:\Team118\launch-kiosk.ps1 - no auto-logon, no registry changes.
    [switch]$WriteLauncherOnly,
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [int]$Port = 8080,
    # Keep Explorer loaded (kiosk task at logon) instead of replacing the shell. The taskbar
    # then exists and can be swiped up on a touchscreen.
    [switch]$KeepTaskbar,
    # Stay signed in even if somebody signs out. On by default when the shell is replaced.
    [switch]$ForceOnLogoff,
    [switch]$NoForceOnLogoff,
    [switch]$Revert,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-RegHiveCommand {
    param([string[]]$Arguments)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & reg @Arguments 2>&1 | Out-Null
        return $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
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
$ReplaceShell = -not $KeepTaskbar

function Write-Step {
    param([string]$Label)
    if ($DryRun) { Write-Host "[DRY-RUN] $Label" -ForegroundColor Yellow }
    else { Write-Host "[APPLY]   $Label" -ForegroundColor Cyan }
}

Write-Host "=== Team 118 MARS - Cart Hub kiosk boot ===" -ForegroundColor Green
Write-Host "InstallRoot : $InstallRoot"
Write-Host "Cart URL    : $CartUrl"
Write-Host "Shell       : $(if ($ReplaceShell) { 'kiosk launcher (no Explorer, no taskbar)' } else { 'Explorer (taskbar present)' })"
Write-Host "Privileges  : $(if ($IsAdmin) { 'Administrator' } else { 'standard user (cannot change auto-logon)' })"

if (-not $IsAdmin -and -not $DryRun -and -not $WriteLauncherOnly) {
    $scriptPath = $MyInvocation.MyCommand.Path
    if (-not $Password -and $scriptPath -and (Test-Path $scriptPath)) {
        $elev = Read-Host "Administrator privileges are required for auto-logon (HKLM). Re-launch as Administrator? [Y/n]"
        if (-not $elev -or $elev -match "^(y|yes)$") {
            $argList = @(
                "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$scriptPath`"",
                "-InstallRoot", "`"$InstallRoot`"",
                "-DataRoot", "`"$DataRoot`"",
                "-Port", "$Port"
            )
            if ($UserName) { $argList += @("-UserName", "`"$UserName`"") }
            if ($KeepTaskbar) { $argList += "-KeepTaskbar" }
            if ($ForceOnLogoff) { $argList += "-ForceOnLogoff" }
            if ($NoForceOnLogoff) { $argList += "-NoForceOnLogoff" }
            if ($Revert) { $argList += "-Revert" }
            Start-Process -FilePath "powershell.exe" -ArgumentList ($argList -join " ") -Verb RunAs
            exit 0
        }
    }
    throw "Run this in an elevated PowerShell (auto-logon lives under HKLM)."
}

$userRoot = ""
$loadedHive = $false
try {
if (-not $WriteLauncherOnly) {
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

    # Per-user settings (shell, Explorer policies) live in that user's own hive.
    $currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $targetIdentity = "$domain\$account"
    if ($currentIdentity -ieq $targetIdentity) {
        $userRoot = "Registry::HKEY_CURRENT_USER"
    }
    elseif ($null -ne $localUser -and -not $DryRun) {
        $sid = $localUser.SID.Value
        $profile = Get-CimInstance Win32_UserProfile -Filter "SID='$sid'" -ErrorAction SilentlyContinue
        if ($profile -and $profile.LocalPath) {
            $ntUser = Join-Path $profile.LocalPath "NTUSER.DAT"
            if (Test-Path $ntUser) {
                $loadExit = Invoke-RegHiveCommand -Arguments @("load", "HKU\Team118Kiosk", $ntUser)
                if ($loadExit -eq 0) {
                    $loadedHive = $true
                    $userRoot = "Registry::HKEY_USERS\Team118Kiosk"
                }
            }
        }
        if (-not $loadedHive) {
            Write-Warning "Could not open $targetIdentity's registry hive (they may be signed in). Shell/taskbar settings need to be written as that user: sign in as $account and re-run."
        }
    }
    elseif ($null -eq $localUser) {
        $userRoot = "Registry::HKEY_CURRENT_USER"
    }
}

function Set-UserValue {
    param([string]$Path, [string]$Name, $Value, [string]$Type = "String")
    if (-not $userRoot) { return }
    $full = "$userRoot\$Path"
    if ($DryRun) {
        Write-Host ("          would set {0}\{1} = {2}" -f $Path, $Name, $Value) -ForegroundColor DarkGray
        return
    }
    if (-not (Test-Path $full)) { New-Item -Path $full -Force | Out-Null }
    New-ItemProperty -Path $full -Name $Name -Value $Value -PropertyType $Type -Force | Out-Null
}

function Remove-UserValue {
    param([string]$Path, [string]$Name)
    if (-not $userRoot -or $DryRun) { return }
    $full = "$userRoot\$Path"
    if (Test-Path $full) { Remove-ItemProperty -Path $full -Name $Name -ErrorAction SilentlyContinue }
}

$ExplorerPolicyPath = "Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
$UserWinlogonPath = "Software\Microsoft\Windows NT\CurrentVersion\Winlogon"

# ---------------------------------------------------------------- revert
if ($Revert) {
    Write-Step "Disable auto-logon and restore the normal Windows shell"
    if (-not $DryRun) {
        Set-ItemProperty -Path $WinlogonKey -Name "AutoAdminLogon" -Value "0" -Type String
        foreach ($name in @("DefaultPassword", "DefaultUserName", "DefaultDomainName", "ForceAutoLogon")) {
            Remove-ItemProperty -Path $WinlogonKey -Name $name -ErrorAction SilentlyContinue
        }
        Remove-ItemProperty -Path $PersonalizationKey -Name "NoLockScreen" -ErrorAction SilentlyContinue
        Remove-ItemProperty -Path $ConsoleLockKey -Name "ACSettingIndex" -ErrorAction SilentlyContinue
        Remove-ItemProperty -Path $ConsoleLockKey -Name "DCSettingIndex" -ErrorAction SilentlyContinue
    }
    Remove-UserValue -Path $UserWinlogonPath -Name "Shell"
    Remove-UserValue -Path $ExplorerPolicyPath -Name "NoTrayItemsDisplay"
    Remove-UserValue -Path $ExplorerPolicyPath -Name "HideClock"
    Remove-UserValue -Path $ExplorerPolicyPath -Name "NoToolbarsOnTaskbar"

    # Put the at-logon kiosk task back: with Explorer restored it is the launcher again.
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        Write-Step "Re-enable $TaskName for logon"
        if (-not $DryRun) { Enable-ScheduledTask -TaskName $TaskName | Out-Null }
    }

    Write-Host "`nReverted. Next boot shows the normal Windows sign-in screen and desktop." -ForegroundColor Green
    exit 0
}

# --------------------------------------------------------------- password
$plainPassword = ""
if (-not $DryRun -and -not $WriteLauncherOnly) {
    if (-not $Password) {
        Write-Host "`nEnter the Windows password for $targetIdentity (needed for auto-logon):" -ForegroundColor Cyan
        $first = Read-Host -AsSecureString "  Password"
        $second = Read-Host -AsSecureString "  Confirm "
        $a = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($first))
        $b = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($second))
        if ($a -ne $b) { throw "Passwords did not match." }
        if ([string]::IsNullOrEmpty($a)) { throw "An empty password cannot be used for auto-logon." }
        $plainPassword = $a
        $a = $null; $b = $null
    }
    else {
        $plainPassword = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($Password))
    }
}

# ------------------------------------------------------------- launcher
Write-Step "Write $KioskLauncher (wait for health, relaunch browser, recover to Explorer)"
if (-not $DryRun) {
    $launcherDir = Split-Path -Path $KioskLauncher -Parent
    if ($launcherDir -and -not (Test-Path $launcherDir)) { New-Item -ItemType Directory -Path $launcherDir -Force | Out-Null }
    $body = @"
`$ErrorActionPreference = "SilentlyContinue"
`$edge = "`${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
if (-not (Test-Path `$edge)) { `$edge = "`${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe" }
`$chrome = "`${env:ProgramFiles}\Google\Chrome\Application\chrome.exe"
`$browser = if (Test-Path `$edge) { `$edge } elseif (Test-Path `$chrome) { `$chrome } else { `$null }
if (`$null -eq `$browser) {
    # No browser: leave the cart usable instead of a black screen with no shell.
    Start-Process "explorer.exe"
    exit 1
}

# Launch kiosk Edge in its own profile. Without `$kioskProfile a running Edge instance would
# just receive another normal tab and the launched process would exit at once - which made the
# relaunch loop below add a new tab every couple of seconds.
`$kioskProfile = Join-Path `$env:LOCALAPPDATA "Team118Kiosk"
`$kioskArgs = @(
    "--kiosk", "$CartUrl",
    "--user-data-dir=`$kioskProfile",
    "--no-first-run",
    "--no-default-browser-check",
    "--noerrdialogs",
    "--disable-infobars",
    "--disable-pinch",
    "--overscroll-history-navigation=0"
)

function Test-KioskBrowserRunning {
    `$procs = @(Get-CimInstance Win32_Process -Filter "Name='msedge.exe' OR Name='chrome.exe'" -ErrorAction SilentlyContinue)
    if (`$procs.Count -eq 0) { return `$false }
    return (@(`$procs | Where-Object { `$_.CommandLine -and `$_.CommandLine -match '--kiosk' }).Count -gt 0)
}

`$failures = 0
while (`$true) {
    # Wait for the Cart Hub service before drawing a page nobody can refresh.
    for (`$i = 0; `$i -lt 30; `$i++) {
        try {
            `$r = Invoke-WebRequest -Uri "$CartUrl/api/health" -UseBasicParsing -TimeoutSec 2
            if (`$r.StatusCode -eq 200) { break }
        } catch {}
        Start-Sleep -Seconds 1
    }
    # Launch only when no kiosk browser exists: relaunching into a live instance is what caused
    # the tab-per-second flood. Detect by command line, not by process name, so a normal Edge
    # window never counts as the kiosk.
    if (-not (Test-KioskBrowserRunning)) {
        Start-Process -FilePath `$browser -ArgumentList `$kioskArgs
        Start-Sleep -Seconds 10
        if (Test-KioskBrowserRunning) {
            `$failures = 0
        } else {
            `$failures++
            # Edge is dying on start (bad install, blocked by policy, corrupt profile): stop the
            # loop and leave a usable desktop instead of flashing windows forever.
            if (`$failures -ge 5) {
                Start-Process "explorer.exe"
                exit 1
            }
        }
    }
    Start-Sleep -Seconds 5
}
"@
    [System.IO.File]::WriteAllText($KioskLauncher, $body, (New-Object System.Text.UTF8Encoding($false)))
    $launcherErrors = $null
    [System.Management.Automation.Language.Parser]::ParseFile($KioskLauncher, [ref]$null, [ref]$launcherErrors) | Out-Null
    if ($launcherErrors -and $launcherErrors.Count -gt 0) {
        throw "Generated $KioskLauncher has a syntax error at line $($launcherErrors[0].Extent.StartLineNumber): $($launcherErrors[0].Message). Not enabling the kiosk shell."
    }
}
if ($WriteLauncherOnly) {
    Write-Host "`nWrote $KioskLauncher only. Auto-logon, shell and task settings were not touched." -ForegroundColor Green
    exit 0
}

# --------------------------------------------------------- auto-logon keys
Write-Step "Enable auto-logon for $targetIdentity"
if (-not $DryRun) {
    if (-not (Test-Path $WinlogonKey)) { New-Item -Path $WinlogonKey -Force | Out-Null }
    Set-ItemProperty -Path $WinlogonKey -Name "AutoAdminLogon" -Value "1" -Type String
    Set-ItemProperty -Path $WinlogonKey -Name "DefaultUserName" -Value $account -Type String
    Set-ItemProperty -Path $WinlogonKey -Name "DefaultDomainName" -Value $domain -Type String
    Set-ItemProperty -Path $WinlogonKey -Name "DefaultPassword" -Value $plainPassword -Type String
}
# Without Explorer the kiosk is the only UI, so staying signed in is what makes it survive a
# sign-out; with Explorer kept, the AtLogOn task relaunches it instead.
$forceOnLogoffEffective = if ($NoForceOnLogoff) { $false } elseif ($ForceOnLogoff) { $true } else { $ReplaceShell }
if (-not $DryRun) {
    if ($forceOnLogoffEffective) {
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
    if (-not (Test-Path $ConsoleLockKey)) { New-Item -Path $ConsoleLockKey -Force | Out-Null }
    Set-ItemProperty -Path $ConsoleLockKey -Name "ACSettingIndex" -Value 0 -Type DWord
    Set-ItemProperty -Path $ConsoleLockKey -Name "DCSettingIndex" -Value 0 -Type DWord
}

# ------------------------------------------------------- Edge first run noise
Write-Step "Suppress Edge first-run / restore-pages prompts"
if (-not $DryRun) {
    if (-not (Test-Path $EdgePolicyKey)) { New-Item -Path $EdgePolicyKey -Force | Out-Null }
    Set-ItemProperty -Path $EdgePolicyKey -Name "HideFirstRunExperience" -Value 1 -Type DWord
    Set-ItemProperty -Path $EdgePolicyKey -Name "RestoreOnStartup" -Value 4 -Type DWord
}

# ------------------------------------------------------------ the taskbar
if ($ReplaceShell) {
    Write-Step "Replace the $account shell with the kiosk launcher (no Explorer, no taskbar)"
    # A harmless belt-and-braces layer for the case where somebody starts Explorer again:
    # no tray icons, no clock, no extra toolbars.
    Set-UserValue -Path $ExplorerPolicyPath -Name "NoTrayItemsDisplay" -Value 1 -Type DWord
    Set-UserValue -Path $ExplorerPolicyPath -Name "HideClock" -Value 1 -Type DWord
    Set-UserValue -Path $ExplorerPolicyPath -Name "NoToolbarsOnTaskbar" -Value 1 -Type DWord
    Set-UserValue -Path $UserWinlogonPath -Name "Shell" -Value "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$KioskLauncher`""

    Write-Step "Disable $TaskName (the shell replaces it - two launchers would open two windows)"
    if (-not $DryRun -and (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
        Disable-ScheduledTask -TaskName $TaskName | Out-Null
    }
}
else {
    Write-Step "Register $TaskName (runs at logon, no time limit)"
    if (-not $DryRun) {
        $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$KioskLauncher`""
        $trigger = New-ScheduledTaskTrigger -AtLogOn
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        $principal = New-ScheduledTaskPrincipal -UserId $targetIdentity -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    }
    Remove-UserValue -Path $UserWinlogonPath -Name "Shell"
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
    $values = Get-ItemProperty -Path $WinlogonKey -Name "AutoAdminLogon", "DefaultUserName", "DefaultDomainName", "ForceAutoLogon" -ErrorAction SilentlyContinue
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $shellValue = ""
    if ($userRoot) {
        $shellValue = (Get-ItemProperty -Path "$userRoot\$UserWinlogonPath" -Name "Shell" -ErrorAction SilentlyContinue).Shell
    }
    Write-Host "`n=== Verification ===" -ForegroundColor Cyan
    Write-Host ("  AutoAdminLogon    : {0}" -f $values.AutoAdminLogon)
    Write-Host ("  Auto-logon user   : {0}\{1}" -f $values.DefaultDomainName, $values.DefaultUserName)
    Write-Host ("  Password stored   : {0}" -f $(if ((Get-ItemProperty -Path $WinlogonKey -Name "DefaultPassword" -ErrorAction SilentlyContinue).DefaultPassword) { "yes (HKLM Winlogon, admin-readable)" } else { "no" }))
    Write-Host ("  ForceAutoLogon    : {0}" -f $(if ($values.ForceAutoLogon -eq "1") { "1 (sign-out returns to the kiosk)" } else { "0" }))
    Write-Host ("  User shell        : {0}" -f $(if ($shellValue) { $shellValue } else { "Explorer (default)" }))
    Write-Host ("  Kiosk task        : {0}" -f $(if ($task) { "$($task.State)" } else { "not installed" }))
    Write-Host ("  Kiosk launcher    : {0}" -f $(if (Test-Path $KioskLauncher) { $KioskLauncher } else { "MISSING" }))
    $edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
    if (-not (Test-Path $edge)) { $edge = "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe" }
    Write-Host ("  Browser           : {0}" -f $(if (Test-Path $edge) { $edge } else { "Edge not found (Chrome fallback only)" }))
    if (-not $userRoot) {
        Write-Warning "Shell/taskbar settings were NOT written: sign in as $account and re-run this script."
    }
}
}
finally {
    if ($loadedHive) {
        [GC]::Collect()
        [GC]::WaitForPendingFinalizers()
        Invoke-RegHiveCommand -Arguments @("unload", "HKU\Team118Kiosk") | Out-Null
    }
}

Write-Host "`nDone. Next reboot: Windows signs in as $account automatically, then $KioskLauncher" -ForegroundColor Green
Write-Host "opens $CartUrl fullscreen with no taskbar and no desktop." -ForegroundColor Green
if ($ReplaceShell) {
    Write-Host "Recovery if the screen stays blank: Ctrl+Alt+Del > Task Manager > File > Run new task >" -ForegroundColor Yellow
    Write-Host "explorer.exe, then run this script with -Revert." -ForegroundColor Yellow
}
Write-Host "Undo everything: $PSCommandPath -Revert" -ForegroundColor Green
