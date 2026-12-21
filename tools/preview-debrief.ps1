<#
.SYNOPSIS
Runs a local, non-auto-launching preview of the Team 118 MARS Debrief Video Browser.
Seeds fake competition matches with 1-second Robonauts title card MP4s (when FFmpeg is available)
or synthetic seekable WebM clips otherwise. Windows PowerShell 5.1 compatible.
#>
param(
    [int]$Port = 8095,
    [switch]$Reset,
    [switch]$Rebuild,
    [switch]$Dev,
    [string]$ArchiveDir = "",
    [string]$Ffmpeg = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PlayerDir = Join-Path $RepoRoot "debrief-agent\player"
$DistIndex = Join-Path $PlayerDir "dist\index.html"

$PythonCandidates = @(
    (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
    (Join-Path $RepoRoot "venv\Scripts\python.exe")
)
$PythonExe = $null
foreach ($Candidate in $PythonCandidates) {
    if (Test-Path -LiteralPath $Candidate) {
        $PythonExe = $Candidate
        break
    }
}
if (-not $PythonExe) {
    $Cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($Cmd) {
        $PythonExe = $Cmd.Source
    }
}
if (-not $PythonExe) {
    throw "Python 3.12+ was not found. Create .venv or install python on PATH."
}

$ExtraPaths = @(
    (Join-Path $RepoRoot "shared"),
    (Join-Path $RepoRoot "debrief-agent"),
    $RepoRoot
)
if ($env:PYTHONPATH) {
    $env:PYTHONPATH = (($ExtraPaths -join ";") + ";" + $env:PYTHONPATH)
} else {
    $env:PYTHONPATH = ($ExtraPaths -join ";")
}

if (-not $Dev -and ($Rebuild -or -not (Test-Path -LiteralPath $DistIndex))) {
    $NpmCmd = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $NpmCmd) {
        throw "npm was not found on PATH. Install Node.js to build debrief-agent/player."
    }
    if (-not (Test-Path -LiteralPath (Join-Path $PlayerDir "node_modules"))) {
        Write-Host "Installing debrief-agent/player npm dependencies..."
        & $NpmCmd.Source --prefix $PlayerDir ci
        if ($LASTEXITCODE -ne 0) {
            throw "npm ci failed for debrief-agent/player"
        }
    }
    Write-Host "Building debrief-agent/player frontend..."
    & $NpmCmd.Source --prefix $PlayerDir run build
    if ($LASTEXITCODE -ne 0) {
        throw "npm run build failed for debrief-agent/player"
    }
}

$PyArgs = @("-m", "tools.preview_debrief", "--port", "$Port", "--no-build")
if ($Reset) {
    $PyArgs += "--reset"
}
if ($ArchiveDir) {
    $PyArgs += @("--archive-dir", $ArchiveDir)
}
if ($Ffmpeg) {
    $PyArgs += @("--ffmpeg", $Ffmpeg)
}

if (-not $Dev) {
    Write-Host "Starting MARS Debrief preview at http://127.0.0.1:$Port (auto-launch disabled)..."
    & $PythonExe @PyArgs
    if ($LASTEXITCODE -ne 0) {
        throw "preview_debrief exited with code $LASTEXITCODE"
    }
    exit 0
}

$NpmCmd = Get-Command npm -ErrorAction SilentlyContinue
if (-not $NpmCmd) {
    throw "npm was not found on PATH. Install Node.js to run -Dev mode."
}
if (-not (Test-Path -LiteralPath (Join-Path $PlayerDir "node_modules"))) {
    Write-Host "Installing debrief-agent/player npm dependencies..."
    & $NpmCmd.Source --prefix $PlayerDir ci
    if ($LASTEXITCODE -ne 0) {
        throw "npm ci failed for debrief-agent/player"
    }
}

Write-Host "Starting Debrief backend on http://127.0.0.1:$Port and Vite dev server on http://127.0.0.1:5175..."
Write-Host "Open http://127.0.0.1:5175 in your browser (auto-launch disabled). Press Ctrl+C to stop both."
$QuotedPyArgs = $PyArgs | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
$BackendProc = Start-Process -FilePath $PythonExe -ArgumentList $QuotedPyArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru
try {
    & $NpmCmd.Source --prefix $PlayerDir run dev
    if ($LASTEXITCODE -ne 0) {
        throw "Vite dev server exited with code $LASTEXITCODE"
    }
} finally {
    if ($BackendProc -and -not $BackendProc.HasExited) {
        Stop-Process -Id $BackendProc.Id -Force -ErrorAction SilentlyContinue
    }
}
