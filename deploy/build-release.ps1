<#
.SYNOPSIS
Builds a versioned, self-contained, offline-capable Team 118 Windows 11 release zip + SHA-256 checksum.
Supports bundling a standalone Python 3.12 runtime and WinSW so target machines require zero prerequisites.
Windows PowerShell 5.1 compatible.
#>
param(
    [ValidatePattern('^[0-9A-Za-z._-]+$')]
    [string]$Version = "1.6.0",
    [string]$OutputDir = ".\releases",
    [switch]$SkipFrontendBuild,
    [switch]$SkipWheelhouse,
    [switch]$DownloadTools,
    [switch]$SkipPythonBundle,
    [string]$BinDir = "",
    [string]$PythonRuntimeDir = "",
    [string]$ToolsCacheDir = ".\.build-cache",
    [string]$ToolChecksumsFile = "",
    [switch]$RequirePinnedChecksums
)

$ErrorActionPreference = "Stop"

# Pinned self-contained Windows x64 toolchain versions and upstream checksum sources.
# Pinned URLs have immutable tags and published digests (.sha256 / SHA256SUMS / GitHub asset digest).
# Rolling URLs (ffmpeg-release-essentials.zip, platform-tools-latest-windows.zip) can change upstream:
#   - ffmpeg publishes a rolling .sha256 sidecar at $FfmpegSha256Url.
#   - platform-tools has no .sha256 sidecar; pin via -ToolChecksumsFile / $env:MARS_TOOL_CHECKSUMS_JSON
#     or pass -RequirePinnedChecksums to fail closed when unpinned.
$WinSwVersion = "v2.12.0"
$WinSwUrl = "https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW-x64.exe"
$WinSwReleaseApiUrl = "https://api.github.com/repos/winsw/winsw/releases/tags/$WinSwVersion"
$PythonStandaloneTag = "20261201"
$PythonStandaloneVersion = "3.12.16"
$PythonStandaloneFile = "cpython-3.12.16+20261201-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
$PythonStandaloneUrl = "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
$PythonStandaloneSha256Url = "https://github.com/astral-sh/python-build-standalone/releases/download/$PythonStandaloneTag/SHA256SUMS"
$PythonStandaloneReleaseApiUrl = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/tags/$PythonStandaloneTag"
$FfmpegUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
$FfmpegSha256Url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256"
$PlatformToolsUrl = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
$RcloneVersion = "v1.69.1"
$RcloneArchiveName = "rclone-$RcloneVersion-windows-amd64.zip"
$RcloneUrl = "https://downloads.rclone.org/$RcloneVersion/$RcloneArchiveName"
$RcloneSha256SumsUrl = "https://downloads.rclone.org/$RcloneVersion/SHA256SUMS"
$NodeVersion = "v22.14.0"
$NodeArchiveName = "node-$NodeVersion-win-x64.zip"
$NodeUrl = "https://nodejs.org/dist/$NodeVersion/$NodeArchiveName"
$NodeSha256Url = "https://nodejs.org/dist/$NodeVersion/SHASUMS256.txt"

# Optional external SHA-256 pins (populated via -ToolChecksumsFile or $env:MARS_TOOL_CHECKSUMS_JSON)
$PinnedToolSha256 = [ordered]@{
    winsw             = ""
    python_standalone = ""
    ffmpeg            = ""
    platform_tools    = ""
    rclone            = ""
    node              = ""
}

# Resolve all paths to absolute form up front. Relative paths in this script are
# anchored to the repo root, never to the caller's current directory: anchoring
# -OutputDir to the CWD lets the stage dir land inside a source directory that is
# later robocopy'd, which makes robocopy copy its own output forever.
$ScriptDir = (Resolve-Path -LiteralPath (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$RepoRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $ScriptDir)).Path

foreach ($pName in @("OutputDir", "BinDir", "PythonRuntimeDir", "ToolsCacheDir", "ToolChecksumsFile")) {
    $pVal = Get-Variable -Name $pName -ValueOnly
    if ($pVal -and -not [System.IO.Path]::IsPathRooted($pVal)) {
        Set-Variable -Name $pName -Value (Join-Path $RepoRoot $pVal)
    }
}

function Test-PathInside {
    param([string]$Child, [string]$Parent)
    $c = [System.IO.Path]::GetFullPath($Child).TrimEnd('\') + '\'
    $p = [System.IO.Path]::GetFullPath($Parent).TrimEnd('\') + '\'
    return $c.StartsWith($p, [System.StringComparison]::OrdinalIgnoreCase)
}

function Invoke-Robocopy {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination,
        [string[]]$ExcludeDirs = @()
    )
    if (Test-PathInside $Destination $Source) {
        throw "Refusing to copy '$Source' into itself at '$Destination'."
    }
    $rcArgs = @($Source, $Destination, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS", "/R:2", "/W:2")
    if ($ExcludeDirs.Count -gt 0) {
        $rcArgs += "/XD"
        $rcArgs += $ExcludeDirs
    }
    & robocopy @rcArgs | Out-Null
    $code = $LASTEXITCODE
    if ($code -ge 8 -or $code -lt 0) {
        throw "robocopy failed (exit $code) copying '$Source' -> '$Destination'"
    }
}

function Get-FileSha256Hex {
    param([Parameter(Mandatory = $true)][string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try {
            $bytes = $sha.ComputeHash($stream)
        }
        finally {
            $stream.Dispose()
        }
    }
    finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}

function Assert-FileSha256 {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$ExpectedSha256,
        [Parameter(Mandatory = $true)][string]$Label
    )
    $expected = $ExpectedSha256.Trim().ToLowerInvariant()
    if ($expected -notmatch '^[0-9a-f]{64}$') {
        throw "Invalid expected SHA-256 checksum '$ExpectedSha256' for $Label."
    }
    $actual = Get-FileSha256Hex -Path $Path
    if ($actual -ne $expected) {
        throw "SHA-256 verification failed for ${Label}: expected $expected, got $actual."
    }
    Write-Host "  [OK] SHA-256 verified for $Label ($actual)" -ForegroundColor Green
    return $actual
}

function Import-ToolChecksumOverrides {
    param(
        [string]$FilePath = "",
        [string]$EnvJsonOrPath = ""
    )
    $rawJson = ""
    $sourceLabel = ""
    if ($FilePath) {
        if (-not (Test-Path $FilePath)) {
            throw "Tool checksums file not found: $FilePath"
        }
        $rawJson = [System.IO.File]::ReadAllText($FilePath)
        $sourceLabel = $FilePath
    }
    elseif ($EnvJsonOrPath) {
        $trimmed = $EnvJsonOrPath.Trim()
        if ($trimmed.StartsWith("{")) {
            $rawJson = $trimmed
            $sourceLabel = "MARS_TOOL_CHECKSUMS_JSON"
        }
        elseif (Test-Path $trimmed) {
            $rawJson = [System.IO.File]::ReadAllText($trimmed)
            $sourceLabel = $trimmed
        }
        else {
            throw "MARS_TOOL_CHECKSUMS_JSON must be a JSON object or an existing file path."
        }
    }
    if (-not $rawJson) { return }
    $parsed = $rawJson | ConvertFrom-Json
    foreach ($prop in $parsed.PSObject.Properties) {
        $k = [string]$prop.Name
        if (-not $PinnedToolSha256.Contains($k)) {
            throw "Unknown tool key '$k' in $sourceLabel (allowed: $($PinnedToolSha256.Keys -join ', '))."
        }
        $v = ([string]$prop.Value).Trim().ToLowerInvariant()
        if ($v) {
            if ($v -notmatch '^[0-9a-f]{64}$') {
                throw "Invalid SHA-256 checksum for '$k' in $sourceLabel."
            }
            $PinnedToolSha256[$k] = $v
        }
    }
}

function Enable-Tls12Plus {
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 -bor 12288
    }
    catch {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    }
}

function Resolve-RemoteSha256 {
    param(
        [Parameter(Mandatory = $true)][string]$SidecarUrl,
        [string]$FileName = ""
    )
    Enable-Tls12Plus
    $prevProgress = $ProgressPreference
    $ProgressPreference = "SilentlyContinue"
    try {
        $resp = $null
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            try {
                $resp = Invoke-WebRequest -Uri $SidecarUrl -UseBasicParsing -DisableKeepAlive -Headers @{ "User-Agent" = "Team118-BuildRelease" }
                break
            }
            catch {
                if ($attempt -ge 3) { throw }
                Start-Sleep -Seconds (2 * $attempt)
            }
        }
    }
    finally {
        $ProgressPreference = $prevProgress
    }
    if ($resp.Content -is [byte[]]) {
        $text = [System.Text.Encoding]::UTF8.GetString($resp.Content)
    }
    else {
        $text = [string]$resp.Content
    }
    $lines = @($text -split "\r?\n" | Where-Object { $_.Trim() -ne "" })
    if ($FileName) {
        foreach ($line in $lines) {
            if ($line -match '^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$') {
                $entryHash = $Matches[1].ToLowerInvariant()
                $entryName = [System.IO.Path]::GetFileName($Matches[2].Trim())
                if ($entryName -eq $FileName) {
                    return $entryHash
                }
            }
        }
    }
    if ($lines.Count -eq 1 -and $lines[0] -match '^\s*([0-9a-fA-F]{64})(?:\s+.*)?$') {
        return $Matches[1].ToLowerInvariant()
    }
    throw "Could not parse SHA-256 digest for '$FileName' from $SidecarUrl"
}

function Resolve-GitHubAssetSha256 {
    param(
        [Parameter(Mandatory = $true)][string]$ReleaseApiUrl,
        [Parameter(Mandatory = $true)][string]$AssetName
    )
    Enable-Tls12Plus
    $headers = @{
        "User-Agent" = "Team118-BuildRelease"
        "Accept"     = "application/vnd.github+json"
    }
    if ($env:GITHUB_TOKEN) {
        $headers["Authorization"] = "Bearer $($env:GITHUB_TOKEN)"
    }
    $release = $null
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            $release = Invoke-RestMethod -Uri $ReleaseApiUrl -UseBasicParsing -DisableKeepAlive -Headers $headers
            break
        }
        catch {
            if ($attempt -ge 3) { return "" }
            Start-Sleep -Seconds (2 * $attempt)
        }
    }
    if (-not $release -or -not $release.assets) { return "" }
    $asset = $release.assets | Where-Object { $_.name -eq $AssetName } | Select-Object -First 1
    if ($asset -and $asset.digest -and ($asset.digest -match '^sha256:([0-9a-fA-F]{64})$')) {
        return $Matches[1].ToLowerInvariant()
    }
    return ""
}

function Invoke-DownloadFile {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][string]$DestPath,
        [string]$ExpectedSha256 = "",
        [string]$ChecksumLabel = ""
    )
    Enable-Tls12Plus
    $parent = Split-Path -Parent $DestPath
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $tmp = $DestPath + ".part"
    if (Test-Path $tmp) { Remove-Item -Path $tmp -Force }
    Write-Host "Downloading $Url..."
    $prevProgress = $ProgressPreference
    $ProgressPreference = "SilentlyContinue"
    try {
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            try {
                Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing -DisableKeepAlive -Headers @{ "User-Agent" = "Team118-BuildRelease" }
                break
            }
            catch {
                if (Test-Path $tmp) { Remove-Item -Path $tmp -Force -ErrorAction SilentlyContinue }
                if ($attempt -ge 3) { throw }
                Start-Sleep -Seconds (2 * $attempt)
            }
        }
        if ($ExpectedSha256) {
            $label = if ($ChecksumLabel) { $ChecksumLabel } else { Split-Path -Leaf $DestPath }
            Assert-FileSha256 -Path $tmp -ExpectedSha256 $ExpectedSha256 -Label $label | Out-Null
        }
        Move-Item -Path $tmp -Destination $DestPath -Force
    }
    finally {
        $ProgressPreference = $prevProgress
        if (Test-Path $tmp) { Remove-Item -Path $tmp -Force -ErrorAction SilentlyContinue }
    }
}

function Install-CachedZipTool {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][string]$CacheDir,
        [Parameter(Mandatory = $true)][string]$DestBinDir,
        [Parameter(Mandatory = $true)][string[]]$FileNames,
        [string]$ExpectedSha256 = "",
        [string]$ToolLabel = "",
        [switch]$RequireChecksum
    )
    $allPresent = $true
    foreach ($f in $FileNames) {
        if (-not (Test-Path (Join-Path $DestBinDir $f))) {
            $allPresent = $false
            break
        }
    }
    if ($allPresent) { return }

    $label = if ($ToolLabel) { $ToolLabel } else { Split-Path -Leaf $Url }
    if ($RequireChecksum -and -not $ExpectedSha256) {
        throw "Checksum required for $label ($Url). Provide -ToolChecksumsFile or `$env:MARS_TOOL_CHECKSUMS_JSON."
    }

    $tmpZip = Join-Path $CacheDir ("tmp-" + [guid]::NewGuid().ToString("N") + ".zip")
    $tmpExtract = Join-Path $CacheDir ("tmp-" + [guid]::NewGuid().ToString("N"))
    try {
        Invoke-DownloadFile -Url $Url -DestPath $tmpZip -ExpectedSha256 $ExpectedSha256 -ChecksumLabel $label
        if (-not $ExpectedSha256) {
            $computed = Get-FileSha256Hex -Path $tmpZip
            Write-Host "  [WARN] No pinned or sidecar SHA-256 available for rolling archive $label; downloaded SHA-256: $computed" -ForegroundColor Yellow
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($tmpZip, $tmpExtract)
        foreach ($f in $FileNames) {
            $found = Get-ChildItem -Path $tmpExtract -Recurse -File -Filter $f | Select-Object -First 1
            if (-not $found) {
                throw "Expected '$f' inside archive downloaded from $Url"
            }
            Copy-Item -Path $found.FullName -Destination (Join-Path $DestBinDir $f) -Force
        }
    }
    finally {
        if (Test-Path $tmpZip) { Remove-Item -Path $tmpZip -Force -ErrorAction SilentlyContinue }
        if (Test-Path $tmpExtract) { Remove-Item -Path $tmpExtract -Recurse -Force -ErrorAction SilentlyContinue }
    }
}

function Resolve-PythonExe {
    param([string]$PreferredExe = "")
    if ($PreferredExe -and (Test-Path $PreferredExe)) {
        return $PreferredExe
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
    throw "Python executable not found."
}

if (-not $SkipFrontendBuild) {
    $cartFrontend = Join-Path (Join-Path $RepoRoot "cart-hub") "frontend"
    $pitDashboard = Join-Path (Join-Path $RepoRoot "pit-agent") "dashboard"
    $debriefPlayer = Join-Path (Join-Path $RepoRoot "debrief-agent") "player"
    foreach ($feDir in @($cartFrontend, $pitDashboard, $debriefPlayer)) {
        if (Test-Path (Join-Path $feDir "package.json")) {
            Write-Host "Building frontend in $feDir..."
            Push-Location $feDir
            try {
                if (-not (Test-Path (Join-Path $feDir "node_modules"))) {
                    if (Test-Path (Join-Path $feDir "package-lock.json")) {
                        npm ci
                    }
                    else {
                        npm install
                    }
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

$ResolvedOut = [System.IO.Path]::GetFullPath($OutputDir)
$StageRoot = Join-Path $ResolvedOut ("_stage_" + $Version)

$CopySources = @(
    $ScriptDir,
    (Join-Path $RepoRoot "shared"),
    (Join-Path (Join-Path $RepoRoot "cart-hub") "backend"),
    (Join-Path $RepoRoot "pit-agent"),
    (Join-Path $RepoRoot "debrief-agent"),
    (Join-Path (Join-Path $RepoRoot "cart-hub") "frontend"),
    (Join-Path (Join-Path $RepoRoot "pit-agent") "dashboard"),
    (Join-Path (Join-Path $RepoRoot "debrief-agent") "player"),
    (Join-Path $RepoRoot "field-recorder")
)
foreach ($src in $CopySources) {
    if (Test-PathInside $StageRoot $src) {
        throw "Stage directory '$StageRoot' is inside source '$src'. Use -OutputDir outside the repository sources (e.g. -OutputDir .\releases)."
    }
}

if (-not (Test-Path $ResolvedOut)) {
    New-Item -ItemType Directory -Path $ResolvedOut -Force | Out-Null
}

if (Test-Path $StageRoot) {
    Remove-Item -Path $StageRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $StageRoot -Force | Out-Null

try {
    # Optional: download pinned standalone Python 3.12 + WinSW + external tools into ToolsCacheDir
    $PythonBundled = $false
    $BundledPythonVersion = ""
    $StagedPythonExe = ""
    $CachedBinDir = ""

    if ($DownloadTools) {
        Import-ToolChecksumOverrides -FilePath $ToolChecksumsFile -EnvJsonOrPath $env:MARS_TOOL_CHECKSUMS_JSON
        if (-not (Test-Path $ToolsCacheDir)) {
            New-Item -ItemType Directory -Path $ToolsCacheDir -Force | Out-Null
        }
        $CachedBinDir = Join-Path $ToolsCacheDir "bin"
        if (-not (Test-Path $CachedBinDir)) {
            New-Item -ItemType Directory -Path $CachedBinDir -Force | Out-Null
        }

        $cachedWinSw = Join-Path $CachedBinDir "winsw.exe"
        if (-not (Test-Path $cachedWinSw)) {
            $winSwSha = $PinnedToolSha256["winsw"]
            if (-not $winSwSha) {
                $winSwSha = Resolve-GitHubAssetSha256 -ReleaseApiUrl $WinSwReleaseApiUrl -AssetName "WinSW-x64.exe"
            }
            if ($RequirePinnedChecksums -and -not $winSwSha) {
                throw "Missing pinned SHA-256 checksum for winsw ($WinSwUrl). Provide -ToolChecksumsFile or `$env:MARS_TOOL_CHECKSUMS_JSON."
            }
            Invoke-DownloadFile -Url $WinSwUrl -DestPath $cachedWinSw -ExpectedSha256 $winSwSha -ChecksumLabel "winsw.exe"
            if (-not $winSwSha) {
                $computedWinSw = Get-FileSha256Hex -Path $cachedWinSw
                Write-Host "  [WARN] GitHub release digest unavailable for winsw.exe; downloaded SHA-256: $computedWinSw" -ForegroundColor Yellow
            }
        }

        if (-not (Test-Path (Join-Path $CachedBinDir "ffmpeg.exe")) -or -not (Test-Path (Join-Path $CachedBinDir "ffprobe.exe"))) {
            $ffmpegSha = $PinnedToolSha256["ffmpeg"]
            if (-not $ffmpegSha) {
                $ffmpegSha = Resolve-RemoteSha256 -SidecarUrl $FfmpegSha256Url -FileName "ffmpeg-release-essentials.zip"
            }
            Install-CachedZipTool `
                -Url $FfmpegUrl `
                -CacheDir $ToolsCacheDir `
                -DestBinDir $CachedBinDir `
                -FileNames @("ffmpeg.exe", "ffprobe.exe") `
                -ExpectedSha256 $ffmpegSha `
                -ToolLabel "ffmpeg-release-essentials.zip" `
                -RequireChecksum:$RequirePinnedChecksums
        }

        if (-not (Test-Path (Join-Path $CachedBinDir "node.exe"))) {
            $nodeSha = $PinnedToolSha256["node"]
            if (-not $nodeSha) {
                $nodeSha = Resolve-RemoteSha256 -SidecarUrl $NodeSha256Url -FileName $NodeArchiveName
            }
            Install-CachedZipTool `
                -Url $NodeUrl `
                -CacheDir $ToolsCacheDir `
                -DestBinDir $CachedBinDir `
                -FileNames @("node.exe") `
                -ExpectedSha256 $nodeSha `
                -ToolLabel $NodeArchiveName `
                -RequireChecksum:$RequirePinnedChecksums
        }

        $ptMissing = $false
        foreach ($ptFile in @("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll")) {
            if (-not (Test-Path (Join-Path $CachedBinDir $ptFile))) {
                $ptMissing = $true
                break
            }
        }
        if ($ptMissing) {
            $ptSha = $PinnedToolSha256["platform_tools"]
            if (-not $ptSha -and -not $RequirePinnedChecksums) {
                Write-Warning "Google platform-tools uses a rolling URL without an upstream .sha256 sidecar; pin via -ToolChecksumsFile or MARS_TOOL_CHECKSUMS_JSON for reproducible verification."
            }
            Install-CachedZipTool `
                -Url $PlatformToolsUrl `
                -CacheDir $ToolsCacheDir `
                -DestBinDir $CachedBinDir `
                -FileNames @("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll") `
                -ExpectedSha256 $ptSha `
                -ToolLabel "platform-tools-latest-windows.zip" `
                -RequireChecksum:$RequirePinnedChecksums
        }

        if (-not (Test-Path (Join-Path $CachedBinDir "rclone.exe"))) {
            $rcloneSha = $PinnedToolSha256["rclone"]
            if (-not $rcloneSha) {
                $rcloneSha = Resolve-RemoteSha256 -SidecarUrl $RcloneSha256SumsUrl -FileName $RcloneArchiveName
            }
            Install-CachedZipTool `
                -Url $RcloneUrl `
                -CacheDir $ToolsCacheDir `
                -DestBinDir $CachedBinDir `
                -FileNames @("rclone.exe") `
                -ExpectedSha256 $rcloneSha `
                -ToolLabel $RcloneArchiveName `
                -RequireChecksum:$RequirePinnedChecksums
        }

        if (-not $SkipPythonBundle -and -not $PythonRuntimeDir) {
            $cachedPyArchive = Join-Path $ToolsCacheDir $PythonStandaloneFile
            $cachedPyShaFile = $cachedPyArchive + ".sha256"
            $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
            if (-not (Test-Path $cachedPyArchive)) {
                $pySha = $PinnedToolSha256["python_standalone"]
                if (-not $pySha) {
                    try {
                        $pySha = Resolve-RemoteSha256 -SidecarUrl $PythonStandaloneSha256Url -FileName $PythonStandaloneFile
                    }
                    catch {
                        Write-Warning ("Could not fetch standalone Python SHA256SUMS ({0}): {1}" -f $PythonStandaloneSha256Url, $_.Exception.Message)
                    }
                }
                if (-not $pySha) {
                    $pySha = Resolve-GitHubAssetSha256 -ReleaseApiUrl $PythonStandaloneReleaseApiUrl -AssetName $PythonStandaloneFile
                }
                if ($RequirePinnedChecksums -and -not $pySha) {
                    throw "Missing pinned SHA-256 checksum for $PythonStandaloneFile."
                }
                Invoke-DownloadFile -Url $PythonStandaloneUrl -DestPath $cachedPyArchive -ExpectedSha256 $pySha -ChecksumLabel $PythonStandaloneFile
                if ($pySha) {
                    [System.IO.File]::WriteAllText($cachedPyShaFile, ($pySha + "  " + $PythonStandaloneFile + "`n"), $utf8NoBom)
                }
            }
            else {
                $expectedPySha = $PinnedToolSha256["python_standalone"]
                if (-not $expectedPySha -and (Test-Path $cachedPyShaFile)) {
                    $sidecarText = ([System.IO.File]::ReadAllText($cachedPyShaFile)).Trim()
                    if ($sidecarText -match '^([0-9a-fA-F]{64})\b') {
                        $expectedPySha = $Matches[1].ToLowerInvariant()
                    }
                }
                if ($expectedPySha) {
                    Assert-FileSha256 -Path $cachedPyArchive -ExpectedSha256 $expectedPySha -Label $PythonStandaloneFile | Out-Null
                }
                elseif ($RequirePinnedChecksums) {
                    throw "Cached Python archive '$cachedPyArchive' has no verified .sha256 sidecar or pinned checksum."
                }
            }
            Write-Host "Extracting bundled standalone Python $PythonStandaloneVersion..."
            & tar -xzf $cachedPyArchive -C $StageRoot
            if ($LASTEXITCODE -ne 0) { throw "Failed to extract $cachedPyArchive using tar" }
            $StagedPythonExe = Join-Path (Join-Path $StageRoot "python") "python.exe"
            if (-not (Test-Path $StagedPythonExe)) {
                throw "Expected bundled python.exe at '$StagedPythonExe' after extracting archive."
            }
            $PythonBundled = $true
            $BundledPythonVersion = $PythonStandaloneVersion
        }
    }

    if ($PythonRuntimeDir -and -not $SkipPythonBundle -and -not $PythonBundled) {
        if (-not (Test-Path (Join-Path $PythonRuntimeDir "python.exe"))) {
            throw "-PythonRuntimeDir '$PythonRuntimeDir' does not contain python.exe."
        }
        Write-Host "Staging standalone Python runtime from $PythonRuntimeDir..."
        Invoke-Robocopy $PythonRuntimeDir (Join-Path $StageRoot "python") -ExcludeDirs @("__pycache__", "test", "tests")
        $StagedPythonExe = Join-Path (Join-Path $StageRoot "python") "python.exe"
        $PythonBundled = $true
        $bundledPyVerOut = (& $StagedPythonExe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')")
        if ($LASTEXITCODE -ne 0 -or -not $bundledPyVerOut) { throw "Failed to query bundled Python version from $StagedPythonExe (exit $LASTEXITCODE)." }
        $BundledPythonVersion = ([string]$bundledPyVerOut).Trim()
    }

    $PythonExe = Resolve-PythonExe -PreferredExe $StagedPythonExe
    Write-Host "Using Python interpreter: $PythonExe"
    $buildPyVerOut = (& $PythonExe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')")
    if ($LASTEXITCODE -ne 0 -or -not $buildPyVerOut) { throw "Failed to query Python version from $PythonExe (exit $LASTEXITCODE)." }
    $BuildPythonVersion = ([string]$buildPyVerOut).Trim()
    if (-not $BundledPythonVersion -and $PythonBundled) {
        $BundledPythonVersion = $BuildPythonVersion
    }

    Write-Host "Staging Python packages..."
    $SrcStage = Join-Path $StageRoot "src"
    New-Item -ItemType Directory -Path $SrcStage -Force | Out-Null

    $sharedSrc = Join-Path $RepoRoot "shared"
    $cartBackendSrc = Join-Path (Join-Path $RepoRoot "cart-hub") "backend"
    $pitSrc = Join-Path $RepoRoot "pit-agent"
    $debriefSrc = Join-Path $RepoRoot "debrief-agent"

    $srcExclude = @("__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", "tests", "build", "dist", "*.egg-info")
    Invoke-Robocopy $sharedSrc (Join-Path $SrcStage "shared") -ExcludeDirs $srcExclude
    Invoke-Robocopy $cartBackendSrc (Join-Path $SrcStage "cart-hub-backend") -ExcludeDirs $srcExclude
    Invoke-Robocopy $pitSrc (Join-Path $SrcStage "pit-agent") -ExcludeDirs ($srcExclude + @("dashboard", "windows"))
    Invoke-Robocopy $debriefSrc (Join-Path $SrcStage "debrief-agent") -ExcludeDirs ($srcExclude + @("player"))

    Write-Host "Staging field-recorder application..."
    $fieldRecorderSrc = Join-Path $RepoRoot "field-recorder"
    if (Test-Path $fieldRecorderSrc) {
        Invoke-Robocopy $fieldRecorderSrc (Join-Path $StageRoot "field-recorder") -ExcludeDirs @("data", "tests", "packaging", "node_modules", ".git")
    }

    Write-Host "Staging Driver Station companion tools..."
    $ToolsStage = Join-Path $StageRoot "tools"
    New-Item -ItemType Directory -Path $ToolsStage -Force | Out-Null
    foreach ($toolFile in @("__init__.py", "ds_log_pusher.py")) {
        $toolSrc = Join-Path (Join-Path $RepoRoot "tools") $toolFile
        if (-not (Test-Path $toolSrc)) {
            throw "Required Driver Station tool file missing: $toolSrc"
        }
        Copy-Item -Path $toolSrc -Destination (Join-Path $ToolsStage $toolFile) -Force
    }

    Write-Host "Staging built frontend assets..."
    $FrontendStage = Join-Path $StageRoot "frontend"
    $CartDist = Join-Path (Join-Path (Join-Path $RepoRoot "cart-hub") "frontend") "dist"
    $PitDist = Join-Path (Join-Path (Join-Path $RepoRoot "pit-agent") "dashboard") "dist"
    $DebriefDist = Join-Path (Join-Path (Join-Path $RepoRoot "debrief-agent") "player") "dist"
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
    if (Test-Path $DebriefDist) {
        $destDebriefDist = Join-Path $FrontendStage "debrief-agent"
        New-Item -ItemType Directory -Path $destDebriefDist -Force | Out-Null
        Copy-Item -Path (Join-Path $DebriefDist "*") -Destination $destDebriefDist -Recurse -Force
    }

    Write-Host "Staging deploy scripts and WinSW configs..."
    $DeployStage = Join-Path $StageRoot "deploy"
    New-Item -ItemType Directory -Path $DeployStage -Force | Out-Null
    $deployExclude = @($ResolvedOut, (Join-Path $ScriptDir "releases"))
    Invoke-Robocopy $ScriptDir $DeployStage -ExcludeDirs $deployExclude
    $RootInstallScript = Join-Path $RepoRoot "install.ps1"
    if (Test-Path $RootInstallScript) {
        Copy-Item -Path $RootInstallScript -Destination (Join-Path $DeployStage "install.ps1") -Force
    }

    if (-not $SkipWheelhouse) {
        Write-Host "Building offline wheelhouse using Python $BuildPythonVersion..."
        $WheelDir = Join-Path $StageRoot "wheelhouse"
        New-Item -ItemType Directory -Path $WheelDir -Force | Out-Null
        & $PythonExe -m pip wheel --wheel-dir $WheelDir --find-links $WheelDir (Join-Path $SrcStage "shared") (Join-Path $SrcStage "cart-hub-backend") (Join-Path $SrcStage "pit-agent") (Join-Path $SrcStage "debrief-agent")
        if ($LASTEXITCODE -ne 0) { throw "pip wheel failed for release packages" }

        # Strip pip/setuptools build artifacts inside staged sources
        Get-ChildItem -Path $SrcStage -Recurse -Depth 2 -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -eq "build" -or $_.Name -like "*.egg-info" } |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }

    $BinFiles = @("rclone.exe", "ffmpeg.exe", "ffprobe.exe", "node.exe", "adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "winsw.exe")
    $BundledBins = @()
    $BinStage = Join-Path $StageRoot "bin"
    New-Item -ItemType Directory -Path $BinStage -Force | Out-Null
    if ($DownloadTools -and $CachedBinDir -and (Test-Path $CachedBinDir)) {
        foreach ($binName in $BinFiles) {
            $candidate = Join-Path $CachedBinDir $binName
            if (Test-Path $candidate) {
                Copy-Item -Path $candidate -Destination (Join-Path $BinStage $binName) -Force
            }
        }
    }
    if ($BinDir -and -not (Test-Path $BinDir)) {
        Write-Warning "-BinDir '$BinDir' does not exist; no -BinDir tool binaries will be overlaid."
    }
    if ($BinDir -and (Test-Path $BinDir)) {
        foreach ($binName in $BinFiles) {
            $candidate = Join-Path $BinDir $binName
            if (Test-Path $candidate) {
                Copy-Item -Path $candidate -Destination (Join-Path $BinStage $binName) -Force
            }
        }
    }
    $ToolAuditSha256 = [ordered]@{}
    foreach ($binName in $BinFiles) {
        $stagedBinPath = Join-Path $BinStage $binName
        if (Test-Path $stagedBinPath) {
            $BundledBins += $binName
            $ToolAuditSha256[$binName] = Get-FileSha256Hex -Path $stagedBinPath
        }
    }
    if ($StagedPythonExe -and (Test-Path $StagedPythonExe)) {
        $ToolAuditSha256["python/python.exe"] = Get-FileSha256Hex -Path $StagedPythonExe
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

    $ManifestObj = [ordered]@{
        version             = $Version
        built_at_utc        = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        git_commit          = $GitSha
        python_bundled      = $PythonBundled
        python_version      = $BuildPythonVersion
        node_bundled        = ($BundledBins -contains "node.exe")
        node_version        = if ($BundledBins -contains "node.exe") { $NodeVersion } else { "" }
        winsw_version       = if ($BundledBins -contains "winsw.exe") { $WinSwVersion } else { "" }
        bundled_bins        = $BundledBins
        tool_sha256         = $ToolAuditSha256
        wheelhouse_included = (-not $SkipWheelhouse)
    }
    $ManifestJson = $ManifestObj | ConvertTo-Json -Depth 4
    [System.IO.File]::WriteAllText((Join-Path $StageRoot "release-manifest.json"), $ManifestJson, (New-Object System.Text.UTF8Encoding($false)))

    $ZipName = "team118-mars-" + $Version + ".zip"
    $ZipPath = Join-Path $ResolvedOut $ZipName
    if (Test-Path $ZipPath) {
        Remove-Item -Path $ZipPath -Force
    }
    Write-Host "Compressing $ZipPath..."
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    # ZipFile::CreateFromDirectory writes "\" separators under .NET Framework (Windows
    # PowerShell 5.1), which violates APPNOTE 4.4.17.1 and breaks "/"-based consumers such
    # as install.ps1's bootstrap extraction and the Python OTA updater. Build the entries
    # explicitly so the archive is conformant no matter which shell runs this build.
    $StageFull = [System.IO.Path]::GetFullPath($StageRoot).TrimEnd([char]92)
    $ZipStream = [System.IO.File]::Open($ZipPath, [System.IO.FileMode]::Create)
    try {
        $Archive = New-Object System.IO.Compression.ZipArchive($ZipStream, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $StagedFiles = Get-ChildItem -Path $StageRoot -Recurse -File -Force
            foreach ($file in $StagedFiles) {
                $RelName = $file.FullName.Substring($StageFull.Length).TrimStart([char]92).Replace([char]92, [char]47)
                $Entry = $Archive.CreateEntry($RelName, [System.IO.Compression.CompressionLevel]::Optimal)
                # ZIP timestamps start at 1980; leave older files at the default (now).
                if ($file.LastWriteTime.Year -ge 1980) {
                    $Entry.LastWriteTime = [System.DateTimeOffset]$file.LastWriteTime
                }
                $EntryStream = $Entry.Open()
                try {
                    $FileStream = [System.IO.File]::OpenRead($file.FullName)
                    try { $FileStream.CopyTo($EntryStream) }
                    finally { $FileStream.Dispose() }
                }
                finally { $EntryStream.Dispose() }
            }
        }
        finally { $Archive.Dispose() }
    }
    finally { $ZipStream.Dispose() }

    $HashHex = Get-FileSha256Hex -Path $ZipPath
    $ShaPath = $ZipPath + ".sha256"
    Set-Content -Path $ShaPath -Value ($HashHex + "  " + $ZipName) -Encoding ASCII

    $ZipSizeMb = [math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
    Write-Host "Release built successfully:" -ForegroundColor Green
    Write-Host "  Package        : $ZipPath ($ZipSizeMb MB)"
    Write-Host "  SHA-256        : $HashHex"
    Write-Host "  Python Bundled : $PythonBundled ($BuildPythonVersion)"
    Write-Host "  Bundled Bins   : $(if ($BundledBins.Count -gt 0) { $BundledBins -join ', ' } else { 'none' })"
}
finally {
    if (Test-Path $StageRoot) {
        Remove-Item -Path $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
