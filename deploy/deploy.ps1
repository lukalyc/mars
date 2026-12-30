<#
.SYNOPSIS
Atomically deploys or rolls back a Team 118 Cart Hub or Pit Agent release on Windows 11.
Prefers the self-contained Python 3.12 runtime bundled inside the release zip when present.
Supports remote SSH deployment via -SshTarget <user@host>.
Windows PowerShell 5.1 compatible.
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Cart", "Pit", "Debrief", "FieldRecorder", "DriverStation")]
    [string]$Role,
    [string]$Package = "",
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [int]$Port = 0,
    [int]$KeepReleases = 3,
    [switch]$Rollback,
    [switch]$NoStart,
    [switch]$SkipVerify,
    [string]$SshTarget = "",
    [string]$ProgressFile = ""
)

$ErrorActionPreference = "Stop"

function Write-OtaProgress {
    param(
        [string]$Stage,
        [double]$Percent = -1,
        [string]$Detail = "",
        [bool]$Completed = $false,
        [string]$ErrorText = ""
    )
    if (-not $ProgressFile) { return }
    try {
        $parent = Split-Path -Parent $ProgressFile
        if ($parent -and -not (Test-Path $parent)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        $obj = [ordered]@{
            stage        = $Stage
            progress_pct = if ($Percent -ge 0) { [math]::Round($Percent, 1) } else { $null }
            detail       = $Detail
            completed    = $Completed
            error        = if ($ErrorText) { $ErrorText } else { $null }
            updated_at   = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        }
        [System.IO.File]::WriteAllText($ProgressFile, ($obj | ConvertTo-Json -Depth 3), (New-Object System.Text.UTF8Encoding($false)))
    }
    catch {}
}

if ($Port -eq 0) {
    $Port = switch ($Role) {
        "Cart" { 8080 }
        "Debrief" { 8095 }
        "FieldRecorder" { 1185 }
        "DriverStation" { 0 }
        default { 8090 }
    }
}

if ($SshTarget) {
    if ($Rollback) {
        Write-Host "Triggering remote rollback on $SshTarget ($Role)..."
        & ssh $SshTarget "powershell -ExecutionPolicy Bypass -File `"$InstallRoot\current\deploy\deploy.ps1`" -Role $Role -Rollback -InstallRoot `"$InstallRoot`" -DataRoot `"$DataRoot`""
        exit $LASTEXITCODE
    }
    if (-not $Package -or -not (Test-Path $Package)) {
        throw "Provide a valid -Package zip path when deploying over -SshTarget."
    }
    $pkgFile = Get-Item $Package
    $remoteStage = "C:\Windows\Temp\" + $pkgFile.Name
    Write-Host "Uploading $($pkgFile.Name) to $SshTarget..."
    & scp $pkgFile.FullName ($SshTarget + ":" + $remoteStage)
    if ($LASTEXITCODE -ne 0) { throw "scp upload failed" }

    $shaFile = $pkgFile.FullName + ".sha256"
    if (Test-Path $shaFile) {
        & scp $shaFile ($SshTarget + ":" + $remoteStage + ".sha256")
    }

    $remoteScript = "try { Remove-Item -Path 'C:\Windows\Temp\t118_unpack' -Recurse -Force -ErrorAction SilentlyContinue; Expand-Archive -Path '$remoteStage' -DestinationPath 'C:\Windows\Temp\t118_unpack' -Force; & 'C:\Windows\Temp\t118_unpack\deploy\deploy.ps1' -Role $Role -Package '$remoteStage' -InstallRoot '$InstallRoot' -DataRoot '$DataRoot'; exit `$LASTEXITCODE } finally { Remove-Item -Path 'C:\Windows\Temp\t118_unpack' -Recurse -Force -ErrorAction SilentlyContinue }"
    & ssh $SshTarget "powershell -ExecutionPolicy Bypass -Command `"$remoteScript`""
    exit $LASTEXITCODE
}

$ServiceName = switch ($Role) {
    "Cart" { "Team118-CartHub" }
    "Debrief" { "Team118-DebriefAgent" }
    "FieldRecorder" { "Team118-FieldRecorder" }
    "DriverStation" { "Team118-DsCompanion" }
    default { "Team118-PitAgent" }
}
$CurrentLink = Join-Path $InstallRoot "current"
$PreviousFile = Join-Path $InstallRoot "previous.txt"

function Stop-NodeService {
    param([string]$Name)
    $stopped = $false
    $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        if ($svc.Status -ne "Stopped") {
            Write-Host "Stopping Windows service $Name..."
            Stop-Service -Name $Name -Force -ErrorAction SilentlyContinue
            $stopDeadline = (Get-Date).AddSeconds(15)
            while ((Get-Date) -lt $stopDeadline) {
                $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
                if ($null -eq $svc -or $svc.Status -eq "Stopped") { break }
                Start-Sleep -Milliseconds 500
            }
            $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
            if ($null -ne $svc -and $svc.Status -ne "Stopped") {
                Write-Warning "Service '$Name' is still in state '$($svc.Status)' after 15s."
            }
        }
        $stopped = $true
    }
    $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Write-Host "Stopping Scheduled Task $Name..."
        Stop-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
        $taskDeadline = (Get-Date).AddSeconds(10)
        while ((Get-Date) -lt $taskDeadline) {
            $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
            if ($null -eq $task -or $task.State -ne "Running") { break }
            Start-Sleep -Milliseconds 500
        }
        $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
        if ($null -ne $task -and $task.State -eq "Running") {
            Write-Warning "Scheduled Task '$Name' is still Running after 10s."
        }
        $stopped = $true
    }
    if (-not $stopped) {
        Write-Host "No existing service or scheduled task '$Name' found yet." -ForegroundColor DarkGray
    }
}

function Start-NodeService {
    param([string]$Name)
    $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        Write-Host "Starting Windows service $Name..."
        Start-Service -Name $Name
        return $true
    }
    $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Write-Host "Starting Scheduled Task $Name..."
        Start-ScheduledTask -TaskName $Name
        return $true
    }
    Write-Warning "Service/Scheduled Task '$Name' is not registered yet. Run provisioning or the setup wizard to register it."
    return $false
}

function Wait-ForHealth {
    param([int]$TargetPort, [int]$TimeoutSeconds = 25, [string]$TargetServiceName = $ServiceName)
    if ($TargetPort -le 0) {
        $deadline = (Get-Date).AddSeconds([math]::Min($TimeoutSeconds, 15))
        Write-Host "Waiting for service $TargetServiceName to reach Running state..." -NoNewline
        while ((Get-Date) -lt $deadline) {
            $svc = Get-Service -Name $TargetServiceName -ErrorAction SilentlyContinue
            $task = if ($null -eq $svc) { Get-ScheduledTask -TaskName $TargetServiceName -ErrorAction SilentlyContinue } else { $null }
            if (($null -ne $svc -and $svc.Status -eq "Running") -or ($null -ne $task -and $task.State -eq "Running")) {
                Start-Sleep -Seconds 2
                $svcCheck = Get-Service -Name $TargetServiceName -ErrorAction SilentlyContinue
                $taskCheck = if ($null -eq $svcCheck) { Get-ScheduledTask -TaskName $TargetServiceName -ErrorAction SilentlyContinue } else { $null }
                if (($null -ne $svcCheck -and $svcCheck.Status -eq "Running") -or ($null -ne $taskCheck -and $taskCheck.State -eq "Running")) {
                    Write-Host " running!" -ForegroundColor Green
                    return $true
                }
            }
            Write-Host "." -NoNewline
            Start-Sleep -Seconds 1
        }
        Write-Host " not running." -ForegroundColor Yellow
        return $false
    }
    $url = "http://127.0.0.1:$TargetPort/api/health"
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    Write-Host "Waiting for service health at $url..." -NoNewline
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            if ($resp.StatusCode -eq 200) {
                Write-Host " ready!" -ForegroundColor Green
                return $true
            }
        }
        catch {}
        Write-Host "." -NoNewline
        Start-Sleep -Seconds 1
    }
    Write-Host " timed out." -ForegroundColor Yellow
    return $false
}

function Set-CurrentJunction {
    param([string]$TargetDir)
    if (Test-Path $CurrentLink) {
        $item = Get-Item $CurrentLink -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            cmd /c rmdir "`"$CurrentLink`"" | Out-Null
        }
        else {
            throw "$CurrentLink exists and is not a junction. Move it aside before deploying."
        }
    }
    cmd /c mklink /J "`"$CurrentLink`"" "`"$TargetDir`"" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create directory junction $CurrentLink -> $TargetDir"
    }
}

function Resolve-BasePython {
    param([string]$ReleaseDir = "")
    if ($ReleaseDir) {
        $bundledPy = Join-Path (Join-Path $ReleaseDir "python") "python.exe"
        if (Test-Path $bundledPy) {
            return $bundledPy
        }
    }
    foreach ($candidate in @(
        (Join-Path $InstallRoot "python\python.exe"),
        (Join-Path $env:USERPROFILE ".conda\envs\mars\python.exe"),
        "C:\ProgramData\miniconda3\envs\mars\python.exe",
        (Join-Path $env:USERPROFILE ".conda\envs\pit-advantagescope\python.exe"),
        "C:\ProgramData\miniconda3\envs\pit-advantagescope\python.exe"
    )) {
        if (Test-Path $candidate) { return $candidate }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $cmd) { return $cmd.Source }
    throw "No base Python 3.12+ interpreter found (and release package did not include a bundled Python runtime)."
}

function Remove-OldReleases {
    param(
        [string]$ReleasesRoot,
        [string]$KeepCurrent,
        [string]$KeepPrevious,
        [int]$KeepCount = 3
    )
    if ($KeepCount -lt 1 -or -not (Test-Path $ReleasesRoot)) { return }
    $protected = @()
    if ($KeepCurrent) { $protected += [IO.Path]::GetFullPath($KeepCurrent).TrimEnd('\') }
    if ($KeepPrevious) { $protected += [IO.Path]::GetFullPath($KeepPrevious).TrimEnd('\') }

    $dirs = Get-ChildItem -Path $ReleasesRoot -Directory | Sort-Object LastWriteTime -Descending
    $kept = 0
    foreach ($d in $dirs) {
        $full = [IO.Path]::GetFullPath($d.FullName).TrimEnd('\')
        if ($protected -contains $full) {
            $kept++
            continue
        }
        if ($kept -lt $KeepCount) {
            $kept++
            continue
        }
        Write-Host "Pruning old release $($d.Name)..." -ForegroundColor DarkGray
        Remove-Item -Path $d.FullName -Recurse -Force -ErrorAction SilentlyContinue
    }
}

if (-not (Test-Path $InstallRoot)) {
    New-Item -ItemType Directory -Path $InstallRoot -Force | Out-Null
}
if (-not (Test-Path $DataRoot)) {
    New-Item -ItemType Directory -Path $DataRoot -Force | Out-Null
}

if ($Rollback) {
    if (-not (Test-Path $PreviousFile)) {
        throw "No previous release recorded in $PreviousFile; cannot rollback."
    }
    $prevTarget = (Get-Content -Path $PreviousFile -Raw).Trim()
    if (-not $prevTarget -or -not (Test-Path $prevTarget)) {
        throw "Previous release directory '$prevTarget' does not exist."
    }
    Write-Host "Rolling back $ServiceName to $prevTarget..."
    Stop-NodeService -Name $ServiceName
    Set-CurrentJunction -TargetDir $prevTarget
    $started = Start-NodeService -Name $ServiceName
    if ($started -and -not $SkipVerify) {
        Wait-ForHealth -TargetPort $Port | Out-Null
        $verifyScript = Join-Path (Join-Path $CurrentLink "deploy") "verify-node.ps1"
        & powershell -NoProfile -ExecutionPolicy Bypass -File $verifyScript -Role $Role -Port $Port -InstallRoot $InstallRoot -DataRoot $DataRoot
        if ($LASTEXITCODE -ne 0) {
            throw "Verification failed after rollback!"
        }
    }
    Write-Host "Rollback complete." -ForegroundColor Green
    exit 0
}

if (-not $Package -or -not (Test-Path $Package)) {
    throw "Provide -Package <path-to-release.zip> or pass -Rollback."
}

$PkgResolved = (Resolve-Path $Package).Path
$ShaSidecar = $PkgResolved + ".sha256"
if (Test-Path $ShaSidecar) {
    $expected = ((Get-Content -Path $ShaSidecar -Raw).Trim() -split "\s+")[0].ToLowerInvariant()
    $actual = (Get-FileHash -Path $PkgResolved -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($expected -ne $actual) {
        throw "SHA-256 mismatch for $PkgResolved (expected $expected, got $actual)"
    }
    Write-Host "SHA-256 verified ($actual)." -ForegroundColor Green
}

$ReleasesRoot = Join-Path $InstallRoot "releases"
if (-not (Test-Path $ReleasesRoot)) {
    New-Item -ItemType Directory -Path $ReleasesRoot -Force | Out-Null
}

$BaseName = [IO.Path]::GetFileNameWithoutExtension($PkgResolved) -replace "^team118-(?:mars|pit-advantagescope)-", ""
$Stamp = (Get-Date).ToString("yyyyMMdd-HHmmss")
$TargetReleaseDir = Join-Path $ReleasesRoot ($BaseName + "_" + $Stamp)
Write-OtaProgress -Stage "extracting" -Percent 55 -Detail "Extracting release archive..."
Write-Host "Extracting release to $TargetReleaseDir..."
New-Item -ItemType Directory -Path $TargetReleaseDir -Force | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::ExtractToDirectory($PkgResolved, $TargetReleaseDir)

if ($Role -ne "FieldRecorder") {
    $BasePython = Resolve-BasePython -ReleaseDir $TargetReleaseDir
    $VenvDir = Join-Path $TargetReleaseDir "venv"
    Write-OtaProgress -Stage "venv" -Percent 68 -Detail "Creating isolated Python runtime..."
    Write-Host "Creating isolated venv using $BasePython..."
    & $BasePython -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create venv using $BasePython" }

    $VenvPython = Join-Path (Join-Path $VenvDir "Scripts") "python.exe"
    $WheelDir = Join-Path $TargetReleaseDir "wheelhouse"
    $SrcDir = Join-Path $TargetReleaseDir "src"

    $pipArgs = @("-m", "pip", "install", "--no-input", "--disable-pip-version-check")
    Write-OtaProgress -Stage "installing" -Percent 78 -Detail "Installing application packages..."
    if ($Role -eq "DriverStation") {
        $wheelPkgs = @("frc-match-core", "httpx")
        $srcPkgs = @((Join-Path $SrcDir "shared"), "httpx")
    }
    else {
        $wheelPkgs = @("frc-match-core", "cart-hub", "pit-agent")
        if (Get-ChildItem -Path $WheelDir -Filter "debrief_agent-*.whl" -ErrorAction SilentlyContinue) {
            $wheelPkgs += "debrief-agent"
        }
        $srcPkgs = @((Join-Path $SrcDir "shared"), (Join-Path $SrcDir "cart-hub-backend"), (Join-Path $SrcDir "pit-agent"))
        $debriefSrc = Join-Path $SrcDir "debrief-agent"
        if (Test-Path $debriefSrc) {
            $srcPkgs += $debriefSrc
        }
    }
    if (Test-Path $WheelDir) {
        Write-Host "Installing prebuilt wheels offline from wheelhouse..."
        & $VenvPython @pipArgs --no-index --find-links $WheelDir @wheelPkgs
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "Offline wheelhouse install failed (Python ABI mismatch?); attempting source install..."
            & $VenvPython @pipArgs @srcPkgs
        }
    }
    else {
        & $VenvPython @pipArgs @srcPkgs
    }
    if ($LASTEXITCODE -ne 0) { throw "pip install into release venv failed" }
}
else {
    Write-OtaProgress -Stage "installing" -Percent 78 -Detail "Staging Node.js Field Recorder files..."
    Write-Host "Skipping Python venv creation for Node.js FieldRecorder role." -ForegroundColor DarkGray
}

$OldTarget = ""
if (Test-Path $CurrentLink) {
    $curItem = Get-Item $CurrentLink -Force
    if ($curItem.Target) {
        $OldTarget = ($curItem.Target | Select-Object -First 1).ToString()
    }
}

if ($OldTarget -or -not $NoStart) {
    Stop-NodeService -Name $ServiceName
}
if ($OldTarget) {
    Set-Content -Path $PreviousFile -Value $OldTarget -Encoding ASCII
}
Set-CurrentJunction -TargetDir $TargetReleaseDir

if ($NoStart) {
    Remove-OldReleases -ReleasesRoot $ReleasesRoot -KeepCurrent $TargetReleaseDir -KeepPrevious $OldTarget -KeepCount $KeepReleases
    Write-OtaProgress -Stage "staged" -Percent 85 -Detail "Release staged at $CurrentLink"
    Write-Host "Release staged and activated at $CurrentLink -> $TargetReleaseDir (service not started due to -NoStart)." -ForegroundColor Green
    exit 0
}

Write-OtaProgress -Stage "restarting" -Percent 92 -Detail "Starting $ServiceName and verifying health..."
$started = Start-NodeService -Name $ServiceName

if ($started -and -not $SkipVerify) {
    Wait-ForHealth -TargetPort $Port | Out-Null
    $verifyScript = Join-Path (Join-Path $CurrentLink "deploy") "verify-node.ps1"
    Write-Host "Running post-deploy verification..."
    & powershell -NoProfile -ExecutionPolicy Bypass -File $verifyScript -Role $Role -Port $Port -InstallRoot $InstallRoot -DataRoot $DataRoot
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Critical verification failed!"
        if ($OldTarget -and (Test-Path $OldTarget)) {
            Write-Warning "Auto-rolling back to $OldTarget..."
            Stop-NodeService -Name $ServiceName
            Set-CurrentJunction -TargetDir $OldTarget
            Start-NodeService -Name $ServiceName | Out-Null
        }
        throw "Deployment aborted and rolled back because verify-node.ps1 failed."
    }
}

Remove-OldReleases -ReleasesRoot $ReleasesRoot -KeepCurrent $TargetReleaseDir -KeepPrevious $OldTarget -KeepCount $KeepReleases
Write-OtaProgress -Stage "complete" -Percent 100 -Detail "Update complete" -Completed $true
Write-Host "Deployment of $ServiceName succeeded ($TargetReleaseDir)." -ForegroundColor Green
