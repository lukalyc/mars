<#
.SYNOPSIS
Installs and registers the Team 118 Pit Sync Agent on Windows 11.
#>
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PitAgentRoot = Split-Path -Parent $ScriptDir
$RepoRoot = Split-Path -Parent $PitAgentRoot
$ConfigPath = Join-Path $PitAgentRoot "config.yaml"

Write-Host "[1/5] Checking Conda environment 'pit-advantagescope'..."
conda run -n pit-advantagescope python --version
if ($LASTEXITCODE -ne 0) {
    Write-Error "Conda environment 'pit-advantagescope' not found. Run: conda env create -f environment.yml"
}

Write-Host "[2/5] Installing shared and pit-agent editable packages..."
conda run -n pit-advantagescope pip install -e (Join-Path $RepoRoot "shared")
conda run -n pit-advantagescope pip install --no-deps -e $PitAgentRoot

if (-not (Test-Path $ConfigPath)) {
    Copy-Item (Join-Path $PitAgentRoot "config.example.yaml") $ConfigPath
    Write-Host "Created $ConfigPath from config.example.yaml"
}

Write-Host "[3/5] Checking external tools (rclone & ffmpeg)..."
if (-not (Get-Command rclone -ErrorAction SilentlyContinue)) {
    Write-Warning "rclone not found on PATH. Install via: winget install Rclone.Rclone"
}
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Warning "ffmpeg not found on PATH. Install via: winget install Gyan.FFmpeg"
}

Write-Host "[4/5] Registering Windows Task Scheduler login job..."
$PythonExe = conda run -n pit-advantagescope python -c "import sys; print(sys.executable)"
$PythonWExe = $PythonExe -replace "python\.exe$", "pythonw.exe"
if (-not (Test-Path $PythonWExe)) { $PythonWExe = $PythonExe }

$Action = New-ScheduledTaskAction -Execute $PythonWExe -Argument "-m pit_agent.app --config `"$ConfigPath`"" -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "Team118-PitAgent" -Action $Action -Trigger $Trigger -Settings $Settings -Description "Team 118 FRC Pit Sync & Google Shared Drive Uploader" -Force | Out-Null

Write-Host "[5/5] Creating Desktop shortcut for Pit Dashboard..."
$Desktop = [Environment]::GetFolderPath("Desktop")
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut((Join-Path $Desktop "Team 118 Pit Sync Dashboard.lnk"))
$Shortcut.TargetPath = "http://localhost:8090"
$Shortcut.Save()

Write-Host "Installation complete! Start now with: Start-ScheduledTask -TaskName 'Team118-PitAgent'"
