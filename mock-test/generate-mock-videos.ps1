<#
.SYNOPSIS
Generates realistic-sized mock field-side match video (.mp4) files on a USB drive
(e.g. D:\FRCMatchVideo\) for testing Team 118 Cart Hub field-video auto-ingest,
progress bars, match pairing, and "Pick Different Clip" overrides.

Leaves all other folders on the USB drive (such as existing folders) untouched.

Examples:
  # Create 1 fresh 25 MB clip on D:\FRCMatchVideo\ (auto-pulled immediately)
  powershell -ExecutionPolicy Bypass -File .\mock-test\generate-mock-videos.ps1

  # Create a realistic 300 MB match clip to test transfer speed & cable-yank recovery
  powershell -ExecutionPolicy Bypass -File .\mock-test\generate-mock-videos.ps1 -SizeMB 300

  # Create 1 fresh clip + 1 older clip (2 hours old) to test recency filtering & Pick Different Clip
  powershell -ExecutionPolicy Bypass -File .\mock-test\generate-mock-videos.ps1 -SizeMB 25 -IncludeOldClip

  # Mimic a GoPro SD card folder layout (D:\DCIM\100GOPRO\GH01xxxx.MP4)
  powershell -ExecutionPolicy Bypass -File .\mock-test\generate-mock-videos.ps1 -GoProLayout -Count 2

  # Wipe only the mock video folder before generating fresh clips
  powershell -ExecutionPolicy Bypass -File .\mock-test\generate-mock-videos.ps1 -ClearExisting
#>
param(
    [ValidatePattern("^[A-Za-z]$")]
    [string]$DriveLetter = "D",
    [int]$Count = 1,
    [int]$SizeMB = 25,
    [int]$AgeMinutes = 0,
    [string]$Folder = "FRCMatchVideo",
    [switch]$GoProLayout,
    [switch]$IncludeOldClip,
    [switch]$ClearExisting
)

$ErrorActionPreference = "Stop"

$DriveRoot = "$($DriveLetter.ToUpper()):\"
if (-not (Test-Path $DriveRoot)) {
    throw "Drive $DriveRoot is not mounted. Plug in your USB drive and try again."
}

if (Test-Path (Join-Path $DriveRoot ".frc-shuttle.json")) {
    Write-Warning "$DriveRoot has a .frc-shuttle.json marker! Cart Hub treats Shuttle drives separately and will NOT pull field videos from them."
    Write-Warning "Remove $DriveRoot.frc-shuttle.json or use a different USB drive for field video testing."
}

if ($GoProLayout -and $Folder -eq "FRCMatchVideo") {
    $Folder = "DCIM\100GOPRO"
}

$TargetDir = Join-Path $DriveRoot $Folder
if ($ClearExisting -and (Test-Path $TargetDir)) {
    Write-Host "Clearing existing mock videos in $TargetDir..." -ForegroundColor Yellow
    Remove-Item -Path (Join-Path $TargetDir "*") -Force -ErrorAction SilentlyContinue
}
if (-not (Test-Path $TargetDir)) {
    New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
}

function Write-MockMp4 {
    param(
        [string]$FilePath,
        [int]$Megabytes,
        [datetime]$Timestamp
    )
    # Minimal valid ISO BMFF / MP4 ftyp header + random 1 MB chunks (unique SHA-256 per file)
    [byte[]]$header = @(
        0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70,
        0x6D, 0x70, 0x34, 0x32, 0x00, 0x00, 0x00, 0x00,
        0x6D, 0x70, 0x34, 0x32, 0x69, 0x73, 0x6F, 0x6D
    )
    $totalBytes = [int64]$Megabytes * 1024 * 1024
    $chunkSize = 1024 * 1024
    $buf = New-Object byte[] $chunkSize
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()

    $fs = [System.IO.File]::Open($FilePath, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write)
    try {
        $fs.Write($header, 0, $header.Length)
        $remaining = [Math]::Max([int64]0, $totalBytes - $header.Length)
        # Randomize first chunk + mix a few bytes per subsequent chunk so writes stay fast even for 400 MB files
        $rng.GetBytes($buf)
        $chunkIdx = 0
        while ($remaining -gt 0) {
            $toWrite = [int][Math]::Min($remaining, [int64]$chunkSize)
            # Vary first 16 bytes each megabyte so every chunk & file has distinct content/SHA-256
            $tag = [BitConverter]::GetBytes($chunkIdx)
            [Array]::Copy($tag, 0, $buf, 0, 4)
            $fs.Write($buf, 0, $toWrite)
            $remaining -= $toWrite
            $chunkIdx++
        }
    }
    finally {
        $fs.Dispose()
        $rng.Dispose()
    }

    (Get-Item $FilePath).LastWriteTime = $Timestamp
    $actualMB = [Math]::Round((Get-Item $FilePath).Length / 1MB, 1)
    Write-Host ("  [+] {0} ({1} MB, mtime: {2})" -f $FilePath, $actualMB, $Timestamp.ToString("yyyy-MM-dd HH:mm:ss")) -ForegroundColor Green
}

Write-Host "`nGenerating mock field video(s) in $TargetDir ..." -ForegroundColor Cyan

$baseTime = (Get-Date).AddMinutes(-$AgeMinutes)
for ($i = 0; $i -lt $Count; $i++) {
    $ts = $baseTime.AddSeconds(-($Count - 1 - $i) * 5)
    if ($GoProLayout) {
        $num = Get-Random -Minimum 1000 -Maximum 9999
        $name = "GH01$num.MP4"
    } else {
        $name = "VID_$($ts.ToString('yyyyMMdd_HHmmss')).mp4"
    }
    Write-MockMp4 -FilePath (Join-Path $TargetDir $name) -Megabytes $SizeMB -Timestamp $ts
}

if ($IncludeOldClip) {
    $oldTs = (Get-Date).AddMinutes(-120)
    $oldName = if ($GoProLayout) { "GH010001_OLD.MP4" } else { "VID_$($oldTs.ToString('yyyyMMdd_HHmmss'))_OLD.mp4" }
    Write-MockMp4 -FilePath (Join-Path $TargetDir $oldName) -Megabytes ([Math]::Min($SizeMB, 10)) -Timestamp $oldTs
}

Write-Host "`nDone! Plug $DriveRoot into the Cart laptop (or wait ~2s if already plugged in) to watch Field Video ingest into Active Match or Staged Triage." -ForegroundColor Cyan
