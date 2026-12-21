param([string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $root 'dist' }
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$destination = Join-Path $OutputDirectory ('Robonauts-Field-Recorder-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.zip')
$source = @('Start-Recorder.cmd', 'package.json', 'config.example.json', 'recorder.mjs', 'recorder', 'README.md') | ForEach-Object { Join-Path $root $_ }
Compress-Archive -LiteralPath $source -DestinationPath $destination -CompressionLevel Optimal
Write-Output $destination
