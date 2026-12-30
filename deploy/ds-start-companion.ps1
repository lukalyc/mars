<#
.SYNOPSIS
Starts the Team 118 MARS Driver Station Companion after an emergency stop.
Attempts a zero-UAC start first (service or Scheduled Task fallback),
then automatically relaunches elevated if Windows denies access.
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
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

Write-Host "=== Team 118 MARS Driver Station Start Companion ===" -ForegroundColor Cyan
Write-Host "Target service : $ServiceName"
Write-Host "Install root   : $InstallRoot"
Write-Host "Data root      : $DataRoot"

$LogsDir = Join-Path $DataRoot "logs"
$isAdmin = Test-IsAdmin
$needsElevation = $false
$startError = ""
$usedTask = $false

# Tier 1: zero-UAC fast path (works when Interactive Users DACL is present).
$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($null -ne $svc) {
    if ($svc.Status -ne "Running") {
        Write-Host "[START] Starting Windows service $ServiceName..." -ForegroundColor Cyan
        try {
            Start-Service -Name $ServiceName -ErrorAction Stop
        }
        catch {
            if (Test-IsAccessDeniedError -ErrorRecord $_) {
                $needsElevation = $true
            }
            else {
                $startError = $_.Exception.Message
            }
        }
    }
    else {
        Write-Host "[OK] Windows service $ServiceName is already running." -ForegroundColor DarkGray
    }
    if (-not $needsElevation -and -not $startError) {
        $deadline = (Get-Date).AddSeconds(10)
        $reachedRunning = $false
        while ((Get-Date) -lt $deadline) {
            $checkSvc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
            if ($null -ne $checkSvc -and $checkSvc.Status -eq "Running") {
                $reachedRunning = $true
                break
            }
            Start-Sleep -Milliseconds 250
        }
        if ($reachedRunning) {
            # Re-check after a short settle window to catch immediate startup crashes.
            Start-Sleep -Milliseconds 1500
        }
    }
}
else {
    $task = Get-TaskSafe -TaskName $ServiceName
    if ($null -ne $task) {
        $usedTask = $true
        if ([string]$task.State -ne "Running") {
            Write-Host "[START] Starting Scheduled Task $ServiceName..." -ForegroundColor Cyan
            try {
                Start-ScheduledTask -TaskName $ServiceName -ErrorAction Stop
            }
            catch {
                if (Test-IsAccessDeniedError -ErrorRecord $_) {
                    $needsElevation = $true
                }
                else {
                    $startError = $_.Exception.Message
                }
            }
        }
        else {
            Write-Host "[OK] Scheduled Task $ServiceName is already running." -ForegroundColor DarkGray
        }
        if (-not $needsElevation -and -not $startError) {
            $deadline = (Get-Date).AddSeconds(10)
            $taskUp = $false
            while ((Get-Date) -lt $deadline) {
                $checkTask = Get-TaskSafe -TaskName $ServiceName
                $checkSnap = Get-CompanionProcesses -TargetServiceName $ServiceName
                $checkTaskRunning = ($null -ne $checkTask -and [string]$checkTask.State -eq "Running")
                $checkProcsOk = (@($checkSnap.Processes).Count -gt 0) -or ((-not $isAdmin) -and ($checkSnap.UnreadablePythonCount -gt 0 -or -not $checkSnap.Enumerated))
                if ($checkTaskRunning -and $checkProcsOk) {
                    $taskUp = $true
                    break
                }
                Start-Sleep -Milliseconds 250
            }
            if ($taskUp) {
                Start-Sleep -Milliseconds 1500
            }
        }
    }
    else {
        $startError = "Neither Windows service nor Scheduled Task '$ServiceName' was found."
    }
}

# Tier 2: automatic UAC fallback if zero-UAC start hit Access Denied.
if ($needsElevation -and -not $isAdmin -and -not $ElevatedRetry) {
    $selfPath = $MyInvocation.MyCommand.Path
    if ($selfPath -and (Test-Path $selfPath)) {
        Write-Host "[UAC] Administrator permission is required to start $ServiceName. Requesting elevation..." -ForegroundColor Yellow
        $psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        $argList = @(
            "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", (Format-Win32Arg -Value $selfPath),
            "-InstallRoot", (Format-Win32Arg -Value $InstallRoot),
            "-DataRoot", (Format-Win32Arg -Value $DataRoot),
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
$aliveProcs = @($finalSnap.Processes)

$serviceOrTaskRunning = $false
$runningKind = "Service/task"
if ($null -ne $finalSvc) {
    $serviceOrTaskRunning = ($finalSvc.Status -eq "Running")
    $runningKind = "Windows service"
}
elseif ($usedTask -or $null -ne $finalTask) {
    $serviceOrTaskRunning = ($null -ne $finalTask -and [string]$finalTask.State -eq "Running")
    $runningKind = "Scheduled Task"
}

$cmdLineRestricted = (-not $isAdmin) -and ($finalSnap.UnreadablePythonCount -gt 0 -or -not $finalSnap.Enumerated)
$isOnline = $serviceOrTaskRunning -and ($aliveProcs.Count -gt 0 -or $cmdLineRestricted)

Write-Host ""
$exitCode = 0
if ($isOnline) {
    Write-Host "[CONFIRMED] MARS Driver Station service ($ServiceName) is BACK ONLINE and running." -ForegroundColor Green
    if ($aliveProcs.Count -gt 0) {
        $pidSummary = ($aliveProcs | ForEach-Object { "$($_.Name) (PID $($_.ProcessId))" }) -join ", "
        Write-Host "Active process(es): $pidSummary" -ForegroundColor Green
    }
    elseif (-not $finalSnap.Enumerated) {
        Write-Host "$runningKind reports Running (Win32_Process enumeration unavailable: $($finalSnap.Error))." -ForegroundColor Yellow
    }
    else {
        Write-Host "$runningKind reports Running (Python CommandLine inspection requires Administrator privileges)." -ForegroundColor Yellow
    }
    $exitCode = 0
}
else {
    Write-Host "[ERROR] MARS Driver Station service ($ServiceName) is NOT running." -ForegroundColor Red
    if ($null -ne $finalSvc) {
        Write-Host "  - Windows service status : $($finalSvc.Status)" -ForegroundColor Red
    }
    elseif ($null -ne $finalTask) {
        Write-Host "  - Scheduled task state   : $($finalTask.State)" -ForegroundColor Red
    }
    else {
        Write-Host "  - Registration           : Not found" -ForegroundColor Red
    }
    Write-Host "  - Alive processes        : $($aliveProcs.Count)" -ForegroundColor Red
    if (-not $finalSnap.Enumerated) {
        Write-Host "  - Process check          : Could not enumerate Win32_Process ($($finalSnap.Error))" -ForegroundColor Red
    }
    if ($startError) {
        Write-Host "  - Detail                 : $startError" -ForegroundColor Red
    }
    Write-Host "  - Logs                   : $LogsDir" -ForegroundColor Red
    $exitCode = 1
}

if (-not $NoPause -and [Environment]::UserInteractive) {
    Read-Host "Press Enter to close" | Out-Null
}
exit $exitCode
