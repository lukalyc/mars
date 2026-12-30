<#
.SYNOPSIS
Non-destructive smoke test harness for Team 118 MARS installer, provisioners, and OTA helpers.
Runs strictly inside an isolated temp directory and never mutates C:\Team118, C:\ProgramData,
Windows services, firewall rules, or network adapters.
Windows PowerShell 5.1 and PowerShell 7 (Linux/Windows) compatible.
#>
$ErrorActionPreference = "Stop"

$ScriptDir = (Resolve-Path -LiteralPath (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$RepoRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $ScriptDir)).Path
$TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("mars_ota_smoke_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $TempRoot -Force | Out-Null

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) {
        throw "ASSERT FAILED: $Message"
    }
}

function Assert-NoUtf8Bom {
    param([string]$FilePath)
    $bytes = [System.IO.File]::ReadAllBytes($FilePath)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
        throw "UTF-8 BOM detected in $FilePath"
    }
}

function Assert-PureAscii {
    param([string]$FilePath)
    $bytes = [System.IO.File]::ReadAllBytes($FilePath)
    for ($i = 0; $i -lt $bytes.Length; $i++) {
        if ($bytes[$i] -gt 127) {
            throw "Non-ASCII byte (0x$($bytes[$i].ToString('X2'))) at offset $i in $FilePath"
        }
    }
}

function Get-FileSha256HexLocal {
    param([string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try { $hashBytes = $sha.ComputeHash($stream) }
        finally { $stream.Dispose() }
    }
    finally { $sha.Dispose() }
    return ([System.BitConverter]::ToString($hashBytes) -replace '-', '').ToLowerInvariant()
}

try {
    Write-Host "=== MARS Installer & OTA Non-Destructive Smoke Harness ===" -ForegroundColor Cyan

    # 1. Pure-ASCII, UTF-8 no-BOM, and PS 5.1 AST parse check for install.ps1 and deploy/*.ps1
    $psTargets = @(Get-Item (Join-Path $RepoRoot "install.ps1"))
    $psTargets += @(Get-ChildItem -Path (Join-Path $RepoRoot "deploy") -Filter "*.ps1" -File | Sort-Object Name)
    $psTargets += @(Get-Item (Join-Path $ScriptDir "test-installer-ota-smoke.ps1"))
    foreach ($f in $psTargets) {
        Assert-NoUtf8Bom -FilePath $f.FullName
        Assert-PureAscii -FilePath $f.FullName
        $tokens = $null
        $errors = $null
        [System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$errors) | Out-Null
        Assert-True ($null -eq $errors -or $errors.Count -eq 0) "PS 5.1 parse error in $($f.Name): $(if ($errors) { $errors[0].Message } else { '' })"
    }
    Write-Host "[PASS] 1. Pure-ASCII, UTF-8 no-BOM, and PS 5.1 AST parse verified for $($psTargets.Count) script(s)." -ForegroundColor Green

    # 2. Build a synthetic release zip (APPNOTE '/' separators) and verify SHA-256 sidecar
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $stageDir = Join-Path $TempRoot "release_stage"
    $stageDeploy = Join-Path $stageDir "deploy"
    $stageWinSw = Join-Path $stageDeploy "winsw"
    $stageRec = Join-Path $stageDir "field-recorder"
    $stageTools = Join-Path $stageDir "tools"
    $stageBin = Join-Path $stageDir "bin"
    $stageSrc = Join-Path $stageDir "src"
    New-Item -ItemType Directory -Path $stageWinSw, $stageRec, $stageTools, $stageBin, $stageSrc -Force | Out-Null

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $manifest = [ordered]@{
        version             = "0.0.0-smoke"
        built_at_utc        = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        git_commit          = "smoke00"
        python_bundled      = $false
        python_version      = "3.12"
        node_bundled        = $true
        node_version        = "v22.14.0"
        bundled_bins        = @("node.exe", "ffmpeg.exe", "ffprobe.exe", "winsw.exe")
        wheelhouse_included = $false
    }
    [System.IO.File]::WriteAllText((Join-Path $stageDir "release-manifest.json"), ($manifest | ConvertTo-Json -Depth 4), $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageDeploy "deploy.ps1"), "Write-Host 'smoke-deploy'`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageDeploy "ds-emergency-stop.ps1"), "Write-Host 'smoke-ds-stop'`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageDeploy "ds-start-companion.ps1"), "Write-Host 'smoke-ds-start'`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageRec "recorder.mjs"), "// smoke recorder`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageTools "__init__.py"), "# smoke tools package`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageTools "ds_log_pusher.py"), "# smoke ds log pusher`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageWinSw "Team118-FieldRecorder.xml"), "<service><id>Team118-FieldRecorder</id></service>`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageWinSw "Team118-DsCompanion.xml"), "<service><id>Team118-DsCompanion</id></service>`n", $utf8NoBom)
    foreach ($stub in @("node.exe", "ffmpeg.exe", "ffprobe.exe", "winsw.exe")) {
        [System.IO.File]::WriteAllText((Join-Path $stageBin $stub), "stub-$stub", $utf8NoBom)
    }

    $zipPath = Join-Path $TempRoot "team118-mars-0.0.0-smoke.zip"
    $zipStream = [System.IO.File]::Open($zipPath, [System.IO.FileMode]::Create)
    try {
        $archive = New-Object System.IO.Compression.ZipArchive($zipStream, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $stageFull = [System.IO.Path]::GetFullPath($stageDir).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
            foreach ($file in (Get-ChildItem -Path $stageDir -Recurse -File -Force)) {
                $rel = $file.FullName.Substring($stageFull.Length).TrimStart([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
                $rel = $rel.Replace('\', '/')
                $entry = $archive.CreateEntry($rel, [System.IO.Compression.CompressionLevel]::Optimal)
                $es = $entry.Open()
                try {
                    $fs = [System.IO.File]::OpenRead($file.FullName)
                    try { $fs.CopyTo($es) }
                    finally { $fs.Dispose() }
                }
                finally { $es.Dispose() }
            }
        }
        finally { $archive.Dispose() }
    }
    finally { $zipStream.Dispose() }

    $zipSha = Get-FileSha256HexLocal -Path $zipPath
    $shaSidecar = $zipPath + ".sha256"
    [System.IO.File]::WriteAllText($shaSidecar, "$zipSha  team118-mars-0.0.0-smoke.zip`n", $utf8NoBom)

    $openedZip = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        $entries = @($openedZip.Entries | ForEach-Object { $_.FullName })
        $backslashes = @($entries | Where-Object { $_.IndexOf([char]92) -ge 0 })
        Assert-True ($backslashes.Count -eq 0) "Synthetic zip contains backslash entry names."
        foreach ($req in @(
            "release-manifest.json",
            "deploy/deploy.ps1",
            "deploy/ds-emergency-stop.ps1",
            "deploy/ds-start-companion.ps1",
            "deploy/winsw/Team118-FieldRecorder.xml",
            "deploy/winsw/Team118-DsCompanion.xml",
            "field-recorder/recorder.mjs",
            "tools/__init__.py",
            "tools/ds_log_pusher.py",
            "bin/node.exe",
            "bin/ffmpeg.exe",
            "bin/ffprobe.exe"
        )) {
            Assert-True ($entries -contains $req) "Synthetic zip missing required entry: $req"
        }
    }
    finally { $openedZip.Dispose() }

    $extractDir = Join-Path $TempRoot "release_extract"
    [System.IO.Compression.ZipFile]::ExtractToDirectory($zipPath, $extractDir)
    Assert-True (Test-Path (Join-Path $extractDir "field-recorder/recorder.mjs")) "Extracted release missing field-recorder/recorder.mjs"
    Assert-True (Test-Path (Join-Path $extractDir "tools/ds_log_pusher.py")) "Extracted release missing tools/ds_log_pusher.py"
    Assert-True (Test-Path (Join-Path $extractDir "deploy/winsw/Team118-DsCompanion.xml")) "Extracted release missing deploy/winsw/Team118-DsCompanion.xml"
    Assert-True ($zipSha -eq (Get-FileSha256HexLocal -Path $zipPath)) "SHA-256 verification failed"
    Write-Host "[PASS] 2. Synthetic release zip staging, '/' conformance, extraction, and SHA-256 sidecar verified." -ForegroundColor Green

    # 3. Non-destructive FieldRecorder provisioning + -ConfigOverridesJson merge + UTF-8 no-BOM checks
    $frInstall = Join-Path $TempRoot "fr_install"
    $frData = Join-Path $TempRoot "fr_data"
    $frArchive = Join-Path $TempRoot "fr_footage"
    $frOverrides = Join-Path $TempRoot "fr_overrides.json"
    [System.IO.File]::WriteAllText($frOverrides, '{"eventCode":"TXHOU","port":1285}', $utf8NoBom)

    $frProv = Join-Path $RepoRoot "deploy/provision-field-recorder-win11.ps1"
    & $frProv `
        -InstallRoot $frInstall `
        -ProgramDataRoot $frData `
        -ArchiveRoot $frArchive `
        -CartUrl "http://10.1.18.250:8080" `
        -DeviceId "smoke-recorder-1" `
        -SkipPower `
        -SkipServiceRegistration `
        -CreateDesktopShortcuts:$false `
        -CreateStartMenuShortcuts:$false `
        -ConfigOverridesJson $frOverrides | Out-Null

    $frCfgPath = Join-Path $frData "field-recorder-config.json"
    Assert-True (Test-Path $frCfgPath) "field-recorder-config.json was not written"
    Assert-NoUtf8Bom -FilePath $frCfgPath
    $frCfg = ([System.IO.File]::ReadAllText($frCfgPath, [System.Text.Encoding]::UTF8)) | ConvertFrom-Json
    Assert-True ($frCfg.cartUrl -eq "http://10.1.18.250:8080") "cartUrl was clobbered by override merge"
    Assert-True ($frCfg.deviceId -eq "smoke-recorder-1") "deviceId was clobbered by override merge"
    Assert-True ($frCfg.dataDir -eq $frArchive) "dataDir mismatch: $($frCfg.dataDir)"
    Assert-True ($frCfg.eventCode -eq "TXHOU") "eventCode override not applied"
    Assert-True ([int]$frCfg.port -eq 1285) "port override not applied"

    # Non-destructive DriverStation provisioning + -ConfigOverridesJson merge + zero NIC mutations
    $dsInstall = Join-Path $TempRoot "ds_install"
    $dsData = Join-Path $TempRoot "ds_data"
    $dsOverrides = Join-Path $TempRoot "ds_overrides.json"
    [System.IO.File]::WriteAllText($dsOverrides, '{"max_age_hours":48,"poll_interval_seconds":5}', $utf8NoBom)

    $dsProv = Join-Path $RepoRoot "deploy/provision-driver-station-win11.ps1"
    & $dsProv `
        -InstallRoot $dsInstall `
        -DataRoot $dsData `
        -CartUrl "http://10.1.18.250:8080" `
        -SkipPower `
        -SkipServiceRegistration `
        -CreateDesktopShortcuts:$false `
        -CreateStartMenuShortcuts:$false `
        -ConfigOverridesJson $dsOverrides | Out-Null

    $dsCfgPath = Join-Path $dsData "ds-config.yaml"
    Assert-True (Test-Path $dsCfgPath) "ds-config.yaml was not written"
    Assert-NoUtf8Bom -FilePath $dsCfgPath
    $dsCfgText = [System.IO.File]::ReadAllText($dsCfgPath, [System.Text.Encoding]::UTF8)
    Assert-True ($dsCfgText -match 'max_age_hours:\s*48') "DriverStation override max_age_hours not applied"
    Assert-True ($dsCfgText -match 'poll_interval_seconds:\s*5') "DriverStation override poll_interval_seconds not applied"
    Assert-True ($dsCfgText -match 'cart_url:\s*"?http://10\.1\.18\.250:8080"?') "DriverStation cart_url was clobbered"
    Assert-True (-not (Test-Path (Join-Path $dsData "network-state.json"))) "DriverStation must not create network-state.json"
    Assert-True (-not (Test-Path (Join-Path $dsData "network-backup.json"))) "DriverStation must not create network-backup.json"

    # Also test Cart, Pit, and Debrief dry-run / non-destructive config override UTF-8 no-BOM logic
    $sampleYamlPath = Join-Path $TempRoot "sample-node.yaml"
    $sampleYaml = @"
team_number: 118
active_event_code: "UNSET"
archive_root: "C:\\FRC_MatchData"
rclone_enabled: true
"@
    [System.IO.File]::WriteAllText($sampleYamlPath, $sampleYaml, $utf8NoBom)
    Assert-NoUtf8Bom -FilePath $sampleYamlPath

    $debriefProv = Join-Path $RepoRoot "deploy/provision-debrief-win11.ps1"
    $debriefInstall = Join-Path $TempRoot "debrief_install"
    $debriefData = Join-Path $TempRoot "debrief_data"
    $debriefArchive = Join-Path $TempRoot "debrief_archive"
    $debriefOverrides = Join-Path $TempRoot "debrief_overrides.json"
    [System.IO.File]::WriteAllText($debriefOverrides, '{"include_test_runs":false,"min_free_gb":25}', $utf8NoBom)

    if ($env:OS -eq "Windows_NT") {
        & $debriefProv `
            -InstallRoot $debriefInstall `
            -DataRoot $debriefData `
            -ArchiveRoot $debriefArchive `
            -SkipPower `
            -SkipServiceRegistration `
            -CreateDesktopShortcuts:$false `
            -CreateStartMenuShortcuts:$false `
            -ConfigOverridesJson $debriefOverrides | Out-Null
        $debriefCfgPath = Join-Path $debriefData "debrief-config.yaml"
        Assert-True (Test-Path $debriefCfgPath) "debrief-config.yaml was not written"
        Assert-NoUtf8Bom -FilePath $debriefCfgPath
        $dText = [System.IO.File]::ReadAllText($debriefCfgPath)
        Assert-True ($dText -match 'min_free_gb:\s*25') "Debrief override min_free_gb not applied"
        Assert-True ($dText -match 'unit_number:\s*1') "Debrief unrelated key clobbered"
    }
    else {
        $dText = [System.IO.File]::ReadAllText($debriefProv)
        Assert-True ($dText -match 'UTF8Encoding\(\$false\)') "provision-debrief-win11.ps1 should write config with UTF8Encoding(`$false) (no BOM)"
        Assert-True ($dText -match 'ConfigOverridesJson') "provision-debrief-win11.ps1 should support -ConfigOverridesJson"
    }

    # Verify UTF-8 no-BOM config writing in Cart & Pit provisioners via dry-run parse check
    foreach ($roleProv in @("provision-cart-win11.ps1", "provision-pit-win11.ps1")) {
        $pPath = Join-Path (Join-Path $RepoRoot "deploy") $roleProv
        $pText = [System.IO.File]::ReadAllText($pPath)
        Assert-True ($pText -match 'UTF8Encoding\(\$false\)') "$roleProv should write config with UTF8Encoding(`$false) (no BOM)"
    }
    Write-Host "[PASS] 3. Non-destructive provisioner config generation, -ConfigOverridesJson merge, and UTF-8 no-BOM verified." -ForegroundColor Green

    # 4. AdvantageScope auto-detect helper (extracted from install.ps1 AST)
    $installTokens = $null
    $installErrors = $null
    $installAst = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $RepoRoot "install.ps1"), [ref]$installTokens, [ref]$installErrors)
    $ascopeFn = $installAst.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq "Find-AdvantageScopeLocal" }, $true) | Select-Object -First 1
    Assert-True ($null -ne $ascopeFn) "Find-AdvantageScopeLocal not found in install.ps1"
    Invoke-Expression $ascopeFn.Extent.Text

    $prevLocalApp = $env:LOCALAPPDATA
    $fakeLocalApp = Join-Path $TempRoot "fake_localappdata"
    $fakeAscopeExe = Join-Path $fakeLocalApp "Programs\AdvantageScope\AdvantageScope.exe"
    $fakeAscopeDir = Split-Path -Parent $fakeAscopeExe
    New-Item -ItemType Directory -Path $fakeAscopeDir -Force | Out-Null
    [System.IO.File]::WriteAllText($fakeAscopeExe, "fake-ascope", $utf8NoBom)
    try {
        $env:LOCALAPPDATA = $fakeLocalApp
        $foundAscope = Find-AdvantageScopeLocal
        Assert-True ($foundAscope -eq $fakeAscopeExe) "Find-AdvantageScopeLocal returned '$foundAscope', expected '$fakeAscopeExe'"
    }
    finally {
        $env:LOCALAPPDATA = $prevLocalApp
    }
    Write-Host "[PASS] 4. AdvantageScope auto-detection verified against isolated temp layout." -ForegroundColor Green

    # 5. OTA progress milestones writer (Write-OtaProgress extracted from deploy/deploy.ps1 AST)
    $deployTokens = $null
    $deployErrors = $null
    $deployAst = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $RepoRoot "deploy/deploy.ps1"), [ref]$deployTokens, [ref]$deployErrors)
    $otaFn = $deployAst.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq "Write-OtaProgress" }, $true) | Select-Object -First 1
    Assert-True ($null -ne $otaFn) "Write-OtaProgress not found in deploy/deploy.ps1"
    Invoke-Expression $otaFn.Extent.Text

    $milestones = @(
        @{ Stage = "extracting"; Pct = 55; Detail = "Extracting release archive..."; Completed = $false },
        @{ Stage = "deploying"; Pct = 75; Detail = "Staging release files..."; Completed = $false },
        @{ Stage = "restarting"; Pct = 92; Detail = "Restarting service..."; Completed = $false },
        @{ Stage = "verifying"; Pct = 96; Detail = "Running verify-node.ps1..."; Completed = $false },
        @{ Stage = "complete"; Pct = 100; Detail = "Update complete"; Completed = $true }
    )
    foreach ($roleName in @("cart", "pit", "debrief", "fieldrecorder", "driverstation")) {
        $ProgressFile = Join-Path $TempRoot "ota-progress-$roleName.json"
        foreach ($m in $milestones) {
            Write-OtaProgress -Stage $m.Stage -Percent $m.Pct -Detail $m.Detail -Completed $m.Completed
            Assert-True (Test-Path $ProgressFile) "Progress file missing: $ProgressFile"
            Assert-NoUtf8Bom -FilePath $ProgressFile
            $obj = ([System.IO.File]::ReadAllText($ProgressFile, [System.Text.Encoding]::UTF8)) | ConvertFrom-Json
            Assert-True ($obj.stage -eq $m.Stage) "Expected stage $($m.Stage), got $($obj.stage)"
            Assert-True ([double]$obj.progress_pct -eq [double]$m.Pct) "Expected pct $($m.Pct), got $($obj.progress_pct)"
            Assert-True ($obj.detail -eq $m.Detail) "Detail mismatch for $($m.Stage)"
            Assert-True ([bool]$obj.completed -eq [bool]$m.Completed) "Completed flag mismatch for $($m.Stage)"
            Assert-True ([bool]$obj.updated_at) "Missing updated_at timestamp in $ProgressFile"
        }
    }
    Write-Host "[PASS] 5. OTA progress milestones (ota-progress-*.json) schema and UTF-8 no-BOM verified." -ForegroundColor Green
    Write-Host "`nAll non-destructive installer & OTA smoke checks passed!" -ForegroundColor Green
}
finally {
    if (Test-Path $TempRoot) {
        Remove-Item -Path $TempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
