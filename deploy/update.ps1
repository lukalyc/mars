<#
.SYNOPSIS
One-click updater for an installed Team 118 Pit Station, Cart Hub, or Debrief Laptop.
Launched automatically from the Start Menu "Update to Latest Release" shortcut.
Windows PowerShell 5.1 compatible.
#>
param(
    [ValidateSet("", "Pit", "Cart", "Debrief")]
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
        $argList = @(
            "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$selfPath`"",
            "-Repo", "`"$Repo`"",
            "-Version", "`"$Version`"",
            "-InstallRoot", "`"$InstallRoot`"",
            "-DataRoot", "`"$DataRoot`""
        )
        if ($Role) { $argList += @("-Role", $Role) }
        if ($GitHubToken) { $argList += @("-GitHubToken", "`"$GitHubToken`"") }
        $elevProc = Start-Process -FilePath "powershell.exe" -ArgumentList ($argList -join " ") -Verb RunAs -Wait -PassThru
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
    if ($Role -eq "Debrief") {
        Write-Host "REMINDER: Turn Airplane Mode ON (Wi-Fi OFF) before taking this laptop to the competition field." -ForegroundColor Yellow
    }
}
else {
    Write-Host "Update exited with code $code." -ForegroundColor Red
}
Read-Host "Press Enter to close this window"
exit $code
