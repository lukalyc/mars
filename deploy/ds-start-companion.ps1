<#
.SYNOPSIS
Starts the Team 118 MARS Driver Station Companion after an emergency stop.
Attempts a zero-UAC start first (service or Scheduled Task fallback),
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

function Format-QuotedArg {
    param([string]$Value, [switch]$TrimTrailingSlash)
    $clean = if ($TrimTrailingSlash) { $Value.TrimEnd('\') } else { $Value }
    return '"' + $clean.Replace('"', '\"') + '"'
}

function Get-CompanionProcesses {
    param([string]$TargetServiceName)
    $svcExeName = "$TargetServiceName.exe"
    $raw = @()
    try {
        $raw = @(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop)
    }
    catch {
        try {
            $raw = @(Get-WmiObject -Class Win32_Process -ErrorAction SilentlyContinue)
        }
        catch {
            $raw = @()
        }
    }
    $found = @()
    foreach ($p in $raw) {
        if ($null -eq $p.ProcessId) { continue }
        $procId = [int]$p.ProcessId
        if ($procId -eq $PID) { continue }
        $pName = [string]$p.Name
        $cmdLine = [string]$p.CommandLine
        if (($pName -ieq $svcExeName) -or ($pName -match '^pythonw?\.exe$' -and $cmdLine -match 'ds_log_pusher')) {
            $found += $p
        }
    }
    return $found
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
                $checkProcs = @(Get-CompanionProcesses -TargetServiceName $ServiceName)
                if (($null -ne $checkTask -and [string]$checkTask.State -eq "Running") -and $checkProcs.Count -gt 0) {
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
        $argList = @(
            "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", (Format-QuotedArg -Value $selfPath -TrimTrailingSlash),
            "-InstallRoot", (Format-QuotedArg -Value $InstallRoot -TrimTrailingSlash),
            "-ServiceName", (Format-QuotedArg -Value $ServiceName),
            "-ElevatedRetry"
        )
        if ($NoPause) {
            $argList += "-NoPause"
        }
        try {
            $elevProc = Start-Process -FilePath "powershell.exe" -ArgumentList ($argList -join " ") -Verb RunAs -Wait -PassThru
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
$aliveProcs = @(Get-CompanionProcesses -TargetServiceName $ServiceName)

$serviceOrTaskRunning = $false
if ($null -ne $finalSvc) {
    $serviceOrTaskRunning = ($finalSvc.Status -eq "Running")
}
elseif ($usedTask -or $null -ne $finalTask) {
    $serviceOrTaskRunning = ($null -ne $finalTask -and [string]$finalTask.State -eq "Running")
}

$isOnline = $serviceOrTaskRunning -and ($aliveProcs.Count -gt 0)

Write-Host ""
$exitCode = 0
if ($isOnline) {
    Write-Host "[CONFIRMED] MARS Driver Station service ($ServiceName) is BACK ONLINE and running." -ForegroundColor Green
    $pidSummary = ($aliveProcs | ForEach-Object { "$($_.Name) (PID $($_.ProcessId))" }) -join ", "
    Write-Host "Active process(es): $pidSummary" -ForegroundColor Green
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
    if ($startError) {
        Write-Host "  - Detail                 : $startError" -ForegroundColor Red
    }
    Write-Host "  - Logs                   : C:\ProgramData\Team118\logs" -ForegroundColor Red
    $exitCode = 1
}

if (-not $NoPause -and [Environment]::UserInteractive) {
    Read-Host "Press Enter to close" | Out-Null
}
exit $exitCode
