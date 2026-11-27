<#
.SYNOPSIS
Atomically deploys or rolls back a Team 118 Cart Hub or Pit Agent release on Windows 11.
Supports remote SSH deployment via -SshTarget <user@host>.
Windows PowerShell 5.1 compatible.
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Cart", "Pit")]
    [string]$Role,
    [string]$Package = "",
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [switch]$Rollback,
    [switch]$SkipVerify,
    [string]$SshTarget = ""
)

$ErrorActionPreference = "Stop"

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

    $remoteCmd = "powershell -ExecutionPolicy Bypass -Command `"Expand-Archive -Path '$remoteStage' -DestinationPath 'C:\Windows\Temp\t118_unpack' -Force; & 'C:\Windows\Temp\t118_unpack\deploy\deploy.ps1' -Role $Role -Package '$remoteStage' -InstallRoot '$InstallRoot' -DataRoot '$DataRoot'`""
    & ssh $SshTarget $remoteCmd
    exit $LASTEXITCODE
}

$ServiceName = if ($Role -eq "Cart") { "Team118-CartHub" } else { "Team118-PitAgent" }
$CurrentLink = Join-Path $InstallRoot "current"
$PreviousFile = Join-Path $InstallRoot "previous.txt"

function Stop-NodeService {
    param([string]$Name)
    $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        if ($svc.Status -ne "Stopped") {
            Write-Host "Stopping Windows service $Name..."
            Stop-Service -Name $Name -Force -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 2
        }
        return
    }
    $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Write-Host "Stopping Scheduled Task $Name..."
        Stop-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }
}

function Start-NodeService {
    param([string]$Name)
    $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        Write-Host "Starting Windows service $Name..."
        Start-Service -Name $Name
        Start-Sleep -Seconds 2
        return
    }
    $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Write-Host "Starting Scheduled Task $Name..."
        Start-ScheduledTask -TaskName $Name
        Start-Sleep -Seconds 2
    }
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
    foreach ($candidate in @(
        (Join-Path $env:USERPROFILE ".conda\envs\pit-advantagescope\python.exe"),
        "C:\ProgramData\miniconda3\envs\pit-advantagescope\python.exe"
    )) {
        if (Test-Path $candidate) { return $candidate }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $cmd) { return $cmd.Source }
    throw "No base Python 3.12+ interpreter found on target machine."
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
    Start-NodeService -Name $ServiceName
    if (-not $SkipVerify) {
        $verifyScript = Join-Path (Join-Path $CurrentLink "deploy") "verify-node.ps1"
        & powershell -ExecutionPolicy Bypass -File $verifyScript -Role $Role -DataRoot $DataRoot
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
    Write-Host "SHA-256 verified ($actual)."
}

$ReleasesRoot = Join-Path $InstallRoot "releases"
if (-not (Test-Path $ReleasesRoot)) {
    New-Item -ItemType Directory -Path $ReleasesRoot -Force | Out-Null
}

$BaseName = [IO.Path]::GetFileNameWithoutExtension($PkgResolved) -replace "^team118-pit-advantagescope-", ""
$Stamp = (Get-Date).ToString("yyyyMMdd-HHmmss")
$TargetReleaseDir = Join-Path $ReleasesRoot ($BaseName + "_" + $Stamp)
Write-Host "Extracting release to $TargetReleaseDir..."
Expand-Archive -Path $PkgResolved -DestinationPath $TargetReleaseDir -Force

$BasePython = Resolve-BasePython
$VenvDir = Join-Path $TargetReleaseDir "venv"
Write-Host "Creating isolated venv using $BasePython..."
& $BasePython -m venv $VenvDir
if ($LASTEXITCODE -ne 0) { throw "Failed to create venv" }

$VenvPython = Join-Path (Join-Path $VenvDir "Scripts") "python.exe"
$WheelDir = Join-Path $TargetReleaseDir "wheelhouse"
$SrcDir = Join-Path $TargetReleaseDir "src"

$pipArgs = @("-m", "pip", "install", "--no-input")
if (Test-Path $WheelDir) {
    Write-Host "Installing prebuilt wheels offline from wheelhouse..."
    & $VenvPython @pipArgs --no-index --find-links $WheelDir frc-match-core cart-hub pit-agent
}
else {
    & $VenvPython @pipArgs (Join-Path $SrcDir "shared") (Join-Path $SrcDir "cart-hub-backend") (Join-Path $SrcDir "pit-agent")
}
if ($LASTEXITCODE -ne 0) { throw "pip install into release venv failed" }

$OldTarget = ""
if (Test-Path $CurrentLink) {
    $curItem = Get-Item $CurrentLink -Force
    if ($curItem.Target) {
        $OldTarget = ($curItem.Target | Select-Object -First 1).ToString()
    }
}

Stop-NodeService -Name $ServiceName
if ($OldTarget) {
    Set-Content -Path $PreviousFile -Value $OldTarget -Encoding ASCII
}
Set-CurrentJunction -TargetDir $TargetReleaseDir
Start-NodeService -Name $ServiceName

if (-not $SkipVerify) {
    $verifyScript = Join-Path (Join-Path $CurrentLink "deploy") "verify-node.ps1"
    Write-Host "Running post-deploy verification..."
    & powershell -ExecutionPolicy Bypass -File $verifyScript -Role $Role -DataRoot $DataRoot
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Verification failed!"
        if ($OldTarget -and (Test-Path $OldTarget)) {
            Write-Warning "Auto-rolling back to $OldTarget..."
            Stop-NodeService -Name $ServiceName
            Set-CurrentJunction -TargetDir $OldTarget
            Start-NodeService -Name $ServiceName
        }
        throw "Deployment aborted and rolled back because verify-node.ps1 failed."
    }
}

Write-Host "Deployment of $ServiceName succeeded ($TargetReleaseDir)." -ForegroundColor Green
