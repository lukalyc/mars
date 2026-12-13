<#
.SYNOPSIS
Installs and registers the Team 118 Pit Sync Agent on Windows 11.
#>
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PitAgentRoot = Split-Path -Parent $ScriptDir
$RepoRoot = Split-Path -Parent $PitAgentRoot
$ConfigPath = Join-Path $PitAgentRoot "config.yaml"

Write-Host "[1/5] Checking Conda environment 'mars'..."
conda run -n mars python --version
if ($LASTEXITCODE -ne 0) {
    Write-Error "Conda environment 'mars' not found. Run: conda env create -f environment.yml"
}

Write-Host "[2/5] Installing shared and pit-agent editable packages..."
conda run -n mars pip install -e (Join-Path $RepoRoot "shared")
conda run -n mars pip install --no-deps -e $PitAgentRoot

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

Write-Host "[4/5] Registering Windows Task Scheduler job..."
$PythonExe = conda run -n mars python -c "import sys; print(sys.executable)"
$PythonWExe = $PythonExe -replace "python\.exe$", "pythonw.exe"
if (-not (Test-Path $PythonWExe)) { $PythonWExe = $PythonExe }

$IsAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$Action = New-ScheduledTaskAction -Execute $PythonWExe -Argument "-m pit_agent.app --config `"$ConfigPath`"" -WorkingDirectory $RepoRoot
$Trigger = if ($IsAdmin) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn }
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

$TaskParams = @{
    TaskName    = "Team118-PitAgent"
    Action      = $Action
    Trigger     = $Trigger
    Settings    = $Settings
    Description = "Team 118 FRC Pit Sync & Google Shared Drive Uploader"
    Force       = $true
}
if ($IsAdmin) {
    $TaskParams["Principal"] = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
}
Register-ScheduledTask @TaskParams | Out-Null

Write-Host "[5/5] Creating Desktop shortcut for Pit Dashboard..."
$Desktop = [Environment]::GetFolderPath("Desktop")
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut((Join-Path $Desktop "Team 118 Pit Sync Dashboard.lnk"))
$Shortcut.TargetPath = "http://localhost:8090"
$Shortcut.Save()

Write-Host "Installation complete! Start now with: Start-ScheduledTask -TaskName 'Team118-PitAgent'"
