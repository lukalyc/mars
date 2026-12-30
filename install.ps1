<#
.SYNOPSIS
Team 118 MARS (Match Archive & Robot Sync) - One-Command Installer & Interactive Setup Wizard.
Downloads the latest (or specified) official GitHub Release, verifies SHA-256,
installs the self-contained Python 3.12 runtime + packages, configures the Pit Station,
Cart Hub, Debrief Laptop, Field Recorder, or Driver Station interactively, registers background services, and creates
Desktop & Start Menu shortcuts.

Works with zero tokens on the public lukalyc/mars repository (also supports optional
-GitHubToken / $env:GITHUB_TOKEN for private forks, or offline -Package path\to\release.zip).

Windows PowerShell 5.1 compatible.
#>
param(
    [string]$Repo = "lukalyc/mars",
    [string]$Version = "latest",
    [ValidateSet("", "Pit", "Cart", "Debrief", "FieldRecorder", "DriverStation")]
    [string]$Role = "",
    [string]$InstallRoot = "C:\Team118",
    [string]$DataRoot = "C:\ProgramData\Team118",
    [string]$ArchiveRoot = "C:\FRC_MatchData",
    [string]$Package = "",
    [string]$GitHubToken = "",
    [string]$PairingToken = "",
    [switch]$UpdateOnly,
    [switch]$NonInteractive,
    [switch]$ForceConfig,
    [switch]$SkipShortcuts,
    [switch]$EnableBootKiosk,
    [string]$ProgressFile = "",
    [string]$ConfigOverridesJson = "",
    # Replace the chosen adapter's IP settings instead of adding the 10.TE.AM.x address as a
    # secondary alias. The default keeps DHCP/internet intact on single-NIC machines.
    [switch]$ReplaceAddress
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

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

$TokenStoreDir = Join-Path $env:LOCALAPPDATA "Team118"
$TokenStorePath = Join-Path $TokenStoreDir "github-token.dat"
$MetaFile = Join-Path $DataRoot "install-meta.json"

function Write-InstallMeta {
    param([string]$Version)
    # Written as soon as the release is staged, not at the end of the wizard: if provisioning
    # fails part-way, the next run must still know which role this machine is.
    $metaObj = [ordered]@{
        role         = $Role
        repo         = $Repo
        version      = $Version
        install_root = $InstallRoot
        data_root    = $DataRoot
        archive_root = $ArchiveRoot
        installed_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    }
    $metaParent = Split-Path -Parent $MetaFile
    if ($metaParent -and -not (Test-Path $metaParent)) {
        New-Item -ItemType Directory -Path $metaParent -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($MetaFile, ($metaObj | ConvertTo-Json -Depth 4), (New-Object System.Text.UTF8Encoding($false)))
}

function Get-InstalledRoleFallback {
    # Older releases (and interrupted runs) may have no install-meta.json even though a role
    # config exists on disk; infer the role so the menu never shows "Unknown".
    if (Test-Path (Join-Path $DataRoot "cart-config.yaml")) { return "Cart" }
    if (Test-Path (Join-Path $DataRoot "debrief-config.yaml")) { return "Debrief" }
    if (Test-Path (Join-Path $DataRoot "field-recorder-config.json")) { return "FieldRecorder" }
    if (Test-Path (Join-Path $DataRoot "ds-config.yaml")) { return "DriverStation" }
    if (Test-Path (Join-Path $DataRoot "pit-config.yaml")) { return "Pit" }
    return "Unknown"
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Write-Banner {
    Write-Host ""
    Write-Host "================================================================" -ForegroundColor Cyan
    Write-Host "  Team 118 MARS (Match Archive & Robot Sync)  |  Setup Wizard" -ForegroundColor Cyan
    Write-Host "================================================================" -ForegroundColor Cyan
    Write-Host ""
}

function Read-Default {
    param([string]$Prompt, [string]$Default)
    if ($NonInteractive) { return $Default }
    $shown = if ($Default -ne "") { "$Prompt [$Default]" } else { $Prompt }
    $val = Read-Host $shown
    if ([string]::IsNullOrWhiteSpace($val)) { return $Default }
    return $val.Trim()
}

function Read-YesNo {
    param([string]$Prompt, [bool]$Default = $true)
    if ($NonInteractive) { return $Default }
    $hint = if ($Default) { "[Y/n]" } else { "[y/N]" }
    $val = Read-Host "$Prompt $hint"
    if ([string]::IsNullOrWhiteSpace($val)) { return $Default }
    return ($val.Trim() -match "^(y|yes)$")
}

function Read-EventCode {
    <#
    .SYNOPSIS
    Ask for an FRC event code and refuse to store something that is not one.
    .DESCRIPTION
    Event codes are alphanumeric (TXHOU, TXMAN, TXCL2, CODE, cmptx). Anything else - "UNSET",
    "n/a", a sentence - ends up in cart-config.yaml and then in every bundle folder, so the
    bundle can no longer be matched back to the event's official results.
    #>
    param([string]$Prompt, [string]$Default = "TXHOU")
    if ($NonInteractive) { return $Default }
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        $value = Read-Default -Prompt $Prompt -Default $Default
        if ($value -match "^[A-Za-z0-9]{2,12}$") { return $value.ToUpperInvariant() }
        Write-Host ("  '{0}' is not a valid event code - use the letters/digits from the log filename," -f $value) -ForegroundColor Yellow
        Write-Host "  e.g. TXHOU, TXMAN, CODE (2-12 alphanumeric characters, no spaces)" -ForegroundColor Yellow
    }
    Write-Host ("  Falling back to '{0}'. Re-run the wizard to change it." -f $Default) -ForegroundColor Yellow
    return $Default
}

function Get-SavedGitHubToken {
    if (-not (Test-Path $TokenStorePath)) { return "" }
    try {
        $enc = (Get-Content -Path $TokenStorePath -Raw).Trim()
        if (-not $enc) { return "" }
        $sec = ConvertTo-SecureString $enc
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
        try {
            return [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
        }
        finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
    }
    catch {
        return ""
    }
}

function Save-ServiceGitHubToken {
    param([string]$PlainToken, [string]$TargetDataRoot)
    if (-not $PlainToken -or -not (Test-IsAdmin)) { return }
    try {
        if (-not (Test-Path $TargetDataRoot)) {
            New-Item -ItemType Directory -Path $TargetDataRoot -Force | Out-Null
        }
        $svcTokenPath = Join-Path $TargetDataRoot "github-token.txt"
        [System.IO.File]::WriteAllText($svcTokenPath, $PlainToken.Trim(), (New-Object System.Text.UTF8Encoding($false)))
        & icacls $svcTokenPath /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null
    }
    catch {}
}

function Save-GitHubToken {
    param([string]$PlainToken)
    if (-not $PlainToken) { return }
    if (-not (Test-Path $TokenStoreDir)) {
        New-Item -ItemType Directory -Path $TokenStoreDir -Force | Out-Null
    }
    $sec = ConvertTo-SecureString $PlainToken -AsPlainText -Force
    $enc = ConvertFrom-SecureString $sec
    Set-Content -Path $TokenStorePath -Value $enc -Encoding ASCII
    Save-ServiceGitHubToken -PlainToken $PlainToken -TargetDataRoot $DataRoot
    Write-Host "Saved encrypted GitHub token for future 1-click and in-app updates ($TokenStorePath)." -ForegroundColor DarkGray
}

function Get-GhCliToken {
    $ghCmd = Get-Command gh -ErrorAction SilentlyContinue
    if ($null -eq $ghCmd) { return "" }
    try {
        $tok = (& $ghCmd.Source auth token 2>$null)
        if ($LASTEXITCODE -eq 0 -and $tok) {
            return ($tok | Select-Object -First 1).ToString().Trim()
        }
    }
    catch {}
    return ""
}

function Get-GitHubHeaders {
    param([string]$Token = "")
    $h = @{
        "User-Agent" = "Team118-MARS-Installer"
        "Accept"     = "application/vnd.github+json"
    }
    if ($Token) {
        $h["Authorization"] = "Bearer $Token"
    }
    return $h
}

function Resolve-GitHubRelease {
    param(
        [string]$RepoSlug,
        [string]$RequestedVersion,
        [ref]$TokenRef
    )
    $apiUrl = if ($RequestedVersion -eq "latest" -or -not $RequestedVersion) {
        "https://api.github.com/repos/$RepoSlug/releases/latest"
    }
    else {
        $tag = if ($RequestedVersion.StartsWith("v")) { $RequestedVersion } else { "v$RequestedVersion" }
        "https://api.github.com/repos/$RepoSlug/releases/tags/$tag"
    }

    # Try current token (or anonymous first in case the repo is public)
    try {
        $headers = Get-GitHubHeaders -Token $TokenRef.Value
        return Invoke-RestMethod -Uri $apiUrl -Headers $headers -TimeoutSec 20
    }
    catch {
        $statusCode = 0
        if ($_.Exception.Response) {
            $statusCode = [int]$_.Exception.Response.StatusCode
        }
        if ($TokenRef.Value -and ($statusCode -eq 401 -or $statusCode -eq 403)) {
            Write-Warning "Existing GitHub token was rejected (HTTP $statusCode). Re-authenticating..."
            $TokenRef.Value = ""
        }
        elseif ($statusCode -ne 404 -and $statusCode -ne 401 -and $statusCode -ne 403) {
            if ($statusCode -eq 0) {
                throw @"
Cannot reach GitHub (network/DNS failure for api.github.com): $($_.Exception.Message)
  If this PC was just provisioned, its Pit/Cart LAN adapter may have been switched to static
  10.x.x.x with no gateway. Restore internet access with:
      netsh interface ipv4 set address name=`"<adapter name>`" source=dhcp
  Or install fully offline from a release zip:
      .\install.ps1 -Package .\team118-mars-<version>.zip
"@
            }
            throw "Failed to query GitHub Releases ($apiUrl): $($_.Exception.Message)"
        }
    }

    if ($NonInteractive) {
        throw "Repository '$RepoSlug' requires authentication or has no published release for '$RequestedVersion'. Supply -GitHubToken, set `$env:GITHUB_TOKEN, or run 'gh auth login'."
    }

    # Interactive authentication for private repositories
    Write-Host "`nGitHub repository '$RepoSlug' requires authentication (private repo)." -ForegroundColor Yellow
    $ghCmd = Get-Command gh -ErrorAction SilentlyContinue
    if ($null -ne $ghCmd) {
        Write-Host "  [1] Sign in with GitHub CLI (gh auth login) - opens browser"
        Write-Host "  [2] Paste a GitHub Personal Access Token (Fine-grained PAT: Contents Read-only)"
        $authChoice = Read-Default -Prompt "Choose authentication method" -Default "1"
        if ($authChoice -eq "1") {
            & $ghCmd.Source auth login --web --git-protocol https
            $newTok = Get-GhCliToken
            if ($newTok) {
                $TokenRef.Value = $newTok
            }
        }
    }

    if (-not $TokenRef.Value) {
        Write-Host "`nCreate a read-only Personal Access Token at: https://github.com/settings/personal-access-tokens/new" -ForegroundColor DarkGray
        Write-Host "  Repository access: $RepoSlug  |  Permissions: Contents -> Read-only" -ForegroundColor DarkGray
        $secInput = Read-Host "Enter GitHub Token (input hidden)" -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secInput)
        try {
            $TokenRef.Value = ([Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)).Trim()
        }
        finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
        if (-not $TokenRef.Value) {
            throw "No GitHub token provided."
        }
        if (Read-YesNo -Prompt "Save token encrypted on this PC (Windows DPAPI) for 1-click future updates?" -Default $true) {
            Save-GitHubToken -PlainToken $TokenRef.Value
        }
    }

    try {
        $headers = Get-GitHubHeaders -Token $TokenRef.Value
        return Invoke-RestMethod -Uri $apiUrl -Headers $headers -TimeoutSec 20
    }
    catch {
        throw "Could not fetch release '$RequestedVersion' from '$RepoSlug'. Verify the token has Contents:Read access and at least one release has been published. Error: $($_.Exception.Message)"
    }
}

function Invoke-GitHubAssetDownload {
    param(
        [Parameter(Mandatory = $true)]$Asset,
        [Parameter(Mandatory = $true)][string]$RepoSlug,
        [Parameter(Mandatory = $true)][string]$DestPath,
        [string]$Token = ""
    )
    $tmpPath = $DestPath + ".part"
    if (Test-Path $tmpPath) { Remove-Item -Path $tmpPath -Force }
    $parent = Split-Path -Parent $DestPath
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }

    $prevProgress = $ProgressPreference
    $ProgressPreference = "SilentlyContinue"
    try {
        if (-not $Token) {
            Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $tmpPath -UseBasicParsing -Headers @{ "User-Agent" = "Team118-Installer" }
        }
        else {
            # Private repo asset download: call GitHub API with AllowAutoRedirect=$false so we get the
            # pre-signed S3 Location URL without forwarding the GitHub Authorization header to S3.
            $apiAssetUrl = "https://api.github.com/repos/$RepoSlug/releases/assets/$($Asset.id)"
            $req = [System.Net.HttpWebRequest]::Create($apiAssetUrl)
            $req.Method = "GET"
            $req.Accept = "application/octet-stream"
            $req.UserAgent = "Team118-MARS-Installer"
            $req.Headers.Add("Authorization", "Bearer $Token")
            $req.AllowAutoRedirect = $false
            $req.Timeout = 30000

            $redirectUrl = ""
            $resp = $null
            try {
                $resp = $req.GetResponse()
                $code = [int]$resp.StatusCode
                if ($code -ge 300 -and $code -lt 400) {
                    $redirectUrl = $resp.Headers["Location"]
                }
                elseif ($code -eq 200) {
                    $inStream = $resp.GetResponseStream()
                    $outStream = [System.IO.File]::Create($tmpPath)
                    try { $inStream.CopyTo($outStream) } finally { $outStream.Close(); $inStream.Close() }
                }
            }
            catch [System.Net.WebException] {
                $errResp = $_.Exception.Response
                if ($null -ne $errResp) {
                    $code = [int]$errResp.StatusCode
                    if ($code -ge 300 -and $code -lt 400) {
                        $redirectUrl = $errResp.Headers["Location"]
                        $errResp.Close()
                    }
                    else {
                        throw "GitHub asset API returned HTTP ${code}: $($_.Exception.Message)"
                    }
                }
                else {
                    throw
                }
            }
            finally {
                if ($null -ne $resp) { $resp.Close() }
            }

            if ($redirectUrl) {
                $wc = New-Object System.Net.WebClient
                try {
                    $wc.DownloadFile($redirectUrl, $tmpPath)
                }
                finally {
                    $wc.Dispose()
                }
            }
        }
    }
    finally {
        $ProgressPreference = $prevProgress
    }

    if (-not (Test-Path $tmpPath) -or (Get-Item $tmpPath).Length -eq 0) {
        throw "Downloaded asset '$($Asset.name)' is empty or missing."
    }
    Move-Item -Path $tmpPath -Destination $DestPath -Force
}

function Test-AdapterHasDefaultRoute {
    param([string]$Name)
    $routes = @(Get-NetRoute -InterfaceAlias $Name -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue)
    return ($routes.Count -gt 0)
}

function Select-EthernetAdapter {
    param([string]$PurposeLabel, [string]$TargetIp)
    $adapters = @(Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -notmatch "Wi-Fi|Wireless|Bluetooth|Loopback|vEthernet" -and
        $_.InterfaceDescription -notmatch "Wi-Fi|Wireless|Bluetooth|Virtual|Hyper-V"
    })
    if ($adapters.Count -eq 0) {
        $adapters = @(Get-NetAdapter -ErrorAction SilentlyContinue)
    }
    if ($adapters.Count -eq 0) {
        Write-Host "No network adapters detected; skipping NIC setup." -ForegroundColor DarkGray
        return ""
    }

    Write-Host "`nSelect wired Ethernet adapter for $PurposeLabel ($TargetIp/24, no gateway):" -ForegroundColor Cyan
    Write-Host "  [0] Skip network configuration (no 10.TE.AM.x address - robot/Cart unreachable)"
    for ($i = 0; $i -lt $adapters.Count; $i++) {
        $a = $adapters[$i]
        $ips = @(Get-NetIPAddress -InterfaceAlias $a.Name -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object { $_.IPAddress })
        $ipLabel = if ($ips.Count -gt 0) { $ips -join ", " } else { "no IPv4" }
        $routeLabel = if (Test-AdapterHasDefaultRoute -Name $a.Name) { ", INTERNET" } else { "" }
        Write-Host ("  [{0}] {1}  ({2}, {3}, IP: {4}{5})" -f ($i + 1), $a.Name, $a.Status, $a.LinkSpeed, $ipLabel, $routeLabel)
    }
    $pick = Read-Default -Prompt "Adapter number" -Default "0"
    if ($pick -match "^\d+$") {
        $idx = [int]$pick
        if ($idx -ge 1 -and $idx -le $adapters.Count) {
            $chosen = $adapters[$idx - 1]
            # Windows allows several IPv4 addresses per adapter, and the wizard adds the
            # 10.TE.AM.x address as a *secondary* address so the DHCP gateway and DNS servers
            # stay. That assumption is verified after the change: newer Windows 11 builds drop
            # DHCP when a manual address is added, in which case deploy/lan-address.ps1 pins the
            # current LAN configuration as static (same IP, gateway, DNS) so the internet - and
            # the Google Drive uploads that depend on it - keep working.
            if (Test-AdapterHasDefaultRoute -Name $chosen.Name) {
                Write-Host ""
                Write-Host "  '$($chosen.Name)' currently carries this PC's default route (INTERNET)." -ForegroundColor Yellow
                Write-Host "  Recommended: keep its current settings and ADD $TargetIp/24 as a secondary" -ForegroundColor Yellow
                Write-Host "  address. The wizard verifies the internet afterwards and pins the current" -ForegroundColor Yellow
                Write-Host "  LAN address as static if Windows will not hold both - so uploads keep working." -ForegroundColor Yellow
                if (-not (Read-YesNo -Prompt "  Add $TargetIp/24 to '$($chosen.Name)' without losing internet?" -Default $true)) {
                    Write-Host "  Replacing the address instead would disconnect this PC from the internet." -ForegroundColor Yellow
                    Write-Host "  Undo later with: netsh interface ipv4 set address name=`"$($chosen.Name)`" source=dhcp" -ForegroundColor DarkGray
                    if (-not (Read-YesNo -Prompt "  REPLACE '$($chosen.Name)' IP settings with static $TargetIp/24 anyway?" -Default $false)) {
                        Write-Host "  Keeping current IP settings for '$($chosen.Name)'." -ForegroundColor DarkGray
                        return ""
                    }
                    $script:ReplaceAddress = $true
                }
            }
            return $chosen.Name
        }
    }
    return ""
}

function Get-ToolSearchDirs {
    # winget installs land in per-user or machine WinGet links dirs that are NOT on a service's
    # PATH, and LocalSystem (which runs the Pit/Cart service) cannot see a user's PATH at all.
    @(
        (Join-Path $InstallRoot "current\bin"),
        (Join-Path $DataRoot "bin"),
        (Join-Path $DataRoot "platform-tools"),
        "C:\ProgramData\Microsoft\WinGet\Links",
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"),
        (Join-Path $env:ProgramFiles "WinGet\Links")
    ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -Unique
}

function Resolve-ToolExe {
    param([string]$ExeName)
    $fileName = if ($ExeName -match "\.exe$") { $ExeName } else { "$ExeName.exe" }
    foreach ($dir in (Get-ToolSearchDirs)) {
        $candidate = Join-Path $dir $fileName
        if (Test-Path $candidate) {
            if ($fileName -ieq "adb.exe" -and -not (Test-Path (Join-Path $dir "AdbWinApi.dll"))) {
                continue
            }
            return $candidate
        }
    }
    $cmd = Get-Command $ExeName -ErrorAction SilentlyContinue
    if ($cmd) {
        if ($fileName -ieq "adb.exe" -and -not (Test-Path (Join-Path (Split-Path -Parent $cmd.Source) "AdbWinApi.dll"))) {
            return ""
        }
        return $cmd.Source
    }
    return ""
}

function Install-PlatformTools {
    param([string]$DestRoot)
    # adb connects to the Android media tablet over USB (video/mp4 offload). It is not a
    # single binary: adb.exe loads AdbWinApi.dll + AdbWinUsbApi.dll from its own directory,
    # so it is installed as a whole folder rather than via a WinGet "Links" shim (whose
    # directory only holds the adb.exe link).
    $target = Join-Path $DestRoot "platform-tools"
    $existing = Resolve-ToolExe -ExeName "adb"
    if ($existing) {
        $existingDir = Split-Path -Parent $existing
        if (Test-Path (Join-Path $existingDir "AdbWinApi.dll")) {
            Write-Host "  [OK] adb already installed -> $existing" -ForegroundColor Green
            return $existingDir
        }
    }
    if (Test-Path (Join-Path $target "adb.exe")) { return $target }
    if (-not (Read-YesNo -Prompt "  adb (Android media tablet USB offload) is not installed. Download Android platform-tools (~15 MB)?" -Default $true)) {
        return ""
    }
    $zip = Join-Path ([IO.Path]::GetTempPath()) "platform-tools-latest-windows.zip"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Write-Host "  Downloading Android platform-tools..." -ForegroundColor Cyan
        $prevProgress = $ProgressPreference
        $ProgressPreference = "SilentlyContinue"
        try {
            Invoke-WebRequest -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $zip -UseBasicParsing
        }
        finally { $ProgressPreference = $prevProgress }
        if (-not (Test-Path $DestRoot)) { New-Item -ItemType Directory -Path $DestRoot -Force | Out-Null }
        Expand-Archive -Path $zip -DestinationPath $DestRoot -Force
        Remove-Item $zip -Force -ErrorAction SilentlyContinue
        if (Test-Path (Join-Path $target "adb.exe")) {
            Write-Host "  [OK] adb installed -> $(Join-Path $target 'adb.exe')" -ForegroundColor Green
            return $target
        }
        Write-Warning "  platform-tools archive did not contain platform-tools\adb.exe"
        return ""
    }
    catch {
        Write-Warning "  Could not install Android platform-tools: $($_.Exception.Message)"
        Write-Host "  Manual: download platform-tools-latest-windows.zip from https://dl.google.com/android/repository/ and extract it to $DestRoot" -ForegroundColor DarkGray
        return ""
    }
}

function Install-RcloneTool {
    param([string]$DestRoot = "C:\ProgramData\Team118")
    $existing = Resolve-ToolExe -ExeName "rclone"
    if ($existing) {
        Write-Host "  [OK] rclone already installed -> $existing" -ForegroundColor Green
        return $existing
    }
    $binDir = Join-Path $DestRoot "bin"
    $target = Join-Path $binDir "rclone.exe"
    if (Test-Path $target) {
        Write-Host "  [OK] rclone already installed -> $target" -ForegroundColor Green
        return $target
    }
    if (-not (Read-YesNo -Prompt "  rclone (Google Shared Drive uploads) is not installed. Download rclone (~20 MB) to $binDir?" -Default $true)) {
        return ""
    }
    $zip = Join-Path ([IO.Path]::GetTempPath()) "rclone-current-windows-amd64.zip"
    $extractDir = Join-Path ([IO.Path]::GetTempPath()) ("rclone-extract-" + [Guid]::NewGuid().ToString("N"))
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Write-Host "  Downloading rclone..." -ForegroundColor Cyan
        $prevProgress = $ProgressPreference
        $ProgressPreference = "SilentlyContinue"
        try {
            Invoke-WebRequest -Uri "https://downloads.rclone.org/rclone-current-windows-amd64.zip" -OutFile $zip -UseBasicParsing
        }
        finally { $ProgressPreference = $prevProgress }
        New-Item -ItemType Directory -Path $extractDir -Force | Out-Null
        Expand-Archive -Path $zip -DestinationPath $extractDir -Force
        $foundExe = Get-ChildItem -Path $extractDir -Filter "rclone.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $foundExe) {
            if (-not (Test-Path $binDir)) { New-Item -ItemType Directory -Path $binDir -Force | Out-Null }
            Copy-Item -Path $foundExe.FullName -Destination $target -Force
        }
        Remove-Item $zip -Force -ErrorAction SilentlyContinue
        Remove-Item $extractDir -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path $target) {
            Write-Host "  [OK] rclone installed -> $target" -ForegroundColor Green
            return $target
        }
        Write-Warning "  rclone archive did not contain rclone.exe"
    }
    catch {
        Remove-Item $zip -Force -ErrorAction SilentlyContinue
        Remove-Item $extractDir -Recurse -Force -ErrorAction SilentlyContinue
        Write-Warning "  Direct rclone download failed: $($_.Exception.Message). Falling back to winget..."
    }
    return (Try-InstallWingetTool -ExeName "rclone" -WingetId "Rclone.Rclone" -FriendlyName "rclone" `
        -ManualHint "download from https://rclone.org/downloads/ and copy rclone.exe to C:\ProgramData\Team118\bin")
}

function Try-InstallWingetTool {
    param([string]$ExeName, [string]$WingetId, [string]$FriendlyName, [string]$ManualHint = "")
    $existing = Resolve-ToolExe -ExeName $ExeName
    if ($existing) {
        Write-Host "  [OK] $FriendlyName already installed -> $existing" -ForegroundColor Green
        return $existing
    }
    $wg = Get-Command winget -ErrorAction SilentlyContinue
    if ($null -eq $wg) {
        Write-Warning "  [MISSING] $FriendlyName not found and winget is unavailable."
        if ($ManualHint) { Write-Host "  Manual install: $ManualHint" -ForegroundColor DarkGray }
        return ""
    }
    if (-not (Read-YesNo -Prompt "  $FriendlyName ($ExeName) is not installed. Install now via winget?" -Default $true)) {
        return ""
    }
    Write-Host "  Installing $FriendlyName via winget..." -ForegroundColor Cyan
    $installArgs = @("install", "--id", $WingetId, "--exact", "--accept-source-agreements", "--accept-package-agreements", "--silent")
    $code = 1
    if ($IsAdmin) {
        # winget refuses to write a user-scope package from an elevated shell
        # ("not permitted from an administrator context"); ask for machine scope so the
        # LocalSystem service can see the tool too, then fall back to the default scope.
        & $wg.Source @installArgs --scope machine
        $code = $LASTEXITCODE
        if ($code -ne 0) {
            Write-Host "  Machine-scope install failed (exit $code); retrying with the package default scope..." -ForegroundColor DarkGray
            & $wg.Source @installArgs
            $code = $LASTEXITCODE
        }
    }
    else {
        & $wg.Source @installArgs
        $code = $LASTEXITCODE
    }
    # A freshly installed tool is not on this process's PATH (the env block was captured at
    # startup), so locate it explicitly instead of trusting Get-Command.
    $resolved = Resolve-ToolExe -ExeName $ExeName
    if ($resolved) {
        Write-Host "  [OK] $FriendlyName installed -> $resolved" -ForegroundColor Green
        return $resolved
    }
    Write-Warning "  winget install for $FriendlyName returned exit code $code and the tool is still not findable."
    if ($ManualHint) { Write-Host "  Manual install: $ManualHint" -ForegroundColor DarkGray }
    return ""
}

function Find-AdvantageScopeLocal {
    $candidates = @()
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\AdvantageScope\AdvantageScope.exe")
    }
    if ($env:ProgramFiles) {
        $candidates += (Join-Path $env:ProgramFiles "AdvantageScope\AdvantageScope.exe")
    }
    if (${env:ProgramFiles(x86)}) {
        $candidates += (Join-Path ${env:ProgramFiles(x86)} "AdvantageScope\AdvantageScope.exe")
    }
    $wpilibRoot = "C:\Users\Public\wpilib"
    if (Test-Path $wpilibRoot) {
        $yearDirs = Get-ChildItem -Path $wpilibRoot -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
        foreach ($yd in $yearDirs) {
            $candidates += (Join-Path $yd.FullName "AdvantageScope\AdvantageScope.exe")
        }
    }
    if (Test-Path "C:\Users") {
        $skip = @("Public", "Default", "Default User", "All Users")
        $userDirs = Get-ChildItem -Path "C:\Users" -Directory -ErrorAction SilentlyContinue | Where-Object { $skip -notcontains $_.Name }
        foreach ($ud in $userDirs) {
            $candidates += (Join-Path $ud.FullName "AppData\Local\Programs\AdvantageScope\AdvantageScope.exe")
            $candidates += (Join-Path $ud.FullName "AppData\Local\AdvantageScope\AdvantageScope.exe")
        }
    }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) { return $c }
    }
    return ""
}

function Start-And-WaitService {
    param([string]$ServiceName, [int]$Port)
    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        Write-Host "Starting Windows service $ServiceName..." -ForegroundColor Cyan
        if ($svc.Status -ne "Running") {
            Start-Service -Name $ServiceName
        }
    }
    else {
        $task = Get-ScheduledTask -TaskName $ServiceName -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            Write-Host "Starting Scheduled Task $ServiceName..." -ForegroundColor Cyan
            Start-ScheduledTask -TaskName $ServiceName
        }
    }

    if ($Port -le 0) {
        $deadline = (Get-Date).AddSeconds(15)
        Write-Host "Waiting for service $ServiceName to stay running..." -NoNewline
        while ((Get-Date) -lt $deadline) {
            $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
            $task = if ($null -eq $svc) { Get-ScheduledTask -TaskName $ServiceName -ErrorAction SilentlyContinue } else { $null }
            $isRunning = ($null -ne $svc -and $svc.Status -eq "Running") -or ($null -ne $task -and $task.State -eq "Running")
            if ($isRunning) {
                Start-Sleep -Seconds 2
                $svcCheck = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
                $taskCheck = if ($null -eq $svcCheck) { Get-ScheduledTask -TaskName $ServiceName -ErrorAction SilentlyContinue } else { $null }
                $stillRunning = ($null -ne $svcCheck -and $svcCheck.Status -eq "Running") -or ($null -ne $taskCheck -and $taskCheck.State -eq "Running")
                if ($stillRunning) {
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

    $url = "http://127.0.0.1:$Port/api/health"
    $deadline = (Get-Date).AddSeconds(25)
    Write-Host "Waiting for service at $url..." -NoNewline
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            if ($r.StatusCode -eq 200) {
                Write-Host " ready!" -ForegroundColor Green
                return $true
            }
        }
        catch {}
        Write-Host "." -NoNewline
        Start-Sleep -Seconds 1
    }
    Write-Host " still starting." -ForegroundColor Yellow
    return $false
}

function Format-Win32Arg {
    param([string]$Value)
    if ($null -eq $Value) { return '""' }
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return "`"$escaped`""
}

# ==============================================================================
# MAIN WIZARD FLOW
# ==============================================================================
Write-Banner

if ($PairingToken -and ($PairingToken -match '[\x00-\x1f\x7f]')) {
    throw "PairingToken contains invalid control characters."
}

$IsAdmin = Test-IsAdmin
if ($IsAdmin) {
    Write-Host "Privileges : Administrator (full Windows Service, NIC, Firewall & Power setup enabled)" -ForegroundColor Green
}
else {
    Write-Host "Privileges : Standard User (Login Scheduled Task + Shortcuts; NIC/Firewall/WinSW require Admin)" -ForegroundColor Yellow
    $scriptPath = $MyInvocation.MyCommand.Path
    if (-not $NonInteractive -and $scriptPath -and (Test-Path $scriptPath)) {
        if (Read-YesNo -Prompt "Re-launch this wizard as Administrator for full production setup (recommended)?" -Default $true) {
            $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$scriptPath`"")
            if ($PSBoundParameters.ContainsKey("Repo") -and $Repo) { $argList += @("-Repo", "`"$Repo`"") }
            if ($Version -and $Version -ne "latest") { $argList += @("-Version", "`"$Version`"") }
            if ($Role) { $argList += @("-Role", $Role) }
            if ($PSBoundParameters.ContainsKey("InstallRoot") -and $InstallRoot) { $argList += @("-InstallRoot", "`"$InstallRoot`"") }
            if ($PSBoundParameters.ContainsKey("DataRoot") -and $DataRoot) { $argList += @("-DataRoot", "`"$DataRoot`"") }
            if ($PSBoundParameters.ContainsKey("ArchiveRoot") -and $ArchiveRoot) { $argList += @("-ArchiveRoot", "`"$ArchiveRoot`"") }
            if ($Package) { $argList += @("-Package", "`"$Package`"") }
            if ($GitHubToken) { $argList += @("-GitHubToken", (Format-Win32Arg $GitHubToken)) }
            if ($PairingToken) { $argList += @("-PairingToken", (Format-Win32Arg $PairingToken)) }
            if ($UpdateOnly) { $argList += "-UpdateOnly" }
            if ($NonInteractive) { $argList += "-NonInteractive" }
            if ($ForceConfig) { $argList += "-ForceConfig" }
            if ($SkipShortcuts) { $argList += "-SkipShortcuts" }
            if ($EnableBootKiosk) { $argList += "-EnableBootKiosk" }
            if ($ProgressFile) { $argList += @("-ProgressFile", "`"$ProgressFile`"") }
            if ($ConfigOverridesJson) { $argList += @("-ConfigOverridesJson", "`"$ConfigOverridesJson`"") }
            if ($ReplaceAddress) { $argList += "-ReplaceAddress" }
            try {
                $elevProc = Start-Process -FilePath "powershell.exe" -ArgumentList ($argList -join " ") -Verb RunAs -Wait -PassThru
            }
            catch {
                Write-Host "Administrator elevation was cancelled or failed: $($_.Exception.Message)" -ForegroundColor Yellow
                exit 1
            }
            if ($null -eq $elevProc) {
                Write-Host "Administrator elevation did not return a process handle." -ForegroundColor Yellow
                exit 1
            }
            exit $elevProc.ExitCode
        }
    }
}

# Check existing installation
$ExistingMeta = $null
$CurrentManifest = $null
$CurrentManifestPath = Join-Path (Join-Path $InstallRoot "current") "release-manifest.json"
if (Test-Path $MetaFile) {
    try { $ExistingMeta = Get-Content -Path $MetaFile -Raw | ConvertFrom-Json } catch {}
}
if (Test-Path $CurrentManifestPath) {
    try { $CurrentManifest = Get-Content -Path $CurrentManifestPath -Raw | ConvertFrom-Json } catch {}
}

$Mode = "Install"
if ($UpdateOnly) {
    $Mode = "Update"
    if (-not $Role -and $ExistingMeta -and $ExistingMeta.role) {
        $Role = $ExistingMeta.role
    }
    if (-not $Role) {
        $fbRole = Get-InstalledRoleFallback
        if ($fbRole -ne "Unknown") { $Role = $fbRole }
    }
    if (-not $PSBoundParameters.ContainsKey("Repo") -and $ExistingMeta -and $ExistingMeta.repo) {
        $Repo = $ExistingMeta.repo
    }
    if (-not $PSBoundParameters.ContainsKey("ArchiveRoot") -and $ExistingMeta -and $ExistingMeta.archive_root) {
        $ArchiveRoot = $ExistingMeta.archive_root
    }
}
elseif ($null -ne $CurrentManifest -and -not $NonInteractive) {
    $curRole = if ($ExistingMeta -and $ExistingMeta.role) { $ExistingMeta.role } else { Get-InstalledRoleFallback }
    Write-Host "`nExisting installation detected:" -ForegroundColor Cyan
    Write-Host "  Version : v$($CurrentManifest.version) (git $($CurrentManifest.git_commit))"
    Write-Host "  Role    : $curRole"
    Write-Host "  Path    : $InstallRoot"
    Write-Host ""
    Write-Host "What would you like to do?"
    Write-Host "  [1] Update to latest release (keep existing settings & data)"
    Write-Host "  [2] Reconfigure settings & update"
    Write-Host "  [3] Rollback to previous version"
    Write-Host "  [4] Uninstall Team 118 MARS"
    $actionChoice = Read-Default -Prompt "Choose action" -Default "1"
    switch ($actionChoice) {
        "1" {
            $Mode = "Update"
            if (-not $Role -and $curRole -in @("Pit", "Cart", "Debrief", "FieldRecorder", "DriverStation")) { $Role = $curRole }
            if (-not $PSBoundParameters.ContainsKey("Repo") -and $ExistingMeta -and $ExistingMeta.repo) { $Repo = $ExistingMeta.repo }
            if (-not $PSBoundParameters.ContainsKey("ArchiveRoot") -and $ExistingMeta -and $ExistingMeta.archive_root) { $ArchiveRoot = $ExistingMeta.archive_root }
        }
        "2" {
            $Mode = "Reconfigure"
            $ForceConfig = $true
            if (-not $Role -and $curRole -in @("Pit", "Cart", "Debrief", "FieldRecorder", "DriverStation")) { $Role = $curRole }
            if (-not $PSBoundParameters.ContainsKey("Repo") -and $ExistingMeta -and $ExistingMeta.repo) { $Repo = $ExistingMeta.repo }
        }
        "3" {
            $rbRole = if ($Role) { $Role } elseif ($curRole -in @("Pit", "Cart", "Debrief", "FieldRecorder", "DriverStation")) { $curRole } else { "Pit" }
            $deployScript = Join-Path (Join-Path $InstallRoot "current") "deploy\deploy.ps1"
            & powershell -NoProfile -ExecutionPolicy Bypass -File $deployScript -Role $rbRole -Rollback -InstallRoot $InstallRoot -DataRoot $DataRoot
            exit $LASTEXITCODE
        }
        "4" {
            $uninstallScript = Join-Path (Join-Path $InstallRoot "current") "deploy\uninstall.ps1"
            & powershell -NoProfile -ExecutionPolicy Bypass -File $uninstallScript -InstallRoot $InstallRoot -DataRoot $DataRoot
            exit $LASTEXITCODE
        }
        default { $Mode = "Update" }
    }
}

# Step 1: Role Selection
if (-not $Role) {
    if ($NonInteractive) {
        $Role = "Pit"
    }
    else {
        Write-Host "`nStep 1: Select Machine Role" -ForegroundColor Cyan
        Write-Host "  [1] Pit Station    - Pit computer (AdvantageScope, Cart/Shuttle sync, Google Drive upload)"
        Write-Host "  [2] Cart Hub       - Robot Cart PC (roboRIO/Limelight/Video offload, Shuttle SSD, Kiosk)"
        Write-Host "  [3] Debrief Laptop - Flight crew laptop (ThinkPad X12 headless sync + touch Video Browser)"
        Write-Host "  [4] Field Recorder - GoPro HDMI capture rig (loopback recorder + Cart Hub LAN push)"
        Write-Host "  [5] Driver Station - Outbound-only DS log pusher (zero NIC changes, Emergency Stop shortcut)"
        $roleChoice = Read-Default -Prompt "Select role" -Default "1"
        $Role = switch ($roleChoice) {
            "2" { "Cart" }
            "3" { "Debrief" }
            "4" { "FieldRecorder" }
            "5" { "DriverStation" }
            default { "Pit" }
        }
    }
}
if ((-not $PSBoundParameters.ContainsKey("ArchiveRoot")) -and ($ArchiveRoot -eq "C:\FRC_MatchData")) {
    if ($Role -eq "Debrief") {
        $ArchiveRoot = "C:\FRC_DebriefData"
    }
    elseif ($Role -eq "FieldRecorder") {
        $ArchiveRoot = "C:\FRC_FieldFootage"
    }
}
Write-Host "`nSelected Role : $Role" -ForegroundColor Green

# Step 2: Acquire Release Package (GitHub Releases or local -Package)
$TempWorkDir = Join-Path ([IO.Path]::GetTempPath()) ("team118_setup_" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $TempWorkDir -Force | Out-Null

try {
    $ResolvedPackage = ""
    $ResolvedVersion = "local"

    if ($Package) {
        if (-not (Test-Path $Package)) { throw "Specified -Package '$Package' does not exist." }
        $ResolvedPackage = (Resolve-Path $Package).Path
        Write-Host "`nUsing local release package: $ResolvedPackage" -ForegroundColor Cyan
    }
    else {
        Write-Host "`nStep 2: Checking GitHub Releases ($Repo)..." -ForegroundColor Cyan

        # Use explicit/env token only when provided; public lukalyc/mars needs no token at all
        $tok = $GitHubToken
        if (-not $tok -and $env:GITHUB_TOKEN) { $tok = $env:GITHUB_TOKEN }
        if (-not $tok -and $env:GH_TOKEN) { $tok = $env:GH_TOKEN }

        $release = Resolve-GitHubRelease -RepoSlug $Repo -RequestedVersion $Version -TokenRef ([ref]$tok)
        $ResolvedVersion = $release.tag_name
        $pubDate = if ($release.published_at) { ([DateTime]$release.published_at).ToLocalTime().ToString("yyyy-MM-dd HH:mm") } else { "unknown" }
        Write-Host "  Release : $($release.tag_name)  ($($release.name))" -ForegroundColor Green
        Write-Host "  Date    : $pubDate"

        if ($CurrentManifest -and ($CurrentManifest.version -eq ($ResolvedVersion -replace "^v", "")) -and $Mode -eq "Update" -and -not $NonInteractive) {
            if (-not (Read-YesNo -Prompt "You already have v$($CurrentManifest.version) installed. Reinstall anyway?" -Default $false)) {
                Write-Host "Already up to date!" -ForegroundColor Green
                exit 0
            }
        }

        $zipAsset = $release.assets | Where-Object { $_.name -like "team118-mars-*.zip" } | Select-Object -First 1
        if ($null -eq $zipAsset) {
            $zipAsset = $release.assets | Where-Object { $_.name -like "*.zip" } | Select-Object -First 1
        }
        if ($null -eq $zipAsset) {
            throw "Release '$($release.tag_name)' does not contain a release .zip asset."
        }
        $shaAsset = $release.assets | Where-Object { $_.name -eq ($zipAsset.name + ".sha256") } | Select-Object -First 1
        if ($null -eq $shaAsset) {
            throw "Release '$($release.tag_name)' is missing required $($zipAsset.name).sha256 asset."
        }
        $sigAsset = $release.assets | Where-Object { $_.name -eq ($zipAsset.name + ".sig") } | Select-Object -First 1
        if ($null -eq $sigAsset) {
            throw "Release '$($release.tag_name)' is missing required $($zipAsset.name).sig asset."
        }

        $dlZip = Join-Path $TempWorkDir $zipAsset.name
        $sizeMb = [math]::Round($zipAsset.size / 1MB, 1)
        Write-Host "  Downloading $($zipAsset.name) ($sizeMb MB)..." -ForegroundColor Cyan
        Invoke-GitHubAssetDownload -Asset $zipAsset -RepoSlug $Repo -DestPath $dlZip -Token $tok

        $dlSha = $dlZip + ".sha256"
        Invoke-GitHubAssetDownload -Asset $shaAsset -RepoSlug $Repo -DestPath $dlSha -Token $tok
        $expected = ((Get-Content -Path $dlSha -Raw).Trim() -split "\s+")[0].ToLowerInvariant()
        $actual = (Get-FileHash -Path $dlZip -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($expected -ne $actual) {
            throw "SHA-256 checksum mismatch for $($zipAsset.name)! Expected $expected, got $actual."
        }
        Write-Host "  SHA-256 verified ($actual)." -ForegroundColor Green

        $dlSig = $dlZip + ".sig"
        Invoke-GitHubAssetDownload -Asset $sigAsset -RepoSlug $Repo -DestPath $dlSig -Token $tok
        $sigText = (Get-Content -Path $dlSig -Raw).Trim()
        try {
            $sigBytes = [Convert]::FromBase64String($sigText)
        }
        catch {
            throw "Invalid Ed25519 signature encoding in $($sigAsset.name)."
        }
        if ($sigBytes.Length -ne 64) {
            throw "Invalid Ed25519 signature length in $($sigAsset.name) ($($sigBytes.Length) bytes; expected 64)."
        }
        $existingVenvPy = Join-Path (Join-Path $InstallRoot "current") "venv\Scripts\python.exe"
        if (Test-Path $existingVenvPy) {
            & $existingVenvPy -c "import sys; from frc_match_core.updater import require_valid_release_signature; require_valid_release_signature(sys.argv[1], sys.argv[2], sys.argv[3])" $ResolvedVersion $actual $sigText
            if ($LASTEXITCODE -ne 0) {
                throw "Ed25519 release signature verification failed for $($zipAsset.name) ($ResolvedVersion)."
            }
            Write-Host "  Ed25519 release signature verified." -ForegroundColor Green
        }
        else {
            Write-Host "  Ed25519 signature asset present ($($sigAsset.name), 64 bytes)." -ForegroundColor Green
        }
        $ResolvedPackage = $dlZip
    }

    # Extract deploy scripts (and release-manifest.json) from zip so we always run the version matching this release
    $BootstrapDir = Join-Path $TempWorkDir "bootstrap"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zipArchive = [System.IO.Compression.ZipFile]::OpenRead($ResolvedPackage)
    try {
        foreach ($entry in $zipArchive.Entries) {
            # Zip entry names may use either separator: the ZIP spec (and .NET Core's
            # CreateFromDirectory) use "/", while .NET Framework on Windows writes "\".
            # Normalize so both layouts bootstrap correctly.
            $entryName = $entry.FullName.Replace([char]92, [char]47)
            # Skip directory entries and any entry that would escape the temp bootstrap dir.
            if (($entryName -like "deploy/*" -or $entryName -eq "release-manifest.json") -and -not $entryName.EndsWith("/") -and $entryName -notmatch '(^|/)\.\.(/|$)') {
                $targetPath = Join-Path $BootstrapDir ($entryName.Replace([char]47, [char]92))
                $targetParent = Split-Path -Parent $targetPath
                if (-not (Test-Path $targetParent)) { New-Item -ItemType Directory -Path $targetParent -Force | Out-Null }
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $targetPath, $true)
            }
        }
    }
    finally {
        $zipArchive.Dispose()
    }

    if ($Package -and ($ResolvedVersion -eq "local")) {
        $pkgManifestPath = Join-Path $BootstrapDir "release-manifest.json"
        if (Test-Path $pkgManifestPath) {
            try {
                $pkgManifest = Get-Content -Path $pkgManifestPath -Raw | ConvertFrom-Json
                if ($pkgManifest.version) {
                    $ResolvedVersion = "v" + ([string]$pkgManifest.version -replace "^v", "")
                }
            }
            catch {}
        }
    }

    $DeployScript = Join-Path $BootstrapDir "deploy\deploy.ps1"
    if (-not (Test-Path $DeployScript)) {
        throw "Release archive is missing deploy/deploy.ps1."
    }

    # Fast path: Update-Only preserves existing config, applies tool/config migrations &
    # WinSW refresh, leaves the running service alive until deploy.ps1 swaps current\,
    # and auto-rolls back if provisioning, service startup, or health verification fails.
    if ($Mode -eq "Update" -and (Test-Path (Join-Path $InstallRoot "current"))) {
        $ServiceName = switch ($Role) {
            "Cart" { "Team118-CartHub" }
            "Debrief" { "Team118-DebriefAgent" }
            "FieldRecorder" { "Team118-FieldRecorder" }
            "DriverStation" { "Team118-DsCompanion" }
            default { "Team118-PitAgent" }
        }
        $ServicePort = switch ($Role) {
            "Cart" { 8080 }
            "Debrief" { 8095 }
            "FieldRecorder" { 1185 }
            "DriverStation" { 0 }
            default { 8090 }
        }

        Write-Host "`nStep 3: Applying atomic update for $Role..." -ForegroundColor Cyan
        $deployArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $DeployScript, "-Role", $Role, "-Package", $ResolvedPackage, "-InstallRoot", $InstallRoot, "-DataRoot", $DataRoot, "-NoStart")
        if ($ProgressFile) { $deployArgs += @("-ProgressFile", $ProgressFile) }
        & powershell @deployArgs
        if ($LASTEXITCODE -ne 0) {
            Write-OtaProgress -Stage "error" -Detail "Deployment failed (exit $LASTEXITCODE)" -ErrorText "Deployment failed (exit $LASTEXITCODE)."
            throw "Update failed (exit $LASTEXITCODE)."
        }

        Write-OtaProgress -Stage "configuring" -Percent 86 -Detail "Applying config migrations..."
        $provScript = switch ($Role) {
            "Cart" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-cart-win11.ps1" }
            "Debrief" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-debrief-win11.ps1" }
            "FieldRecorder" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-field-recorder-win11.ps1" }
            "DriverStation" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-driver-station-win11.ps1" }
            default { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-pit-win11.ps1" }
        }

        $previousFile = Join-Path $InstallRoot "previous.txt"
        try {
            if (Test-Path $provScript) {
                $provArgs = @{
                    InstallRoot = $InstallRoot
                    DataRoot    = $DataRoot
                    SkipPower   = $true
                }
                if ($ConfigOverridesJson -and (Test-Path $ConfigOverridesJson)) {
                    $provArgs["ConfigOverridesJson"] = $ConfigOverridesJson
                }
                if ($PairingToken) {
                    $provArgs["PairingToken"] = $PairingToken
                }
                if ($Role -eq "Pit") {
                    $provArgs["SkipFirewall"] = $true
                    $provArgs["SkipSsh"] = $true
                    $provArgs["ArchiveRoot"] = $ArchiveRoot
                    if ($SkipShortcuts -or $NonInteractive) {
                        $provArgs["CreateDesktopShortcuts"] = $false
                        $provArgs["CreateStartMenuShortcuts"] = $false
                    }
                    if ($NonInteractive) { $provArgs["SkipDashboardAutoLaunch"] = $true }
                    $detectedAscope = Find-AdvantageScopeLocal
                    if ($detectedAscope) { $provArgs["AdvantageScopeExe"] = $detectedAscope }
                }
                elseif ($Role -eq "Debrief") {
                    $provArgs["ArchiveRoot"] = $ArchiveRoot
                    if ($SkipShortcuts -or $NonInteractive) {
                        $provArgs["CreateDesktopShortcuts"] = $false
                        $provArgs["CreateStartMenuShortcuts"] = $false
                    }
                }
                elseif ($Role -eq "FieldRecorder") {
                    $provArgs["ArchiveRoot"] = $ArchiveRoot
                    if ($SkipShortcuts -or $NonInteractive) {
                        $provArgs["CreateDesktopShortcuts"] = $false
                        $provArgs["CreateStartMenuShortcuts"] = $false
                    }
                }
                elseif ($Role -eq "DriverStation") {
                    $provArgs["KeepExistingConfig"] = $true
                    if ($SkipShortcuts -or $NonInteractive) {
                        $provArgs["CreateDesktopShortcuts"] = $false
                        $provArgs["CreateStartMenuShortcuts"] = $false
                    }
                }
                else {
                    $provArgs["SkipFirewall"] = $true
                    $provArgs["SkipSsh"] = $true
                    $provArgs["SkipWirelessDisable"] = $true
                    $provArgs["SkipKiosk"] = $true
                    if ($SkipShortcuts -or $NonInteractive) {
                        $provArgs["CreateDesktopShortcuts"] = $false
                        $provArgs["CreateStartMenuShortcuts"] = $false
                    }
                }
                & $provScript @provArgs
            }

            Write-OtaProgress -Stage "restarting" -Percent 92 -Detail "Starting $ServiceName and verifying health..."
            $startedOk = Start-And-WaitService -ServiceName $ServiceName -Port $ServicePort
            if (-not $startedOk) {
                if ($ServicePort -le 0) {
                    throw "$ServiceName failed to stay running after update."
                }
                throw "$ServiceName failed health check at http://127.0.0.1:$ServicePort/api/health after update."
            }
            $verifyScript = Join-Path (Join-Path $InstallRoot "current") "deploy\verify-node.ps1"
            if (Test-Path $verifyScript) {
                & powershell -NoProfile -ExecutionPolicy Bypass -File $verifyScript -Role $Role -Port $ServicePort -InstallRoot $InstallRoot -DataRoot $DataRoot -ArchiveRoot $ArchiveRoot
                if ($LASTEXITCODE -ne 0) {
                    throw "Post-update verification failed (exit $LASTEXITCODE)."
                }
            }

            Write-InstallMeta -Version $ResolvedVersion
            Write-OtaProgress -Stage "complete" -Percent 100 -Detail "Update to $ResolvedVersion complete" -Completed $true

            Write-Host "`nUpdate to $ResolvedVersion complete!" -ForegroundColor Green
            if ($Role -in @("Debrief", "FieldRecorder", "DriverStation")) {
                Write-Host ""
                Write-Host "  COMPETITION REMINDER: Turn Airplane Mode ON (Wi-Fi & Bluetooth OFF)" -ForegroundColor Yellow
                Write-Host "  before returning this $Role laptop to the field or pit." -ForegroundColor Yellow
            }
            exit 0
        }
        catch {
            $errMsg = $_.Exception.Message
            Write-Warning "Update failed after staging: $errMsg"
            Write-OtaProgress -Stage "rolling_back" -Percent 95 -Detail "Rolling back $ServiceName after failure..." -ErrorText $errMsg
            if (Test-Path $previousFile) {
                try {
                    & powershell -NoProfile -ExecutionPolicy Bypass -File $DeployScript -Role $Role -Rollback -InstallRoot $InstallRoot -DataRoot $DataRoot
                    if ($LASTEXITCODE -ne 0) {
                        Write-Warning "Automatic rollback exited with code $LASTEXITCODE."
                    }
                }
                catch {
                    Write-Warning "Automatic rollback failed: $($_.Exception.Message)"
                }
            }
            else {
                try { Start-And-WaitService -ServiceName $ServiceName -Port $ServicePort | Out-Null } catch {}
            }
            Write-OtaProgress -Stage "error" -Detail "Update failed and rolled back: $errMsg" -ErrorText $errMsg
            throw
        }
    }

    # Step 3: Stage release & build isolated venv (before tool checks so bundled current\bin\ exists,
    # and with -NoStart so config/service exist before boot!)
    Write-Host "`nStep 3: Installing release package into $InstallRoot..." -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File $DeployScript -Role $Role -Package $ResolvedPackage -InstallRoot $InstallRoot -DataRoot $DataRoot -NoStart
    if ($LASTEXITCODE -ne 0) { throw "Release extraction/install failed (exit $LASTEXITCODE)." }

    # Save installation metadata for future 1-click updates (before provisioning, so a failed
    # optional provisioning step can never leave the role unknown on the next run)
    Write-InstallMeta -Version $ResolvedVersion

    # Step 4: Interactive Configuration Wizard
    # Decide keep-vs-overwrite BEFORE asking, so nobody answers a page of questions that are
    # then discarded. This matters most for a fresh install after uninstall.ps1, which
    # deliberately leaves the config behind.
    $ExistingConfigPath = Join-Path $DataRoot $(switch ($Role) {
        "Cart" { "cart-config.yaml" }
        "Debrief" { "debrief-config.yaml" }
        "FieldRecorder" { "field-recorder-config.json" }
        "DriverStation" { "ds-config.yaml" }
        default { "pit-config.yaml" }
    })
    if ((Test-Path $ExistingConfigPath) -and -not $ForceConfig) {
        Write-Host ""
        Write-Host "  Existing config found: $ExistingConfigPath" -ForegroundColor Yellow
        if ($NonInteractive) {
            Write-Host "  Keeping it as-is - the answers below will NOT overwrite it." -ForegroundColor Yellow
            Write-Host "  Pass -ForceConfig to overwrite it." -ForegroundColor Yellow
        }
        else {
            Write-Host "  [1] Keep it as-is (these settings stay as they are)" -ForegroundColor Yellow
            Write-Host "  [2] Reconfigure now (overwrite it from the answers below)" -ForegroundColor Yellow
            if ((Read-Default -Prompt "  Choose" -Default "1") -eq "2") {
                $ForceConfig = $true
                Write-Host "  Overwriting $ExistingConfigPath" -ForegroundColor Cyan
            }
        }
    }
    Write-Host "`nStep 4: Configure $Role Station" -ForegroundColor Cyan
    $TeamNumber = [int](Read-Default -Prompt "FRC Team Number" -Default "118")
    $teamHigh = [math]::Floor($TeamNumber / 100)
    $teamLow = $TeamNumber % 100
    $defaultTeamSubnet = "10.$teamHigh.$teamLow"
    $defaultPitIp = "$defaultTeamSubnet.240"
    $defaultCartIp = "$defaultTeamSubnet.250"
    $CreateDesktop = if ($SkipShortcuts) { $false } else { $true }
    $CreateStartMenu = if ($SkipShortcuts) { $false } else { $true }

    $ProvisionArgs = @{
        InstallRoot = $InstallRoot
        DataRoot    = $DataRoot
    }
    if ($Role -ne "DriverStation") {
        $ProvisionArgs["TeamNumber"] = $TeamNumber
        $ProvisionArgs["WarnMissingNic"] = $true
        if ($ForceConfig) { $ProvisionArgs["ForceConfig"] = $true }
    }
    elseif ($ForceConfig) {
        $ProvisionArgs["ForceOverwriteConfig"] = $true
    }
    elseif (Test-Path $ExistingConfigPath) {
        $ProvisionArgs["KeepExistingConfig"] = $true
    }
    if ($PairingToken) { $ProvisionArgs["PairingToken"] = $PairingToken }

    $ServiceName = switch ($Role) {
        "Cart" { "Team118-CartHub" }
        "Debrief" { "Team118-DebriefAgent" }
        "FieldRecorder" { "Team118-FieldRecorder" }
        "DriverStation" { "Team118-DsCompanion" }
        default { "Team118-PitAgent" }
    }
    $ServicePort = switch ($Role) {
        "Cart" { 8080 }
        "Debrief" { 8095 }
        "FieldRecorder" { 1185 }
        "DriverStation" { 0 }
        default { 8090 }
    }

    if ($Role -eq "Pit") {
        $ArchiveRoot = Read-Default -Prompt "Local match archive folder" -Default $ArchiveRoot
        $ProvisionArgs["ArchiveRoot"] = $ArchiveRoot

        $cartUrl = Read-Default -Prompt "Static Cart Hub URL (leave blank for automatic mDNS discovery)" -Default ""
        if ($cartUrl) { $ProvisionArgs["CartHubUrl"] = $cartUrl }

        $ProvisionArgs["PitIp"] = $defaultPitIp
        if ($IsAdmin -and -not $NonInteractive) {
            $pitNic = Select-EthernetAdapter -PurposeLabel "Pit Ethernet LAN" -TargetIp $defaultPitIp
            if ($pitNic) {
                $ProvisionArgs["PitNicName"] = $pitNic
                if ($ReplaceAddress) { $ProvisionArgs["ReplaceAddress"] = $true }
            }
        }

        $enableRclone = Read-YesNo -Prompt "Enable automatic Google Shared Drive uploads (rclone)?" -Default $true
        $ProvisionArgs["EnableRclone"] = $enableRclone
        if ($enableRclone) {
            $ProvisionArgs["RcloneRemote"] = Read-Default -Prompt "rclone remote name" -Default "team118-gdrive:"
            $ProvisionArgs["RcloneRootFolder"] = Read-Default -Prompt "Google Drive root folder" -Default "FRC_MatchData"
        }

        $foundAscope = Find-AdvantageScopeLocal
        if ($foundAscope) {
            Write-Host "  [OK] Detected AdvantageScope Desktop: $foundAscope" -ForegroundColor Green
        }
        else {
            Write-Warning "  AdvantageScope Desktop was not auto-detected."
            Write-Host "  Install WPILib (includes AdvantageScope) or AdvantageScope Desktop from https://docs.advantagescope.org/" -ForegroundColor Yellow
        }
        if (-not $NonInteractive) {
            $ascopePrompt = if ($foundAscope) {
                "  Press Enter to accept, or enter a custom AdvantageScope folder / .exe path"
            }
            else {
                "  Enter AdvantageScope folder or AdvantageScope.exe path (or press Enter to skip)"
            }
            while ($true) {
                $rawAscope = Read-Host $ascopePrompt
                if ($null -eq $rawAscope) { $rawAscope = "" }
                $cleanAscope = $rawAscope.Trim().Trim('"').Trim()
                if (-not $cleanAscope) { break }
                if (Test-Path $cleanAscope -PathType Container) {
                    $cleanAscope = Join-Path $cleanAscope "AdvantageScope.exe"
                }
                if (Test-Path $cleanAscope -PathType Leaf) {
                    $foundAscope = $cleanAscope
                    Write-Host "  [OK] Using AdvantageScope Desktop: $foundAscope" -ForegroundColor Green
                    break
                }
                Write-Warning "  AdvantageScope executable not found at: $cleanAscope"
            }
        }
        if ($foundAscope) {
            $ProvisionArgs["AdvantageScopeExe"] = $foundAscope
        }

        if (-not $NonInteractive -and $enableRclone) {
            Write-Host "`nOptional helper tool (rclone for Google Shared Drive uploads):" -ForegroundColor Cyan
            Install-RcloneTool -DestRoot $DataRoot | Out-Null
        }
        # Point the config at the real binary: the service runs as LocalSystem and does not
        # inherit this user's PATH, so a bare "rclone" name would fail to resolve there.
        $resolvedRclone = Resolve-ToolExe -ExeName "rclone"
        if ($resolvedRclone) { $ProvisionArgs["RcloneExe"] = $resolvedRclone }

        if (-not $NonInteractive -and $enableRclone) {
            $rcloneRemoteVal = if ($ProvisionArgs.ContainsKey("RcloneRemote") -and $ProvisionArgs["RcloneRemote"]) { [string]$ProvisionArgs["RcloneRemote"] } else { "team118-gdrive:" }
            $rcloneRemoteSection = (($rcloneRemoteVal -split ':')[0]).Trim()
            if ($rcloneRemoteSection -and ($rcloneRemoteSection -ine "local")) {
                $machineRcloneCfg = Join-Path $DataRoot "rclone.conf"
                $sectionPat = "(?m)^\[" + [regex]::Escape($rcloneRemoteSection) + "\]\s*$"
                $hasMachineCfg = $false
                if (Test-Path $machineRcloneCfg -PathType Leaf) {
                    try {
                        $hasMachineCfg = [bool]([System.IO.File]::ReadAllText($machineRcloneCfg, [System.Text.Encoding]::UTF8) -match $sectionPat)
                    }
                    catch {}
                }
                if (-not $hasMachineCfg) {
                    $legacyCandidates = @()
                    if ($env:APPDATA) { $legacyCandidates += (Join-Path $env:APPDATA "rclone\rclone.conf") }
                    if ($env:USERPROFILE) { $legacyCandidates += (Join-Path $env:USERPROFILE ".config\rclone\rclone.conf") }
                    $legacyCandidates += "C:\Windows\System32\config\systemprofile\AppData\Roaming\rclone\rclone.conf"
                    $legacyCandidates += "C:\Windows\System32\config\systemprofile\.config\rclone\rclone.conf"
                    if (Test-Path "C:\Users") {
                        $skipUsers = @("Public", "Default", "Default User", "All Users")
                        $userDirs = Get-ChildItem -Path "C:\Users" -Directory -ErrorAction SilentlyContinue | Where-Object { $skipUsers -notcontains $_.Name }
                        foreach ($ud in $userDirs) {
                            $legacyCandidates += (Join-Path $ud.FullName "AppData\Roaming\rclone\rclone.conf")
                            $legacyCandidates += (Join-Path $ud.FullName ".config\rclone\rclone.conf")
                        }
                    }
                    $foundLegacy = ""
                    foreach ($cand in $legacyCandidates) {
                        if (-not $cand -or ($cand -ieq $machineRcloneCfg)) { continue }
                        if (-not (Test-Path $cand -PathType Leaf)) { continue }
                        try {
                            if ([System.IO.File]::ReadAllText($cand, [System.Text.Encoding]::UTF8) -match $sectionPat) {
                                $foundLegacy = $cand
                                break
                            }
                        }
                        catch {}
                    }
                    if ($foundLegacy) {
                        Write-Host "  [OK] Found legacy rclone config at $foundLegacy (will migrate to $machineRcloneCfg during setup)." -ForegroundColor Green
                    }
                    elseif ($resolvedRclone) {
                        if (Read-YesNo -Prompt "  Google Drive remote '$rcloneRemoteSection' is not configured in $machineRcloneCfg yet. Run 'rclone config' now?" -Default $true) {
                            if (-not (Test-Path $DataRoot)) {
                                New-Item -ItemType Directory -Path $DataRoot -Force | Out-Null
                            }
                            $prevEap = $ErrorActionPreference
                            try {
                                $ErrorActionPreference = "Continue"
                                & $resolvedRclone config --config $machineRcloneCfg
                            }
                            finally {
                                $ErrorActionPreference = $prevEap
                            }
                        }
                    }
                }
            }
        }

        $autoDash = Read-YesNo -Prompt "Auto-launch Pit Dashboard window on Windows sign-in?" -Default $true
        if (-not $autoDash) { $ProvisionArgs["SkipDashboardAutoLaunch"] = $true }

        if (-not $IsAdmin -or -not (Read-YesNo -Prompt "Enable OpenSSH Server for wired remote diagnostics?" -Default $false)) {
            $ProvisionArgs["SkipSsh"] = $true
        }
    }
    elseif ($Role -eq "Debrief") {
        $unitRaw = Read-Default -Prompt "Debrief laptop unit number (1 = .245, 2 = .246, 3 = .247)" -Default "1"
        $unitNum = 1
        if (-not [int]::TryParse($unitRaw, [ref]$unitNum) -or $unitNum -lt 1 -or $unitNum -gt 9) {
            $unitNum = 1
        }
        $defaultDebriefIp = "$defaultTeamSubnet.$(244 + $unitNum)"
        $defaultCartUrl = "http://${defaultCartIp}:8080"

        $ArchiveRoot = Read-Default -Prompt "Local match archive folder" -Default $ArchiveRoot
        $cartUrl = Read-Default -Prompt "Cart Hub URL" -Default $defaultCartUrl

        $ProvisionArgs["UnitNumber"] = $unitNum
        $ProvisionArgs["DebriefIp"] = $defaultDebriefIp
        $ProvisionArgs["CartUrl"] = $cartUrl
        $ProvisionArgs["ArchiveRoot"] = $ArchiveRoot
        $ProvisionArgs["BatteryScreenTimeoutMin"] = 15

        if ($IsAdmin -and -not $NonInteractive) {
            $debriefNic = Select-EthernetAdapter -PurposeLabel "Cart USB-C Ethernet (optional - auto-configured on dock)" -TargetIp $defaultDebriefIp
            if ($debriefNic) {
                $ProvisionArgs["DebriefNicName"] = $debriefNic
                if ($ReplaceAddress) { $ProvisionArgs["ReplaceAddress"] = $true }
            }
        }
    }
    elseif ($Role -eq "FieldRecorder") {
        $defaultRecorderIp = "$defaultTeamSubnet.248"
        $defaultCartUrl = "http://${defaultCartIp}:8080"

        $ArchiveRoot = Read-Default -Prompt "Local field footage folder" -Default $ArchiveRoot
        $deviceId = Read-Default -Prompt "Field Recorder device ID" -Default "field-recorder-1"
        $cartUrl = Read-Default -Prompt "Cart Hub URL (leave blank for standalone offline mode)" -Default $defaultCartUrl

        $ProvisionArgs["StaticIp"] = $defaultRecorderIp
        $ProvisionArgs["DeviceId"] = $deviceId
        $ProvisionArgs["CartUrl"] = $cartUrl
        $ProvisionArgs["ArchiveRoot"] = $ArchiveRoot
        $ProvisionArgs["Port"] = $ServicePort
        $ProvisionArgs["BatteryScreenTimeoutMin"] = 15

        if ($IsAdmin -and -not $NonInteractive) {
            if (Read-YesNo -Prompt "Configure optional static IP $defaultRecorderIp/24 on wired Cart Ethernet?" -Default $false) {
                $frNic = Select-EthernetAdapter -PurposeLabel "Cart Hub Switch Ethernet" -TargetIp $defaultRecorderIp
                if ($frNic) {
                    $ProvisionArgs["AdapterName"] = $frNic
                    $ProvisionArgs["ConfigureStaticIp"] = $true
                    if ($ReplaceAddress) { $ProvisionArgs["ReplaceAddress"] = $true }
                }
            }
        }
    }
    elseif ($Role -eq "DriverStation") {
        $defaultCartUrl = "http://${defaultCartIp}:8080"
        $defaultDsLogDir = "C:\Users\Public\Documents\FIRSTDriverStation\Logs"

        $cartUrl = Read-Default -Prompt "Cart Hub URL" -Default $defaultCartUrl
        $dsLogDir = Read-Default -Prompt "2027 Driver Station Log Directory" -Default $defaultDsLogDir

        $ProvisionArgs["CartUrl"] = $cartUrl
        $ProvisionArgs["DsLogDir"] = $dsLogDir
    }
    else {
        $ProvisionArgs["EventCode"] = Read-EventCode -Prompt "Default FRC event code (e.g. TXHOU, TXMAN)" -Default "TXHOU"
        $ProvisionArgs["RobotIp"] = Read-Default -Prompt "Cart static Robot LAN IP" -Default $defaultCartIp

        if ($IsAdmin -and -not $NonInteractive) {
            $robotNic = Select-EthernetAdapter -PurposeLabel "Cart Robot/Switch Ethernet" -TargetIp $ProvisionArgs["RobotIp"]
            if ($robotNic) {
                $ProvisionArgs["RobotNicName"] = $robotNic
                if ($ReplaceAddress) { $ProvisionArgs["ReplaceAddress"] = $true }
            }
        }

        $disableWireless = Read-YesNo -Prompt "Disable Wi-Fi & Bluetooth now for FRC radio compliance? (N on a dev/test PC, or if Wi-Fi is your only internet)" -Default $false
        if (-not $disableWireless) { $ProvisionArgs["SkipWirelessDisable"] = $true }

        $autoKiosk = Read-YesNo -Prompt "Auto-launch fullscreen Cart Kiosk browser on Windows sign-in?" -Default $true
        if (-not $autoKiosk) { $ProvisionArgs["SkipKiosk"] = $true }

        if (-not $NonInteractive) {
            Write-Host "`nOptional helper tool (FFmpeg for Limelight .avi -> .mp4 debrief tablet conversion):" -ForegroundColor Cyan
            Try-InstallWingetTool -ExeName "ffmpeg" -WingetId "Gyan.FFmpeg" -FriendlyName "FFmpeg" `
                -ManualHint "download ffmpeg-release-essentials.zip from https://www.gyan.dev/ffmpeg/builds/ and copy ffmpeg.exe to C:\ProgramData\Team118\bin" | Out-Null
        }
        # ffmpeg must be reachable from the LocalSystem service, not just this user's PATH:
        # the config takes an absolute path, and adb (no config key) needs its directory on
        # the service PATH - both are applied by the provisioner below.
        $resolvedFFmpeg = Resolve-ToolExe -ExeName "ffmpeg"
        if ($resolvedFFmpeg) { $ProvisionArgs["FFmpegExe"] = $resolvedFFmpeg }
        $adbDir = if (-not $NonInteractive) { Install-PlatformTools -DestRoot $DataRoot } else { "" }
        if (-not $adbDir) {
            $resolvedAdb = Resolve-ToolExe -ExeName "adb"
            if ($resolvedAdb) { $adbDir = Split-Path -Parent $resolvedAdb }
        }
        if ($adbDir) { $ProvisionArgs["AdbDir"] = $adbDir }

        if (-not $IsAdmin -or -not (Read-YesNo -Prompt "Enable OpenSSH Server for wired remote diagnostics?" -Default $false)) {
            $ProvisionArgs["SkipSsh"] = $true
        }
    }

    if (-not $SkipShortcuts) {
        $deskPrompt = if ($Role -eq "DriverStation") {
            "`nCreate Desktop shortcuts (Emergency Stop & Start Driver Station companion)?"
        }
        else {
            "`nCreate Desktop shortcuts?"
        }
        $CreateDesktop = Read-YesNo -Prompt $deskPrompt -Default $true
        $startMenuPrompt = if ($Role -eq "DriverStation") {
            "Create Start Menu shortcuts (Emergency Stop/Start, DS Logs, Update, Reconfigure, Health Check, Uninstall)?"
        }
        else {
            "Create Start Menu shortcuts (Dashboard, Update, Reconfigure, Health Check, Uninstall)?"
        }
        $CreateStartMenu = Read-YesNo -Prompt $startMenuPrompt -Default $true
    }
    $ProvisionArgs["CreateDesktopShortcuts"] = $CreateDesktop
    $ProvisionArgs["CreateStartMenuShortcuts"] = $CreateStartMenu

    # Step 5: Provision config, networking, service, and shortcuts
    Write-Host "`nStep 5: Provisioning $Role station & creating shortcuts..." -ForegroundColor Cyan
    $ProvScript = switch ($Role) {
        "Cart" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-cart-win11.ps1" }
        "Debrief" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-debrief-win11.ps1" }
        "FieldRecorder" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-field-recorder-win11.ps1" }
        "DriverStation" { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-driver-station-win11.ps1" }
        default { Join-Path (Join-Path $InstallRoot "current") "deploy\provision-pit-win11.ps1" }
    }
    $global:LASTEXITCODE = 0
    $provisionWarning = $null
    try {
        & $ProvScript @ProvisionArgs
        if ($LASTEXITCODE -ne 0) {
            $provisionWarning = "Provisioning reported $LASTEXITCODE skipped/failed step(s)."
        }
    }
    catch {
        # Provisioning failures (Windows Update unavailable, missing capabilities, NIC errors)
        # must not stop the service start + health check below: those report what actually works.
        $provisionWarning = $_.Exception.Message
    }
    if ($provisionWarning) {
        Write-Warning "Provisioning did not fully complete: $provisionWarning"
        Write-Host "  Continuing to service start & health check. Re-run this wizard with -ForceConfig to retry." -ForegroundColor DarkGray
    }

    # Step 6: Start service & run health check
    Write-Host "`nStep 6: Starting $ServiceName and running health check..." -ForegroundColor Cyan
    Start-And-WaitService -ServiceName $ServiceName -Port $ServicePort | Out-Null

    $VerifyScript = Join-Path (Join-Path $InstallRoot "current") "deploy\verify-node.ps1"
    & powershell -NoProfile -ExecutionPolicy Bypass -File $VerifyScript -Role $Role -Port $ServicePort -InstallRoot $InstallRoot -DataRoot $DataRoot -ArchiveRoot $ArchiveRoot
    $verifyExit = $LASTEXITCODE

    if ($Role -eq "Cart" -and $IsAdmin) {
        $doBootKiosk = $EnableBootKiosk -or (-not $NonInteractive -and (Read-YesNo -Prompt "Configure full touchscreen kiosk boot (auto sign-in & hide taskbar)?" -Default $false))
        if ($doBootKiosk) {
            $EnableKioskScript = Join-Path (Join-Path $InstallRoot "current") "deploy\enable-cart-kiosk.ps1"
            if (Test-Path $EnableKioskScript) {
                & $EnableKioskScript -InstallRoot $InstallRoot -Port $ServicePort
            }
            else {
                Write-Warning "Kiosk boot script not found at $EnableKioskScript"
            }
        }
    }

    # Final Summary
    $DashUrl = "http://127.0.0.1:$ServicePort"
    $CfgFile = Join-Path $DataRoot $(switch ($Role) {
        "Cart" { "cart-config.yaml" }
        "Debrief" { "debrief-config.yaml" }
        "FieldRecorder" { "field-recorder-config.json" }
        "DriverStation" { "ds-config.yaml" }
        default { "pit-config.yaml" }
    })
    Write-Host ""
    Write-Host "================================================================" -ForegroundColor Green
    Write-Host "  Team 118 MARS $Role Station Setup Complete!" -ForegroundColor Green
    Write-Host "================================================================" -ForegroundColor Green
    Write-Host "  Release     : $ResolvedVersion"
    if ($Role -eq "Debrief") {
        Write-Host "  Video Browser: $DashUrl"
    }
    elseif ($Role -eq "FieldRecorder") {
        Write-Host "  Recorder UI : $DashUrl"
    }
    elseif ($Role -eq "DriverStation") {
        Write-Host "  Mode        : Outbound-only DS log pusher (no local HTTP server)"
        if ($CreateDesktop) {
            Write-Host "  Controls    : Desktop 'STOP Team 118 MARS (Emergency)' & 'START Team 118 MARS (Driver Station)'"
        }
    }
    else {
        Write-Host "  Dashboard   : $DashUrl"
    }
    Write-Host "  Install Dir : $InstallRoot\current"
    Write-Host "  Config File : $CfgFile"
    if ($Role -in @("Pit", "Debrief", "FieldRecorder")) {
        Write-Host "  Archive Dir : $ArchiveRoot"
    }
    Write-Host "  Service     : $ServiceName"
    if ($CreateDesktop) {
        Write-Host "  Shortcuts   : Created on Desktop & Start Menu (Team 118 MARS)"
    }
    # A skipped NIC step is easy to miss in the provisioning scroll, but it is the difference
    # between a working station and one that cannot see the robot at all. Re-check for real.
    if ($Role -eq "DriverStation") {
        Write-Host "  Network     : Untouched (FMS/Cart DHCP - zero NIC modifications)" -ForegroundColor DarkCyan
    }
    else {
        $roleSideIp = switch ($Role) {
            "Cart" { if ($ProvisionArgs["RobotIp"]) { $ProvisionArgs["RobotIp"] } else { $defaultCartIp } }
            "Debrief" { if ($ProvisionArgs["DebriefIp"]) { $ProvisionArgs["DebriefIp"] } else { "$defaultTeamSubnet.245" } }
            "FieldRecorder" { if ($ProvisionArgs["StaticIp"]) { $ProvisionArgs["StaticIp"] } else { "$defaultTeamSubnet.248" } }
            default { $defaultPitIp }
        }
        $hasRoleSideIp = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -eq $roleSideIp }).Count -gt 0
        if (-not $hasRoleSideIp) {
            if ($Role -eq "Debrief") {
                Write-Host "  Cart USB NIC : Auto-configures $roleSideIp automatically whenever docked to Cart" -ForegroundColor DarkCyan
            }
            elseif ($Role -eq "FieldRecorder") {
                Write-Host "  Cart LAN IP  : Optional static $roleSideIp/24 (not assigned; standalone capture mode)" -ForegroundColor DarkCyan
            }
            else {
                Write-Host ""
                Write-Warning "ACTION REQUIRED: this PC has no $roleSideIp address."
                Write-Warning "The $Role station cannot reach $(if ($Role -eq 'Cart') { 'the roboRIO, radio or Limelights' } else { 'the Cart Hub on the 10.TE.AM.0/24 link' }) until it is added."
                Write-Host "  Add it now (keeps the internet up):" -ForegroundColor Yellow
                Write-Host "    .\lan-address.ps1 -> Set-TeamLanAddress -AdapterName '<adapter name>' -TeamIp $roleSideIp" -ForegroundColor Yellow
                Write-Host "  (from $InstallRoot\current\deploy, or re-run this wizard and pick the adapter)" -ForegroundColor DarkGray
            }
        }
    }

    if ($Role -in @("Debrief", "FieldRecorder", "DriverStation")) {
        Write-Host ""
        Write-Host "  COMPETITION REMINDER: Turn Airplane Mode ON (Wi-Fi & Bluetooth OFF)" -ForegroundColor Yellow
        Write-Host "  before returning this $Role laptop to the field or pit. Turn Wi-Fi" -ForegroundColor Yellow
        Write-Host "  back on and re-run install.ps1 later whenever you want to pull updates." -ForegroundColor Yellow
    }

    if ($provisionWarning) {
        Write-Warning "Provisioning was incomplete: $provisionWarning"
        Write-Warning "Re-run this wizard and choose [2] Reconfigure to retry the skipped steps."
    }
    if ($verifyExit -ne 0) {
        Write-Warning "One or more core health checks failed. Check logs in $DataRoot\logs."
    }
    Write-Host ""

    if (-not $NonInteractive -and $ServicePort -gt 0 -and (Read-YesNo -Prompt "Open $DashUrl now?" -Default $true)) {
        Start-Process $DashUrl
    }
}
finally {
    if (Test-Path $TempWorkDir) {
        Remove-Item -Path $TempWorkDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
