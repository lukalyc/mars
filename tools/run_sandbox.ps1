<#
.SYNOPSIS
Launches the full 4-service Team 118 local sandbox (Mock roboRIO, Mock Limelight, Cart Hub, Pit Agent).
Windows PowerShell 5.1 compatible.
#>
param(
    [string]$SandboxDir = ".\data\sandbox",
    [string]$RealLogsDir = "..\match-logs",
    [double]$FlushSeconds = 6.0,
    [switch]$Reset,
    [switch]$SkipFrontendBuild,
    [string]$TbaKey = "",
    [string]$TbaEvent = "",
    [int]$TbaYear = 2026,
    [switch]$AllEvents
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir

# Ensure sandbox subprocesses resolve packages and frontend/dist from this checkout/worktree
$RepoPyPaths = @(
    (Join-Path $RepoRoot "shared"),
    (Join-Path (Join-Path $RepoRoot "cart-hub") "backend"),
    (Join-Path $RepoRoot "pit-agent"),
    $RepoRoot
) -join ";"
if ($env:PYTHONPATH) {
    $env:PYTHONPATH = "$RepoPyPaths;$($env:PYTHONPATH)"
} else {
    $env:PYTHONPATH = $RepoPyPaths
}

function Resolve-PythonExe {
    $bundledPy = Join-Path (Join-Path $RepoRoot "python") "python.exe"
    if (Test-Path $bundledPy) {
        return $bundledPy
    }
    $venvPy = Join-Path (Join-Path (Join-Path $RepoRoot ".venv") "Scripts") "python.exe"
    if (Test-Path $venvPy) {
        return $venvPy
    }
    foreach ($envName in @("mars", "pit-advantagescope")) {
        $condaPython = Join-Path $env:USERPROFILE ".conda\envs\$envName\python.exe"
        if (Test-Path $condaPython) {
            return $condaPython
        }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $cmd) {
        return $cmd.Source
    }
    throw "Python executable not found. Activate the 'mars' conda env, create .venv, or add python to PATH."
}

$PythonExe = Resolve-PythonExe

function Ensure-FrontendDist {
    param([string]$AppDir, [string]$Label)
    $distIndex = Join-Path (Join-Path $AppDir "dist") "index.html"
    $needsBuild = -not (Test-Path $distIndex)
    if (-not $needsBuild) {
        $distTime = (Get-Item $distIndex).LastWriteTimeUtc
        $inputs = @()
        foreach ($name in @("index.html", "package.json")) {
            $p = Join-Path $AppDir $name
            if (Test-Path $p) { $inputs += Get-Item $p }
        }
        $srcDir = Join-Path $AppDir "src"
        if (Test-Path $srcDir) {
            $inputs += Get-ChildItem -Path $srcDir -Recurse -File
        }
        $sharedUiDir = Join-Path $RepoRoot "shared-ui"
        if (Test-Path $sharedUiDir) {
            $inputs += Get-ChildItem -Path $sharedUiDir -Recurse -File
        }
        foreach ($item in $inputs) {
            if ($item.LastWriteTimeUtc -gt $distTime) {
                $needsBuild = $true
                break
            }
        }
    }
    if (-not $needsBuild) { return }

    $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
    if ($null -eq $npmCmd) {
        Write-Warning "npm not found; skipping rebuild for $Label."
        return
    }
    Write-Host "Rebuilding $Label frontend dist..." -ForegroundColor Cyan
    Push-Location $AppDir
    try {
        if (-not (Test-Path "node_modules")) {
            & npm ci
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed in $AppDir" }
        }
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed in $AppDir" }
    } finally {
        Pop-Location
    }
}

if (-not $SkipFrontendBuild) {
    Ensure-FrontendDist -AppDir (Join-Path (Join-Path $RepoRoot "cart-hub") "frontend") -Label "Cart Hub"
    Ensure-FrontendDist -AppDir (Join-Path (Join-Path $RepoRoot "pit-agent") "dashboard") -Label "Pit Agent"
}

if ($Reset -and (Test-Path $SandboxDir)) {
    Write-Host "Resetting sandbox at $SandboxDir..."
    & $PythonExe -m tools.sandbox_ctl reset --sandbox-dir $SandboxDir
    if ($LASTEXITCODE -ne 0) {
        throw "sandbox_ctl reset failed"
    }
}

if ($TbaKey -or $TbaEvent -or $AllEvents) {
    Write-Host "[0/3] Seeding sandbox from The Blue Alliance ($TbaYear)..."
    if ($TbaKey) {
        $env:MARS_TBA_API_KEY = $TbaKey
    }
    $seedArgs = @("-m", "tools.sandbox_ctl", "seed-tba", "--sandbox-dir", $SandboxDir, "--year", "$TbaYear")
    if ($TbaEvent) {
        $seedArgs += @("--event", $TbaEvent)
    }
    if ($AllEvents) {
        $seedArgs += "--all-events"
    }
    & $PythonExe @seedArgs
    if ($LASTEXITCODE -ne 0) {
        throw "sandbox_ctl seed-tba failed"
    }
}

Write-Host "[1/3] Initializing sandbox at $SandboxDir..."
& $PythonExe -m tools.sandbox_ctl init --sandbox-dir $SandboxDir --real-logs $RealLogsDir
if ($LASTEXITCODE -ne 0) {
    throw "sandbox_ctl init failed"
}

$ResolvedSandbox = (Resolve-Path $SandboxDir).Path
$RioDir = Join-Path $ResolvedSandbox "rio_logs"
$LlDir = Join-Path $ResolvedSandbox "ll_front"
$CartConfig = Join-Path $ResolvedSandbox "sandbox-cart.yaml"
$PitConfig = Join-Path $ResolvedSandbox "sandbox-pit.yaml"
$LogsDir = Join-Path $ResolvedSandbox "logs"

$procs = @()
try {
    Write-Host "[2/3] Starting mock hardware + Cart Hub + Pit Agent..."
    $procs += Start-Process -FilePath $PythonExe -ArgumentList "-m tools.mock_roborio_sftp --port 2222 --logs-dir `"$RioDir`"" -WorkingDirectory $RepoRoot -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $LogsDir "mock_roborio.out.log") -RedirectStandardError (Join-Path $LogsDir "mock_roborio.err.log")
    $procs += Start-Process -FilePath $PythonExe -ArgumentList "-m tools.mock_limelight_http --port 5801 --recordings-dir `"$LlDir`" --simulate-flush-seconds $FlushSeconds" -WorkingDirectory $RepoRoot -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $LogsDir "mock_limelight.out.log") -RedirectStandardError (Join-Path $LogsDir "mock_limelight.err.log")
    $procs += Start-Process -FilePath $PythonExe -ArgumentList "-m cart_hub.app --config `"$CartConfig`" --no-mdns" -WorkingDirectory $RepoRoot -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $LogsDir "cart_hub.out.log") -RedirectStandardError (Join-Path $LogsDir "cart_hub.err.log")
    $procs += Start-Process -FilePath $PythonExe -ArgumentList "-m pit_agent.app --config `"$PitConfig`"" -WorkingDirectory $RepoRoot -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $LogsDir "pit_agent.out.log") -RedirectStandardError (Join-Path $LogsDir "pit_agent.err.log")

    Start-Sleep -Seconds 2
    Write-Host ""
    Write-Host "[3/3] Team 118 Sandbox Running!" -ForegroundColor Green
    Write-Host "  Cart Touchscreen UI : http://127.0.0.1:8080"
    Write-Host "  Driver Station View : http://127.0.0.1:8080/ds"
    Write-Host "  Pit Agent Dashboard : http://127.0.0.1:8090"
    Write-Host "  Sandbox Logs        : $LogsDir"
    Write-Host ""
    Write-Host "Drop a new simulated match in another terminal with:"
    Write-Host "  python -m tools.sandbox_ctl drop-match Q42 --with-video --with-limelight"
    Write-Host "Set Active Match to Q42 in the Cart UI (or assign the run in Review & Assign / Staged Triage)."
    Write-Host ""
    Write-Host "Press Ctrl+C to stop all sandbox processes."

    while ($true) {
        Start-Sleep -Seconds 1
        foreach ($p in $procs) {
            if ($p.HasExited) {
                throw "Sandbox process (PID $($p.Id)) exited unexpectedly with code $($p.ExitCode). Check $LogsDir."
            }
        }
    }
}
finally {
    Write-Host "Stopping sandbox processes..."
    foreach ($p in $procs) {
        if ($null -ne $p -and -not $p.HasExited) {
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        }
    }
}
