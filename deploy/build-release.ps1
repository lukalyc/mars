<#
.SYNOPSIS
Builds a versioned, self-contained, offline-capable Team 118 Windows 11 release zip + SHA-256 checksum.
Supports bundling a standalone Python 3.12 runtime and WinSW so target machines require zero prerequisites.
Windows PowerShell 5.1 compatible.
#>
param(
    [ValidatePattern('^[0-9A-Za-z._-]+$')]
    [string]$Version = "0.1.0",
    [string]$OutputDir = ".\releases",
    [switch]$SkipFrontendBuild,
    [switch]$SkipWheelhouse,
    [switch]$DownloadTools,
    [switch]$SkipPythonBundle,
    [string]$BinDir = "",
    [string]$PythonRuntimeDir = "",
    [string]$ToolsCacheDir = ".\.build-cache"
)

$ErrorActionPreference = "Stop"

# Pinned self-contained Windows x64 toolchain versions
$WinSwVersion = "v2.12.0"
$WinSwUrl = "https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW-x64.exe"
$PythonStandaloneTag = "20261201"
$PythonStandaloneVersion = "3.12.16"
$PythonStandaloneFile = "cpython-3.12.16+20261201-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
$PythonStandaloneUrl = "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
$FfmpegUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
$PlatformToolsUrl = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
$RcloneVersion = "v1.69.1"
$RcloneUrl = "https://downloads.rclone.org/$RcloneVersion/rclone-$RcloneVersion-windows-amd64.zip"

# Resolve all paths to absolute form up front. Relative paths in this script are
# anchored to the repo root, never to the caller's current directory: anchoring
# -OutputDir to the CWD lets the stage dir land inside a source directory that is
# later robocopy'd, which makes robocopy copy its own output forever.
$ScriptDir = (Resolve-Path -LiteralPath (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$RepoRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $ScriptDir)).Path

foreach ($pName in @("OutputDir", "BinDir", "PythonRuntimeDir", "ToolsCacheDir")) {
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

function Invoke-DownloadFile {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][string]$DestPath
    )
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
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
        Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing -Headers @{ "User-Agent" = "Team118-BuildRelease" }
    }
    finally {
        $ProgressPreference = $prevProgress
    }
    Move-Item -Path $tmp -Destination $DestPath -Force
}

function Install-CachedZipTool {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][string]$CacheDir,
        [Parameter(Mandatory = $true)][string]$DestBinDir,
        [Parameter(Mandatory = $true)][string[]]$FileNames
    )
    $allPresent = $true
    foreach ($f in $FileNames) {
        if (-not (Test-Path (Join-Path $DestBinDir $f))) {
            $allPresent = $false
            break
        }
    }
    if ($allPresent) { return }

    $tmpZip = Join-Path $CacheDir ("tmp-" + [guid]::NewGuid().ToString("N") + ".zip")
    $tmpExtract = Join-Path $CacheDir ("tmp-" + [guid]::NewGuid().ToString("N"))
    try {
        Invoke-DownloadFile -Url $Url -DestPath $tmpZip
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
    foreach ($feDir in @($cartFrontend, $pitDashboard)) {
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
    (Join-Path (Join-Path $RepoRoot "cart-hub") "frontend"),
    (Join-Path (Join-Path $RepoRoot "pit-agent") "dashboard")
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
        if (-not (Test-Path $ToolsCacheDir)) {
            New-Item -ItemType Directory -Path $ToolsCacheDir -Force | Out-Null
        }
        $CachedBinDir = Join-Path $ToolsCacheDir "bin"
        if (-not (Test-Path $CachedBinDir)) {
            New-Item -ItemType Directory -Path $CachedBinDir -Force | Out-Null
        }
        $cachedWinSw = Join-Path $CachedBinDir "winsw.exe"
        if (-not (Test-Path $cachedWinSw)) {
            Invoke-DownloadFile -Url $WinSwUrl -DestPath $cachedWinSw
        }
        Install-CachedZipTool -Url $FfmpegUrl -CacheDir $ToolsCacheDir -DestBinDir $CachedBinDir -FileNames @("ffmpeg.exe")
        Install-CachedZipTool -Url $PlatformToolsUrl -CacheDir $ToolsCacheDir -DestBinDir $CachedBinDir -FileNames @("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll")
        Install-CachedZipTool -Url $RcloneUrl -CacheDir $ToolsCacheDir -DestBinDir $CachedBinDir -FileNames @("rclone.exe")

        if (-not $SkipPythonBundle -and -not $PythonRuntimeDir) {
            $cachedPyArchive = Join-Path $ToolsCacheDir $PythonStandaloneFile
            if (-not (Test-Path $cachedPyArchive)) {
                Invoke-DownloadFile -Url $PythonStandaloneUrl -DestPath $cachedPyArchive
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
        $BundledPythonVersion = (& $StagedPythonExe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')").Trim()
    }

    $PythonExe = Resolve-PythonExe -PreferredExe $StagedPythonExe
    Write-Host "Using Python interpreter: $PythonExe"
    $BuildPythonVersion = (& $PythonExe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')").Trim()
    if (-not $BundledPythonVersion -and $PythonBundled) {
        $BundledPythonVersion = $BuildPythonVersion
    }

    Write-Host "Staging Python packages..."
    $SrcStage = Join-Path $StageRoot "src"
    New-Item -ItemType Directory -Path $SrcStage -Force | Out-Null

    $sharedSrc = Join-Path $RepoRoot "shared"
    $cartBackendSrc = Join-Path (Join-Path $RepoRoot "cart-hub") "backend"
    $pitSrc = Join-Path $RepoRoot "pit-agent"

    $srcExclude = @("__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", "tests", "build", "dist", "*.egg-info")
    Invoke-Robocopy $sharedSrc (Join-Path $SrcStage "shared") -ExcludeDirs $srcExclude
    Invoke-Robocopy $cartBackendSrc (Join-Path $SrcStage "cart-hub-backend") -ExcludeDirs $srcExclude
    Invoke-Robocopy $pitSrc (Join-Path $SrcStage "pit-agent") -ExcludeDirs ($srcExclude + @("dashboard", "windows"))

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
        & $PythonExe -m pip wheel --wheel-dir $WheelDir --find-links $WheelDir (Join-Path $SrcStage "shared") (Join-Path $SrcStage "cart-hub-backend") (Join-Path $SrcStage "pit-agent")
        if ($LASTEXITCODE -ne 0) { throw "pip wheel failed for release packages" }

        # Strip pip/setuptools build artifacts inside staged sources
        Get-ChildItem -Path $SrcStage -Recurse -Depth 2 -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -eq "build" -or $_.Name -like "*.egg-info" } |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }

    $BinFiles = @("rclone.exe", "ffmpeg.exe", "adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "winsw.exe")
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
    foreach ($binName in $BinFiles) {
        if (Test-Path (Join-Path $BinStage $binName)) {
            $BundledBins += $binName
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

    $ManifestObj = [ordered]@{
        version             = $Version
        built_at_utc        = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        git_commit          = $GitSha
        python_bundled      = $PythonBundled
        python_version      = $BuildPythonVersion
        winsw_version       = if ($BundledBins -contains "winsw.exe") { $WinSwVersion } else { "" }
        bundled_bins        = $BundledBins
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

    $Sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $HashStream = [System.IO.File]::OpenRead($ZipPath)
        try {
            $HashBytes = $Sha256.ComputeHash($HashStream)
        }
        finally {
            $HashStream.Dispose()
        }
    }
    finally {
        $Sha256.Dispose()
    }
    $HashHex = ([System.BitConverter]::ToString($HashBytes) -replace '-', '').ToLowerInvariant()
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
