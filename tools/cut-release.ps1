<#
.SYNOPSIS
Maintainer helper to cut and publish an official tagged Team 118 GitHub Release.
Runs local lint/tests + PowerShell syntax checks, updates package versions,
commits the version bump, creates annotated tag vX.Y.Z, and pushes to origin
to trigger .github/workflows/release.yml.
Windows PowerShell 5.1 compatible.
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z._-]+)?$')]
    [string]$Version,
    [switch]$SkipChecks,
    [switch]$AllowDirty,
    [switch]$Push,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$ScriptDir = (Resolve-Path -LiteralPath (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$RepoRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $ScriptDir)).Path
$Tag = "v$Version"

Push-Location $RepoRoot
try {
    Write-Host "=== Team 118 Release Helper ($Tag) ===" -ForegroundColor Cyan

    # 1. Check git working tree
    $dirty = (& git status --porcelain)
    if ($LASTEXITCODE -ne 0) { throw "git status failed (exit $LASTEXITCODE)." }
    if ($dirty -and -not $AllowDirty) {
        Write-Host "Working tree has uncommitted changes:" -ForegroundColor Yellow
        $dirty | ForEach-Object { Write-Host "  $_" }
        throw "Commit or stash changes first (or re-run with -AllowDirty)."
    }

    # Check tag doesn't already exist
    $existingTag = (& git tag -l $Tag)
    if ($LASTEXITCODE -ne 0) { throw "git tag lookup failed (exit $LASTEXITCODE)." }
    if ($existingTag) {
        throw "Git tag '$Tag' already exists! Choose a higher version."
    }

    # 2. Local quality checks
    if (-not $SkipChecks) {
        Write-Host "`n[1/4] Validating PowerShell 5.1 script syntax..." -ForegroundColor Cyan
        $psFiles = Get-ChildItem -Path $RepoRoot -Recurse -Filter "*.ps1" | Where-Object {
            $_.FullName -notmatch "[\\/]node_modules[\\/]|[\\/]\.build-cache[\\/]|[\\/]releases[\\/]"
        }
        foreach ($f in $psFiles) {
            $tokens = $null
            $errs = $null
            [System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$errs) | Out-Null
            if ($errs -and $errs.Count -gt 0) {
                throw "PowerShell syntax error in $($f.FullName) line $($errs[0].Extent.StartLineNumber): $($errs[0].Message)"
            }
        }
        Write-Host "  [OK] All $($psFiles.Count) PowerShell scripts parsed cleanly." -ForegroundColor Green

        # The LAN addressing policy decides whether a station keeps its internet, so its
        # decision ladder is exercised against stubbed adapters before anything is tagged.
        $lanPolicyTest = Join-Path $ScriptDir "test-lan-policy.ps1"
        if (Test-Path $lanPolicyTest) {
            Write-Host "[1b/4] Running LAN addressing policy test..." -ForegroundColor Cyan
            & powershell -NoProfile -ExecutionPolicy Bypass -File $lanPolicyTest
            if ($LASTEXITCODE -ne 0) { throw "LAN addressing policy test failed." }
        }

        $condaPy = Join-Path $env:USERPROFILE ".conda\envs\mars\python.exe"
        if (-not (Test-Path $condaPy)) {
            $condaPy = Join-Path $env:USERPROFILE ".conda\envs\pit-advantagescope\python.exe"
        }
        $pyExe = if (Test-Path $condaPy) { $condaPy } else { (Get-Command python -ErrorAction SilentlyContinue).Source }
        if ($pyExe) {
            Write-Host "[2/4] Running ruff & pytest..." -ForegroundColor Cyan
            & $pyExe -m ruff check shared cart-hub/backend pit-agent debrief-agent tools tests e2e
            if ($LASTEXITCODE -ne 0) { throw "ruff check failed." }
            & $pyExe -m pytest shared/tests cart-hub/backend/tests pit-agent/tests debrief-agent/tests tests -q
            if ($LASTEXITCODE -ne 0) { throw "pytest failed." }
            Write-Host "  [OK] Python lint and tests passed." -ForegroundColor Green
        }
        else {
            Write-Warning "Python not found locally; skipping local pytest (GitHub Actions will still enforce it)."
        }

        Write-Host "[2b/4] Verifying shared UI theme parity and frontend builds..." -ForegroundColor Cyan
        $npmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
        if ($null -eq $npmCmd) { $npmCmd = Get-Command npm -ErrorAction SilentlyContinue }
        if ($null -eq $npmCmd) {
            throw "npm not found on PATH; install Node.js 20+ to verify frontend builds (or pass -SkipChecks)."
        }
        foreach ($sharedAsset in @("index.css", "sky.ts")) {
            $cartAsset = Join-Path $RepoRoot ("cart-hub\frontend\src\$sharedAsset".Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            $pitAsset = Join-Path $RepoRoot ("pit-agent\dashboard\src\$sharedAsset".Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            $cartBytes = [System.IO.File]::ReadAllBytes($cartAsset)
            $pitBytes = [System.IO.File]::ReadAllBytes($pitAsset)
            if (-not [System.Linq.Enumerable]::SequenceEqual($cartBytes, $pitBytes)) {
                throw "Shared UI theme mismatch: cart-hub/frontend/src/$sharedAsset differs from pit-agent/dashboard/src/$sharedAsset"
            }
        }
        foreach ($sharedUiRel in @(
            "shared-ui\theme.css",
            "shared-ui\sky.ts",
            "shared-ui\matchLabel.ts",
            "shared-ui\springCore.ts",
            "shared-ui\assets\team-118-mark.svg"
        )) {
            $sharedUiPath = Join-Path $RepoRoot ($sharedUiRel.Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            if (-not (Test-Path -LiteralPath $sharedUiPath -PathType Leaf)) {
                $displayRel = $sharedUiRel.Replace('\', '/')
                throw "Missing shared UI file: $displayRel"
            }
        }
        foreach ($feRel in @("cart-hub\frontend", "pit-agent\dashboard", "debrief-agent\player")) {
            $feDir = Join-Path $RepoRoot ($feRel.Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            Push-Location $feDir
            try {
                if (-not (Test-Path (Join-Path $feDir "node_modules"))) {
                    & $npmCmd.Source ci
                    if ($LASTEXITCODE -ne 0) { throw "npm ci failed in $feRel." }
                }
                & $npmCmd.Source run build
                if ($LASTEXITCODE -ne 0) { throw "npm run build failed in $feRel." }
            }
            finally {
                Pop-Location
            }
        }
        $webPortalDir = Join-Path $RepoRoot ("web-portal".Replace('\', [System.IO.Path]::DirectorySeparatorChar))
        Push-Location $webPortalDir
        try {
            if (-not (Test-Path (Join-Path $webPortalDir "node_modules"))) {
                & $npmCmd.Source ci
                if ($LASTEXITCODE -ne 0) { throw "npm ci failed in web-portal." }
            }
            & $npmCmd.Source run test:api
            if ($LASTEXITCODE -ne 0) { throw "npm run test:api failed in web-portal." }
            & $npmCmd.Source run build
            if ($LASTEXITCODE -ne 0) { throw "npm run build failed in web-portal." }
        }
        finally {
            Pop-Location
        }
        $fieldRecorderDir = Join-Path $RepoRoot "field-recorder"
        Push-Location $fieldRecorderDir
        try {
            & $npmCmd.Source run check
            if ($LASTEXITCODE -ne 0) { throw "npm run check failed in field-recorder." }
            & $npmCmd.Source test
            if ($LASTEXITCODE -ne 0) { throw "npm test failed in field-recorder." }
        }
        finally {
            Pop-Location
        }
        Write-Host "  [OK] Frontend, Web Portal, and Field Recorder checks/builds passed." -ForegroundColor Green
    }

    # 3. Sync version across package manifests
    Write-Host "`n[3/4] Updating version to $Version in package manifests..." -ForegroundColor Cyan
    $pyprojects = @(
        "shared\pyproject.toml",
        "cart-hub\backend\pyproject.toml",
        "pit-agent\pyproject.toml",
        "debrief-agent\pyproject.toml"
    )
    $pkgJsons = @(
        "cart-hub\frontend\package.json",
        "pit-agent\dashboard\package.json",
        "debrief-agent\player\package.json",
        "field-recorder\package.json",
        "web-portal\package.json"
    )
    $pyInits = @(
        "cart-hub\backend\cart_hub\__init__.py",
        "pit-agent\pit_agent\__init__.py",
        "debrief-agent\debrief_agent\__init__.py"
    )
    $buildScripts = @(
        "deploy\build-release.ps1"
    )

    if (-not $DryRun) {
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        foreach ($rel in $pyprojects) {
            $full = Join-Path $RepoRoot ($rel.Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            if (-not (Test-Path $full)) { throw "Missing version target: $rel" }
            $content = [System.IO.File]::ReadAllText($full)
            $pattern = '(?m)^version\s*=\s*"[^"]+"'
            if (-not [regex]::IsMatch($content, $pattern)) { throw "Version pattern did not match in $rel" }
            $updated = [regex]::Replace($content, $pattern, "version = `"$Version`"", 1)
            [System.IO.File]::WriteAllText($full, $updated, $utf8NoBom)
            Write-Host "  Updated $rel"
        }
        foreach ($rel in $pkgJsons) {
            $full = Join-Path $RepoRoot ($rel.Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            if (-not (Test-Path $full)) { throw "Missing version target: $rel" }
            $content = [System.IO.File]::ReadAllText($full)
            $pattern = '(?m)^(\s*"version"\s*:\s*)"[^"]+"'
            if (-not [regex]::IsMatch($content, $pattern)) { throw "Version pattern did not match in $rel" }
            $updated = [regex]::Replace($content, $pattern, "`${1}`"$Version`"", 1)
            [System.IO.File]::WriteAllText($full, $updated, $utf8NoBom)
            Write-Host "  Updated $rel"
        }
        foreach ($rel in $pyInits) {
            $full = Join-Path $RepoRoot ($rel.Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            if (-not (Test-Path $full)) { throw "Missing version target: $rel" }
            $content = [System.IO.File]::ReadAllText($full)
            $pattern = '(?m)^(__version__\s*=\s*)"[^"]+"'
            if (-not [regex]::IsMatch($content, $pattern)) { throw "__version__ pattern did not match in $rel" }
            $updated = [regex]::Replace($content, $pattern, "`${1}`"$Version`"", 1)
            [System.IO.File]::WriteAllText($full, $updated, $utf8NoBom)
            Write-Host "  Updated $rel"
        }
        foreach ($rel in $buildScripts) {
            $full = Join-Path $RepoRoot ($rel.Replace('\', [System.IO.Path]::DirectorySeparatorChar))
            if (-not (Test-Path $full)) { throw "Missing version target: $rel" }
            $content = [System.IO.File]::ReadAllText($full)
            $pattern = '(?m)^(\s*\[string\]\$Version\s*=\s*)"[^"]+"'
            if (-not [regex]::IsMatch($content, $pattern)) { throw "Version default pattern did not match in $rel" }
            $updated = [regex]::Replace($content, $pattern, "`${1}`"$Version`"", 1)
            [System.IO.File]::WriteAllText($full, $updated, $utf8NoBom)
            Write-Host "  Updated $rel"
        }
    }
    else {
        Write-Host "  [DRY-RUN] Would update versions to $Version in pyproject.toml, package.json, __init__.py, and deploy\build-release.ps1." -ForegroundColor Yellow
    }

    # 4. Commit, tag, and push
    Write-Host "`n[4/4] Creating annotated git tag $Tag..." -ForegroundColor Cyan
    if ($DryRun) {
        Write-Host "  [DRY-RUN] Would commit version bump, tag $Tag, and push to origin." -ForegroundColor Yellow
        exit 0
    }

    $changedManifests = @()
    foreach ($rel in ($pyprojects + $pkgJsons + $pyInits + $buildScripts)) {
        $gitRel = $rel.Replace('\', '/')
        $st = (& git status --porcelain $gitRel)
        if ($LASTEXITCODE -ne 0) { throw "git status failed for $gitRel (exit $LASTEXITCODE)." }
        if ($st) { $changedManifests += $gitRel }
    }
    if ($changedManifests.Count -gt 0) {
        & git add $changedManifests
        if ($LASTEXITCODE -ne 0) { throw "git add failed (exit $LASTEXITCODE)." }
        & git commit -m "Release $Tag"
        if ($LASTEXITCODE -ne 0) { throw "git commit failed." }
    }

    & git tag -a $Tag -m "Team 118 MARS $Tag"
    if ($LASTEXITCODE -ne 0) { throw "git tag failed." }

    $shouldPush = $Push
    if (-not $shouldPush) {
        $ans = Read-Host "`nPush branch and tag '$Tag' to origin now (triggers GitHub Release build)? [Y/n]"
        $shouldPush = ([string]::IsNullOrWhiteSpace($ans) -or $ans -match "^(y|yes)$")
    }

    if ($shouldPush) {
        $branchOut = (& git rev-parse --abbrev-ref HEAD)
        if ($LASTEXITCODE -ne 0 -or -not $branchOut) { throw "git rev-parse failed (exit $LASTEXITCODE)." }
        $branch = ($branchOut | Select-Object -First 1).ToString().Trim()
        & git push origin $branch
        if ($LASTEXITCODE -ne 0) { throw "git push origin $branch failed." }
        & git push origin $Tag
        if ($LASTEXITCODE -ne 0) { throw "git push origin $Tag failed." }
        Write-Host "`nPushed $Tag! Watch the GitHub Actions release build at:" -ForegroundColor Green
        Write-Host "  https://github.com/lukalyc/mars/actions/workflows/release.yml" -ForegroundColor Cyan
    }
    else {
        Write-Host "`nTag $Tag created locally. Push when ready:" -ForegroundColor Yellow
        Write-Host "  git push origin HEAD && git push origin $Tag"
    }
}
finally {
    Pop-Location
}
