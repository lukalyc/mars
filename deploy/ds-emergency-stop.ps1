<#
.SYNOPSIS
Emergency stop script for the Team 118 MARS Driver Station Companion.
Attempts a zero-UAC stop first (service, Scheduled Task, and stray processes),
then automatically relaunches elevated if Windows denies access.
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$InstallRoot = "C:\Team118",
    [string]$ServiceName = "Team118-DsCompanion",
    [switch]$ElevatedRetry,
    [switch]$NoPause
)

$ErrorActionPreference = "Stop"

if ($ServiceName -notmatch '^[A-Za-z0-9._-]+$') {
    throw "Invalid ServiceName '$ServiceName'. Only letters, digits, '.', '_', and '-' are allowed."
}

function Test-IsAdmin {
    if ($env:OS -ne "Windows_NT") { return $false }
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $p = New-Object Security.Principal.WindowsPrincipal($id)
        return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch {
        return $false
    }
}

function Test-IsAccessDeniedError {
    param([object]$ErrorRecord)
    if ($null -eq $ErrorRecord) { return $false }
    $ex = $ErrorRecord.Exception
    while ($null -ne $ex) {
        if ($ex -is [System.UnauthorizedAccessException]) { return $true }
        if ($ex -is [System.ComponentModel.Win32Exception] -and $ex.NativeErrorCode -eq 5) { return $true }
        $msg = [string]$ex.Message
        if ($msg -match 'Access is denied|Cannot open .* service|privilege|permission') {
            return $true
        }
        $ex = $ex.InnerException
    }
    return $false
}

function Format-Win32Arg {
    param([string]$Value)
    if ($null -eq $Value) { return '""' }
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return "`"$escaped`""
}

function Get-CompanionProcesses {
    param([string]$TargetServiceName)
    $svcExeName = "$TargetServiceName.exe"
    $raw = @()
    $enumerated = $false
    $enumError = ""
    try {
        $raw = @(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop)
        $enumerated = $true
    }
    catch {
        $enumError = [string]$_.Exception.Message
        try {
            $raw = @(Get-WmiObject -Class Win32_Process -ErrorAction Stop)
            $enumerated = $true
            $enumError = ""
        }
        catch {
            $enumError = [string]$_.Exception.Message
            $raw = @()
        }
    }
    $found = @()
    $unreadablePythonCount = 0
    $pusherRegex = '(?i)(?:-m\s+tools\.ds_log_pusher\b|tools[\\/]+ds_log_pusher\.py\b)'
    foreach ($p in $raw) {
        if ($null -eq $p.ProcessId) { continue }
        $procId = [int]$p.ProcessId
        if ($procId -eq $PID) { continue }
        $pName = [string]$p.Name
        $cmdLine = [string]$p.CommandLine
        if ($pName -ieq $svcExeName) {
            $found += $p
        }
        elseif ($pName -match '^pythonw?\.exe$') {
            if ([string]::IsNullOrWhiteSpace($cmdLine)) {
                $unreadablePythonCount++
            }
            elseif ($cmdLine -match $pusherRegex) {
                $found += $p
            }
        }
    }
    return [PSCustomObject]@{
        Enumerated            = $enumerated
        Processes             = $found
        UnreadablePythonCount = $unreadablePythonCount
        Error                 = $enumError
    }
}

function Get-TaskSafe {
    param([string]$TaskName)
    try {
        return (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)
    }
    catch {
        return $null
    }
}

Write-Host "=== Team 118 MARS Driver Station Emergency Stop ===" -ForegroundColor Yellow
Write-Host "Target service : $ServiceName"
Write-Host "Install root   : $InstallRoot"

$isAdmin = Test-IsAdmin
$needsElevation = $false
$warnings = @()

# Tier 1: zero-UAC fast path (works when Interactive Users DACL is present).
$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($null -ne $svc) {
    if ($svc.Status -ne "Stopped") {
        Write-Host "[STOP] Stopping Windows service $ServiceName..." -ForegroundColor Cyan
        try {
            Stop-Service -Name $ServiceName -Force -ErrorAction Stop
        }
        catch {
            if (Test-IsAccessDeniedError -ErrorRecord $_) {
                $needsElevation = $true
            }
            else {
                $warnings += "Stop-Service failed: $($_.Exception.Message)"
            }
        }
        if (-not $needsElevation) {
            $deadline = (Get-Date).AddSeconds(8)
            while ((Get-Date) -lt $deadline) {
                $checkSvc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
                if ($null -eq $checkSvc -or $checkSvc.Status -eq "Stopped") { break }
                Start-Sleep -Milliseconds 250
            }
        }
    }
    else {
        Write-Host "[OK] Windows service $ServiceName is already stopped." -ForegroundColor DarkGray
    }
}

$task = Get-TaskSafe -TaskName $ServiceName
if ($null -ne $task -and [string]$task.State -eq "Running") {
    Write-Host "[STOP] Stopping Scheduled Task $ServiceName..." -ForegroundColor Cyan
    try {
        Stop-ScheduledTask -TaskName $ServiceName -ErrorAction Stop
    }
    catch {
        if (Test-IsAccessDeniedError -ErrorRecord $_) {
            $needsElevation = $true
        }
        else {
            $warnings += "Stop-ScheduledTask failed: $($_.Exception.Message)"
        }
    }
    if (-not $needsElevation) {
        $taskDeadline = (Get-Date).AddSeconds(3)
        while ((Get-Date) -lt $taskDeadline) {
            $checkTask = Get-TaskSafe -TaskName $ServiceName
            if ($null -eq $checkTask -or [string]$checkTask.State -ne "Running") { break }
            Start-Sleep -Milliseconds 250
        }
    }
}

$procSnap = Get-CompanionProcesses -TargetServiceName $ServiceName
$strayProcs = @($procSnap.Processes)
foreach ($proc in $strayProcs) {
    $procId = [int]$proc.ProcessId
    $procName = [string]$proc.Name
    Write-Host "[STOP] Terminating stray process $procName (PID $procId)..." -ForegroundColor Cyan
    try {
        Stop-Process -Id $procId -Force -ErrorAction Stop
    }
    catch {
        $msg = [string]$_.Exception.Message
        if ($msg -match 'Cannot find a process') {
            continue
        }
        if (Test-IsAccessDeniedError -ErrorRecord $_) {
            $needsElevation = $true
        }
        else {
            $warnings += "Stop-Process PID $procId ($procName) failed: $msg"
        }
    }
}
if ($strayProcs.Count -gt 0 -and -not $needsElevation) {
    Start-Sleep -Milliseconds 300
}
if ((-not $isAdmin) -and (-not $needsElevation) -and ($procSnap.UnreadablePythonCount -gt 0)) {
    Start-Sleep -Milliseconds 300
    $procSnap = Get-CompanionProcesses -TargetServiceName $ServiceName
    if ($procSnap.UnreadablePythonCount -gt 0) {
        $needsElevation = $true
    }
}

# Tier 2: automatic UAC fallback if zero-UAC stop hit Access Denied.
if ($needsElevation -and -not $isAdmin -and -not $ElevatedRetry) {
    $selfPath = $MyInvocation.MyCommand.Path
    if ($selfPath -and (Test-Path $selfPath)) {
        Write-Host "[UAC] Administrator permission is required to stop $ServiceName. Requesting elevation..." -ForegroundColor Yellow
        $psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        $argList = @(
            "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", (Format-Win32Arg -Value $selfPath),
            "-InstallRoot", (Format-Win32Arg -Value $InstallRoot),
            "-ServiceName", (Format-Win32Arg -Value $ServiceName),
            "-ElevatedRetry"
        )
        if ($NoPause) {
            $argList += "-NoPause"
        }
        try {
            $elevProc = Start-Process -FilePath $psExe -ArgumentList ($argList -join " ") -Verb RunAs -Wait -PassThru
        }
        catch {
            Write-Host "[ERROR] Administrator elevation was cancelled or failed: $($_.Exception.Message)" -ForegroundColor Red
            if (-not $NoPause -and [Environment]::UserInteractive) {
                Read-Host "Press Enter to close" | Out-Null
            }
            exit 1
        }
        if ($null -eq $elevProc) {
            Write-Host "[ERROR] Administrator elevation did not return a process handle." -ForegroundColor Red
            if (-not $NoPause -and [Environment]::UserInteractive) {
                Read-Host "Press Enter to close" | Out-Null
            }
            exit 1
        }
        exit $elevProc.ExitCode
    }
}

# Final independent verification.
$finalSvc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
$finalTask = Get-TaskSafe -TaskName $ServiceName
$finalSnap = Get-CompanionProcesses -TargetServiceName $ServiceName
$remainingProcs = @($finalSnap.Processes)

$svcStopped = ($null -eq $finalSvc) -or ($finalSvc.Status -eq "Stopped")
$taskStopped = ($null -eq $finalTask) -or ([string]$finalTask.State -ne "Running")
$unreadableWhenNonAdmin = (-not $isAdmin) -and ($finalSnap.UnreadablePythonCount -gt 0)
$procCheckComplete = $finalSnap.Enumerated -and (-not $unreadableWhenNonAdmin)
$allStopped = $svcStopped -and $taskStopped -and $procCheckComplete -and ($remainingProcs.Count -eq 0)

Write-Host ""
$exitCode = 0
if ($allStopped) {
    Write-Host "[CONFIRMED] MARS Driver Station service ($ServiceName) is COMPLETELY STOPPED." -ForegroundColor Green
    Write-Host "When ready later, double-click 'START Team 118 MARS (Driver Station)' on the Desktop." -ForegroundColor Green
    $exitCode = 0
}
else {
    if ($svcStopped -and $taskStopped -and ($remainingProcs.Count -eq 0) -and (-not $procCheckComplete)) {
        Write-Host "[ERROR] MARS Driver Station service ($ServiceName) stop could NOT be fully verified." -ForegroundColor Red
    }
    else {
        Write-Host "[ERROR] MARS Driver Station service ($ServiceName) is NOT completely stopped." -ForegroundColor Red
    }
    if (-not $svcStopped) {
        Write-Host "  - Windows service status : $($finalSvc.Status)" -ForegroundColor Red
    }
    if (-not $taskStopped) {
        Write-Host "  - Scheduled task state   : $($finalTask.State)" -ForegroundColor Red
    }
    foreach ($rp in $remainingProcs) {
        Write-Host "  - Remaining process      : $($rp.Name) (PID $($rp.ProcessId))" -ForegroundColor Red
    }
    if (-not $finalSnap.Enumerated) {
        Write-Host "  - Process check          : Could not enumerate Win32_Process ($($finalSnap.Error))" -ForegroundColor Red
    }
    if ($unreadableWhenNonAdmin) {
        Write-Host "  - Unverified Python PIDs : $($finalSnap.UnreadablePythonCount) python/pythonw process(es) had unreadable CommandLine (re-run as Administrator to verify)" -ForegroundColor Red
    }
    foreach ($w in $warnings) {
        Write-Host "  - Detail                 : $w" -ForegroundColor Red
    }
    $exitCode = 1
}

if (-not $NoPause -and [Environment]::UserInteractive) {
    Read-Host "Press Enter to close" | Out-Null
}
exit $exitCode
