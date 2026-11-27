<#
.SYNOPSIS
Builds a versioned, offline-capable Team 118 Windows 11 release zip + SHA-256 checksum.
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$Version = "0.1.0",
    [string]$OutputDir = ".\releases",
    [switch]$SkipFrontendBuild,
    [switch]$SkipWheelhouse,
    [string]$BinDir = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir

function Resolve-PythonExe {
    $condaPython = Join-Path $env:USERPROFILE ".conda\envs\pit-advantagescope\python.exe"
    if (Test-Path $condaPython) {
        return $condaPython
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $cmd) {
        return $cmd.Source
    }
    throw "Python executable not found."
}

$PythonExe = Resolve-PythonExe

if (-not $SkipFrontendBuild) {
    $cartFrontend = Join-Path (Join-Path $RepoRoot "cart-hub") "frontend"
    $pitDashboard = Join-Path (Join-Path $RepoRoot "pit-agent") "dashboard"
    foreach ($feDir in @($cartFrontend, $pitDashboard)) {
        if (Test-Path (Join-Path $feDir "package.json")) {
            Write-Host "Building frontend in $feDir..."
            Push-Location $feDir
            try {
                if (-not (Test-Path (Join-Path $feDir "node_modules"))) {
                    npm install
                    if ($LASTEXITCODE -ne 0) { throw "npm install failed in $feDir" }
                }
                npm run build
                if ($LASTEXITCODE -ne 0) { throw "npm run build failed in $feDir" }
            }
            finally {
                Pop-Location
            }
        }
    }
}

if (-not (Test-Path $OutputDir)) {
    New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
}
$ResolvedOut = (Resolve-Path $OutputDir).Path
$StageRoot = Join-Path $ResolvedOut ("_stage_" + $Version)
if (Test-Path $StageRoot) {
    Remove-Item -Path $StageRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $StageRoot -Force | Out-Null

try {
    Write-Host "Staging Python packages..."
    $SrcStage = Join-Path $StageRoot "src"
    New-Item -ItemType Directory -Path $SrcStage -Force | Out-Null

    $sharedSrc = Join-Path $RepoRoot "shared"
    $cartBackendSrc = Join-Path (Join-Path $RepoRoot "cart-hub") "backend"
    $pitSrc = Join-Path $RepoRoot "pit-agent"

    $robocopyExclude = @("__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", "node_modules", "tests", "dashboard", "windows", "*.egg-info")
    & robocopy $sharedSrc (Join-Path $SrcStage "shared") /E /XD __pycache__ .pytest_cache .ruff_cache tests *.egg-info | Out-Null
    & robocopy $cartBackendSrc (Join-Path $SrcStage "cart-hub-backend") /E /XD __pycache__ .pytest_cache .ruff_cache tests *.egg-info | Out-Null
    & robocopy $pitSrc (Join-Path $SrcStage "pit-agent") /E /XD __pycache__ .pytest_cache .ruff_cache tests dashboard windows *.egg-info | Out-Null

    Write-Host "Staging built frontend assets..."
    $FrontendStage = Join-Path $StageRoot "frontend"
    $CartDist = Join-Path (Join-Path (Join-Path $RepoRoot "cart-hub") "frontend") "dist"
    $PitDist = Join-Path (Join-Path (Join-Path $RepoRoot "pit-agent") "dashboard") "dist"
    if (Test-Path $CartDist) {
        $destCartDist = Join-Path $FrontendStage "cart-hub"
        New-Item -ItemType Directory -Path $destCartDist -Force | Out-Null
        Copy-Item -Path (Join-Path $CartDist "*") -Destination $destCartDist -Recurse -Force
    }
    if (Test-Path $PitDist) {
        $destPitDist = Join-Path $FrontendStage "pit-agent"
        New-Item -ItemType Directory -Path $destPitDist -Force | Out-Null
        Copy-Item -Path (Join-Path $PitDist "*") -Destination $destPitDist -Recurse -Force
    }

    Write-Host "Staging deploy scripts and WinSW configs..."
    $DeployStage = Join-Path $StageRoot "deploy"
    New-Item -ItemType Directory -Path $DeployStage -Force | Out-Null
    Copy-Item -Path (Join-Path $ScriptDir "*") -Destination $DeployStage -Recurse -Force

    if (-not $SkipWheelhouse) {
        Write-Host "Building offline wheelhouse..."
        $WheelDir = Join-Path $StageRoot "wheelhouse"
        New-Item -ItemType Directory -Path $WheelDir -Force | Out-Null
        & $PythonExe -m pip wheel --wheel-dir $WheelDir --find-links $WheelDir (Join-Path $SrcStage "shared") (Join-Path $SrcStage "cart-hub-backend") (Join-Path $SrcStage "pit-agent")
        if ($LASTEXITCODE -ne 0) { throw "pip wheel failed for release packages" }
    }

    $BundledBins = @()
    $BinStage = Join-Path $StageRoot "bin"
    New-Item -ItemType Directory -Path $BinStage -Force | Out-Null
    if ($BinDir -and (Test-Path $BinDir)) {
        foreach ($exeName in @("rclone.exe", "ffmpeg.exe", "adb.exe", "winsw.exe")) {
            $candidate = Join-Path $BinDir $exeName
            if (Test-Path $candidate) {
                Copy-Item -Path $candidate -Destination (Join-Path $BinStage $exeName) -Force
                $BundledBins += $exeName
            }
        }
    }

    $GitSha = "nogit"
    if (Test-Path (Join-Path $RepoRoot ".git")) {
        try {
            $shaOut = (& git -C $RepoRoot rev-parse --short HEAD 2>$null)
            if ($LASTEXITCODE -eq 0 -and $shaOut) {
                $GitSha = ($shaOut | Select-Object -First 1).ToString().Trim()
            }
        }
        catch {
            $GitSha = "nogit"
        }
    }

    $ManifestObj = @{
        version = $Version
        built_at_utc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        git_commit = $GitSha
        bundled_bins = $BundledBins
        wheelhouse_included = (-not $SkipWheelhouse)
    }
    $ManifestJson = $ManifestObj | ConvertTo-Json -Depth 4
    Set-Content -Path (Join-Path $StageRoot "release-manifest.json") -Value $ManifestJson -Encoding UTF8

    $ZipName = "team118-pit-advantagescope-" + $Version + ".zip"
    $ZipPath = Join-Path $ResolvedOut $ZipName
    if (Test-Path $ZipPath) {
        Remove-Item -Path $ZipPath -Force
    }
    Write-Host "Compressing $ZipPath..."
    Compress-Archive -Path (Join-Path $StageRoot "*") -DestinationPath $ZipPath -Force

    $HashHex = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $ShaPath = $ZipPath + ".sha256"
    Set-Content -Path $ShaPath -Value ($HashHex + "  " + $ZipName) -Encoding ASCII

    Write-Host "Release built successfully:" -ForegroundColor Green
    Write-Host "  Package : $ZipPath"
    Write-Host "  SHA-256 : $HashHex"
}
finally {
    if (Test-Path $StageRoot) {
        Remove-Item -Path $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
