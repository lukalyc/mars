<#
.SYNOPSIS
Legacy dev-checkout installer for Team 118 Pit Sync Agent on Windows 11.
For production competition machines, use the root `install.ps1` wizard instead
(installs isolated bundled Python + WinSW service under C:\Team118).
Windows PowerShell 5.1 compatible.
#>
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PitAgentRoot = Split-Path -Parent $ScriptDir
$RepoRoot = Split-Path -Parent $PitAgentRoot
$ConfigPath = Join-Path $PitAgentRoot "config.yaml"

Write-Host "[1/5] Resolving Python 3.12+ interpreter..."
$PythonExe = ""
$VenvPy = Join-Path (Join-Path (Join-Path $RepoRoot ".venv") "Scripts") "python.exe"
if (Test-Path $VenvPy) {
    $PythonExe = $VenvPy
}
else {
    foreach ($envName in @("mars", "pit-advantagescope")) {
        $condaPy = Join-Path $env:USERPROFILE ".conda\envs\$envName\python.exe"
        if (Test-Path $condaPy) {
            $PythonExe = $condaPy
            break
        }
    }
}
if (-not $PythonExe) {
    $cmdPy = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $cmdPy -and $cmdPy.Source) { $PythonExe = $cmdPy.Source.Trim() }
}
$PythonExe = ([string]$PythonExe).Trim()
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    throw "Python 3.12+ not found. Create .venv, run 'conda env create -f environment.yml', or use root install.ps1."
}
Write-Host "  Using: $PythonExe" -ForegroundColor Cyan

Write-Host "[2/5] Installing shared and pit-agent editable packages..."
& $PythonExe -m pip install --no-input -e (Join-Path $RepoRoot "shared") -e $PitAgentRoot
if ($LASTEXITCODE -ne 0) { throw "Failed to install shared and pit-agent packages." }

if (-not (Test-Path $ConfigPath)) {
    Copy-Item (Join-Path $PitAgentRoot "config.example.yaml") $ConfigPath
    Write-Host "Created $ConfigPath from config.example.yaml"
}

Write-Host "[3/5] Checking external tools (rclone)..."
if (-not (Get-Command rclone -ErrorAction SilentlyContinue)) {
    Write-Warning "rclone not found on PATH. Install via: winget install Rclone.Rclone (and configure C:\ProgramData\Team118\rclone.conf)."
}

Write-Host "[4/5] Registering Windows Task Scheduler job..."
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
$ShortcutBase = "Team 118 Pit Sync Dashboard"
$LnkPath = Join-Path $Desktop ($ShortcutBase + ".lnk")
$UrlPath = Join-Path $Desktop ($ShortcutBase + ".url")
$DashboardUrl = "http://127.0.0.1:8090"

$BrowserCandidates = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe",
    "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe"
)
if ($env:LOCALAPPDATA) {
    $BrowserCandidates += (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
}
$Browser = $null
foreach ($candidate in $BrowserCandidates) {
    if ($candidate -and (Test-Path $candidate)) {
        $Browser = $candidate
        break
    }
}

if ($Browser) {
    if (Test-Path $UrlPath) { Remove-Item $UrlPath -Force -ErrorAction SilentlyContinue }
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($LnkPath)
    $Shortcut.TargetPath = $Browser
    $Shortcut.Arguments = "--app=$DashboardUrl"
    $Shortcut.Description = "Open Team 118 Pit Sync Dashboard"
    $Shortcut.IconLocation = "$Browser,0"
    $Shortcut.Save()
}
else {
    if (Test-Path $LnkPath) { Remove-Item $LnkPath -Force -ErrorAction SilentlyContinue }
    Set-Content -Path $UrlPath -Value "[InternetShortcut]`r`nURL=$DashboardUrl" -Encoding ASCII
}

Write-Host "Installation complete! Start now with: Start-ScheduledTask -TaskName 'Team118-PitAgent'"
