<#
.SYNOPSIS
One-click updater for an installed Team 118 Pit Station, Cart Hub, Debrief Laptop, Field Recorder, or Driver Station.
Launched automatically from the Start Menu "Update to Latest Release" shortcut.
Windows PowerShell 5.1 compatible.
#>
param(
    [ValidateSet("", "Pit", "Cart", "Debrief", "FieldRecorder", "DriverStation")]
    [string]$Role = "",
    [string]$Repo = "lukalyc/mars",
    [string]$Version = "latest",
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$GitHubToken = ""
)

$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-IsAdmin)) {
    $selfPath = $MyInvocation.MyCommand.Path
    if ($selfPath -and (Test-Path $selfPath)) {
        $safeSelf = $selfPath.TrimEnd('\').Replace('"', '\"')
        $safeRepo = $Repo.Replace('"', '\"')
        $safeVer = $Version.Replace('"', '\"')
        $safeInstall = $InstallRoot.TrimEnd('\').Replace('"', '\"')
        $safeData = $DataRoot.TrimEnd('\').Replace('"', '\"')
        $argList = @(
            "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$safeSelf`"",
            "-Repo", "`"$safeRepo`"",
            "-Version", "`"$safeVer`"",
            "-InstallRoot", "`"$safeInstall`"",
            "-DataRoot", "`"$safeData`""
        )
        if ($Role) { $argList += @("-Role", $Role) }
        if ($GitHubToken) {
            $safeToken = $GitHubToken.Replace('"', '\"')
            $argList += @("-GitHubToken", "`"$safeToken`"")
        }
        try {
            $elevProc = Start-Process -FilePath "powershell.exe" -ArgumentList ($argList -join " ") -Verb RunAs -Wait -PassThru
        }
        catch {
            Write-Host "Administrator elevation was cancelled or failed: $($_.Exception.Message)" -ForegroundColor Yellow
            if ([Environment]::UserInteractive) { Read-Host "Press Enter to close" | Out-Null }
            exit 1
        }
        if ($null -eq $elevProc) {
            Write-Host "Administrator elevation did not return a process handle." -ForegroundColor Yellow
            if ([Environment]::UserInteractive) { Read-Host "Press Enter to close" | Out-Null }
            exit 1
        }
        exit $elevProc.ExitCode
    }
}

$MetaFile = Join-Path $DataRoot "install-meta.json"
if (Test-Path $MetaFile) {
    try {
        $meta = Get-Content -Path $MetaFile -Raw | ConvertFrom-Json
        if (-not $Role -and $meta.role) { $Role = $meta.role }
        if ($meta.repo) { $Repo = $meta.repo }
    }
    catch {}
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$InstallScript = Join-Path $ScriptDir "install.ps1"
if (-not (Test-Path $InstallScript)) {
    $InstallScript = Join-Path (Split-Path -Parent $ScriptDir) "install.ps1"
}
if (-not (Test-Path $InstallScript)) {
    throw "Could not find install.ps1 at '$InstallScript'."
}

$callArgs = @{
    Repo        = $Repo
    Version     = $Version
    InstallRoot = $InstallRoot
    DataRoot    = $DataRoot
    UpdateOnly  = $true
}
if ($Role) { $callArgs["Role"] = $Role }
if ($GitHubToken) { $callArgs["GitHubToken"] = $GitHubToken }

$code = 0
try {
    & $InstallScript @callArgs
    if ($null -ne $LASTEXITCODE) { $code = $LASTEXITCODE }
}
catch {
    Write-Host ""
    Write-Host "Update failed: $($_.Exception.Message)" -ForegroundColor Red
    $code = 1
}

Write-Host ""
if ($code -eq 0) {
    Write-Host "Update finished successfully." -ForegroundColor Green
    if ($Role -in @("Debrief", "FieldRecorder", "DriverStation")) {
        Write-Host "REMINDER: Turn Airplane Mode ON (Wi-Fi OFF) before taking this laptop to the competition field." -ForegroundColor Yellow
    }
}
else {
    Write-Host "Update exited with code $code." -ForegroundColor Red
}
Read-Host "Press Enter to close this window"
exit $code
