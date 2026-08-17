<#
.SYNOPSIS
    Import the pinned Smokescreen upstream archive into ops/link-check-proxy/fork/,
    verified against ops/link-check-proxy/upstream.lock.json.

.DESCRIPTION
    Repeatable, fail-fast import pipeline:

      1. Read upstream.lock.json (repository, commit, archive_url, archive_sha256).
      2. Download the GitHub codeload tarball into a fresh temp directory.
      3. Verify the archive SHA-256 against the lock BEFORE extraction; any
         mismatch aborts without touching fork/.
      4. Validate every archive entry name: reject absolute paths, drive-letter
         paths, and '..' directory escapes (also when backslash is used as the
         separator). The full-archive SHA-256 pin makes the payload trusted; the
         name checks are a second, independent guard against a crafted archive.
      5. Extract (strip the single archive root directory) and sync into fork/.
         fork/ is cleared first for repeatability; PATCHES.md - the fork's own
         patch ledger - is preserved. .git is never copied.
      6. Verify baseline markers (LICENSE.txt, go.mod, go.sum, pkg/smokescreen/
         smokescreen.go, vendor/ tree) and absence of .git, then print a
         manifest hash of the whole fork/ tree (relative path + file hash,
         sorted) that must be identical across repeated runs.

    The script never touches ops/link-check-proxy/testdata/.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$repoRoot   = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$lockPath   = Join-Path $repoRoot 'ops\link-check-proxy\upstream.lock.json'
$forkPath   = Join-Path $repoRoot 'ops\link-check-proxy\fork'
$keptInFork = 'PATCHES.md'   # the fork's patch ledger; preserved across re-imports

# Use the Windows system tar (libarchive). Git-bash GNU tar misparses Windows
# paths (treats 'C:' as a remote host), so 'tar' on PATH is not reliable here.
$systemTar = Join-Path $env:SystemRoot 'System32\tar.exe'
if (-not (Test-Path -LiteralPath $systemTar)) {
    $systemTar = (Get-Command tar -ErrorAction SilentlyContinue).Source
    if (-not $systemTar) { throw 'No usable tar executable found.' }
}

if (-not (Test-Path -LiteralPath $lockPath)) {
    throw "Lock file not found: $lockPath"
}

$lock = Get-Content -LiteralPath $lockPath -Raw -Encoding utf8 | ConvertFrom-Json
foreach ($f in @('repository', 'commit', 'archive_url', 'archive_sha256')) {
    if (-not $lock.PSObject.Properties[$f] -or [string]::IsNullOrWhiteSpace($lock.$f)) {
        throw "Lock file is missing required field: $f"
    }
}
$expected = $lock.archive_sha256.Trim().ToLowerInvariant()
Write-Host "[import] lock: $($lock.repository) @ $($lock.commit)"
Write-Host "[import] expected sha256: $expected"

# --- fresh temp workspace for this run -------------------------------------
$tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("smokescreen-import-" + [guid]::NewGuid().ToString('N'))
$archivePath = Join-Path $tmpRoot 'smokescreen.tar.gz'
$extractDir  = Join-Path $tmpRoot 'extract'
New-Item -ItemType Directory -Path $extractDir -Force | Out-Null

try {
    # --- 1. download ---------------------------------------------------------
    Write-Host "[import] downloading $($lock.archive_url)"
    Invoke-WebRequest -Uri $lock.archive_url -OutFile $archivePath -UseBasicParsing
    if (-not (Test-Path -LiteralPath $archivePath)) { throw 'Download produced no file.' }
    Write-Host ("[import] downloaded {0} bytes" -f (Get-Item -LiteralPath $archivePath).Length)

    # --- 2. verify sha256 BEFORE extraction ---------------------------------
    $actual = (Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host "[import] sha256(archive) = $actual"
    if ($actual -ne $expected) {
        throw "SHA-256 MISMATCH: expected $expected, got $actual. Refusing to extract; fork/ untouched."
    }
    Write-Host '[import] sha256 OK - archive matches upstream.lock.json'

    # --- 3. validate archive entry names ------------------------------------
    Write-Host '[import] validating archive entries (absolute paths / .. escapes)...'
    $entries = (& $systemTar -tzf $archivePath) 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'tar -tzf failed to list archive entries.' }
    if ($entries.Count -eq 0) { throw 'Archive contains no entries.' }

    $unsafe = @()
    $topLevel = @{}
    foreach ($e in $entries) {
        $name = $e.Trim()
        if ($name -eq '') { continue }
        $n = $name.Replace('\', '/')          # normalize backslash separators
        $reasons = @()
        if ($n -match '^/')                    { $reasons += 'absolute path' }
        if ($n -match '^[A-Za-z]:/')           { $reasons += 'drive-letter absolute path' }
        if ($n -match '(^|/)[A-Za-z]:')        { $reasons += 'drive-letter embedded' }
        if ($n -match '(^|/)\.\.(/|$)')        { $reasons += 'dotdot directory escape' }
        if ($reasons.Count -gt 0) { $unsafe += ("{0}  ->  {1}" -f ($reasons -join ', '), $name) }
        else {
            $top = ($n -split '/')[0]
            if ($top -ne '') { $topLevel[$top] = $true }
        }
    }
    if ($unsafe.Count -gt 0) {
        $unsafe | ForEach-Object { Write-Error "[import] REJECTED: $_" }
        throw "Archive contains $($unsafe.Count) unsafe entry name(s); refusing to extract."
    }
    if ($topLevel.Count -ne 1) {
        throw "Archive has $($topLevel.Count) top-level entries (expected exactly 1 root directory): $($topLevel.Keys -join ', ')"
    }
    Write-Host "[import] entries OK: $($entries.Count) entries under single root '$($topLevel.Keys[0])/'"

    # --- 4. extract (strip the single archive root directory) ----------------
    & $systemTar -xzf $archivePath -C $extractDir --strip-components=1
    if ($LASTEXITCODE -ne 0) { throw 'tar extraction failed.' }
    # NOTE: upstream names its license file LICENSE.txt (verified in archive listing).
    foreach ($m in @('LICENSE.txt', 'go.mod', 'go.sum', 'pkg\smokescreen\smokescreen.go', 'vendor')) {
        if (-not (Test-Path -LiteralPath (Join-Path $extractDir $m))) {
            throw "Extracted tree missing expected baseline marker: $m"
        }
    }
    Write-Host '[import] extraction OK; baseline markers present'

    # --- 5. sync into fork/ (clear first; preserve PATCHES.md) ---------------
    if (Test-Path -LiteralPath $forkPath) {
        $keep = Join-Path $forkPath $keptInFork
        Get-ChildItem -LiteralPath $forkPath -Force |
            Where-Object { $_.FullName -ne $keep } |
            Remove-Item -Recurse -Force
    }
    else {
        New-Item -ItemType Directory -Path $forkPath -Force | Out-Null
    }
    Get-ChildItem -LiteralPath $extractDir -Force |
        Where-Object { $_.Name -ne '.git' } |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $forkPath -Recurse -Force }
    Write-Host "[import] synced to $forkPath"

    # --- 6. verify the fork tree ---------------------------------------------
    foreach ($m in @('LICENSE.txt', 'go.mod', 'go.sum', 'pkg\smokescreen\smokescreen.go', 'vendor')) {
        if (-not (Test-Path -LiteralPath (Join-Path $forkPath $m))) {
            throw "fork/ missing expected baseline marker: $m"
        }
    }
    $tests = Get-ChildItem -LiteralPath $forkPath -Recurse -File -Filter '*_test.go' -Force
    if ($tests.Count -eq 0) { throw 'fork/ contains no Go test files.' }
    if (Test-Path -LiteralPath (Join-Path $forkPath '.git')) {
        throw 'fork/ must not contain a .git directory.'
    }
    Write-Host "[import] fork markers OK; $($tests.Count) upstream test files present; no .git"

    # manifest hash: relative path + sha256 per file, sorted -> stable across runs
    $manifest = Get-ChildItem -LiteralPath $forkPath -Recurse -File -Force | ForEach-Object {
        $rel = $_.FullName.Substring($forkPath.Length).TrimStart('\', '/').Replace('\', '/')
        $h = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$rel`t$h"
    } | Sort-Object
    $manifestPath = Join-Path $tmpRoot 'manifest.txt'
    $manifest | Set-Content -LiteralPath $manifestPath -Encoding utf8
    $manifestHash = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host "[import] fork manifest sha256 (path+content, $($manifest.Count) files): $manifestHash"
    Write-Host '[import] IMPORT OK'
}
finally {
    Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue
}
