<#
.SYNOPSIS
    Build the minimal geo-smokescreen proxy image with supply-chain gates.

.DESCRIPTION
    Fixed order (Task 9): lock validation -> pull & digest verification ->
    Go unit/race/vet -> govulncheck (JSON stream gate, 0 affecting) ->
    static binary + final image (multi-stage Dockerfile, digest-only FROM) ->
    image contract check (USER 65532; only binary + CA certs; no shell / Go /
    git / source / testdata; builder -mod=vendor + CGO_ENABLED=0) -> SBOM
    (syft) -> trivy vulnerability gate (0 HIGH/CRITICAL) -> runtime
    verification (--version fixed output; healthcheck non-zero within ~2s;
    exported fs has no toolchain/source/testdata) -> output immutable
    LINK_CHECK_PROXY_IMAGE digest.

    Rejects tag-only, 'latest', unlocked or non-@sha256: image values.

    Parameters:
      -ContractCheckImage <ref> : run ONLY the image contract checks against
                                  the given image (RED/GREEN demonstration)
                                  and exit; nothing else is executed.
      -SkipPull                 : do not re-pull builder/runtime/tool images
                                  (they must already be present locally).
      -SkipRuntimeVerify        : skip the Step 5 runtime verification.

    Artifacts are written to ops/link-check-proxy/artifacts/ (cleaned first):
      go-test-race.log, go-vet.log, govulncheck.json, govulncheck-run.log,
      docker-build.log, geo-smokescreen.tar, geo-smokescreen.sbom.json,
      syft.log, trivy-scan.json, trivy.log, link-check-proxy-image.digest

    Requires: docker CLI with a reachable daemon; PowerShell 5.1+ (pwsh 7
    also works). The race suite is skipped for the pre-existing env-cache
    test (TestInvalidUpstreamProxyConfiguratedFromEnv, documented in the
    task report); the full suite runs elsewhere without that skip.

.NOTES
    Windows + Linux hosts are supported; container mounts use absolute host
    paths. No registry push: the output digest is the built image ID
    (sha256 of the image config), which docker can pull/run by reference.
#>
[CmdletBinding()]
param(
    [string]$ContractCheckImage = '',
    [switch]$SkipPull,
    [switch]$SkipRuntimeVerify
)

# NOTE: ErrorActionPreference stays 'Continue' (not 'Stop'). Native CLI stderr
# lines (docker/buildkit progress, tar warnings) are converted by PowerShell
# into error records; with EAP='Stop' and 2>&1 redirects a benign stderr line
# would abort the pipeline. Every native call is instead checked explicitly
# via $LASTEXITCODE, and unexpected conditions via throw.
$ErrorActionPreference = 'Continue'

$scriptRoot  = Split-Path -Parent $MyInvocation.MyCommand.Path
$proxyDir    = [System.IO.Path]::GetFullPath((Join-Path $scriptRoot '..'))
$repoRoot    = [System.IO.Path]::GetFullPath((Join-Path $proxyDir '..\..'))
$forkDir     = Join-Path $proxyDir 'fork'
$testdataDir = Join-Path $proxyDir 'testdata'
$artifacts   = Join-Path $proxyDir 'artifacts'
$dockerFile  = Join-Path $proxyDir 'Dockerfile'
$imagesLock  = Join-Path $proxyDir 'images.lock.json'
$toolsLock   = Join-Path $proxyDir 'tools.lock.json'
$rootfsTar   = Join-Path $artifacts 'rootfs.tar'

$DIGEST_REF_RE = '^[A-Za-z0-9._/-]+@sha256:[a-f0-9]{64}$'

$gvnVersion = $null   # set from tools.lock.json

function Write-Step([string]$msg) {
    Write-Host ''
    Write-Host ('=== [build] {0} ===' -f $msg) -ForegroundColor Cyan
}

function Read-LockFile([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { throw "Lock file not found: $path" }
    $lock = Get-Content -LiteralPath $path -Raw -Encoding utf8 | ConvertFrom-Json
    if ($null -eq $lock) { throw "Invalid lock file (empty/not JSON): $path" }
    return $lock
}

function Assert-DigestRef([string]$name, [string]$ref, [string]$lockPath) {
    if ([string]::IsNullOrWhiteSpace($ref)) { throw "$name is empty in $lockPath" }
    if ($ref -match 'latest') { throw "$name uses 'latest' (must be digest-pinned): $ref (in $lockPath)" }
    if ($ref -notmatch '@sha256:') { throw "$name is a tag-only ref without @sha256: (must be digest-pinned): $ref (in $lockPath)" }
    if ($ref -notmatch $DIGEST_REF_RE) { throw "$name is not a valid digest ref (expected name@sha256:<64 hex>): $ref (in $lockPath)" }
}

# Returns the manifest digest (sha256 of the image manifest) of a local image.
function Get-ImageManifestDigest([string]$ref) {
    $repoDigests = (& docker image inspect --format '{{json .RepoDigests}}' $ref 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "docker image inspect failed for $ref" }
    foreach ($rd in ($repoDigests | ConvertFrom-Json)) {
        if ($rd -match '(@sha256:)([a-f0-9]{64})$') { return $Matches[2] }
    }
    return $null
}

# Pulls a digest-pinned ref and verifies the locked digest against the local
# manifest digest. Digest-pinned pulls are verified by the registry itself;
# the local re-check guards against a stale/incorrect local copy.
function Invoke-PullAndVerify([string]$name, [string]$ref, [string]$lockedDigest) {
    Write-Host "[pull] $name <- $ref"
    & docker pull $ref 2>&1 | ForEach-Object { Write-Host "  $_" }
    if ($LASTEXITCODE -ne 0) { throw "docker pull failed for $name ($ref)" }
    $local = Get-ImageManifestDigest $ref
    if ([string]::IsNullOrWhiteSpace($local)) {
        throw "Cannot determine manifest digest of $name ($ref); RepoDigests is empty (is it a local-only image?)"
    }
    if ($local -ne $lockedDigest) {
        throw "Digest MISMATCH for ${name}: lock says $lockedDigest, local image manifest is $local"
    }
    Write-Host "[pull] $name digest verified: $local"
}

# Export an image's filesystem to a tar (distroless images have no
# CMD/ENTRYPOINT, so a dummy command is required for `docker create`).
function Export-ImageFsTar([string]$ref, [string]$tarPath) {
    if (-not (Test-Path -LiteralPath $tarPath)) {
        $cid = (& docker create $ref /dummy 2>$null | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) { throw "docker create failed for $ref" }
        try {
            & docker export $cid -o $tarPath | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "docker export failed for $ref" }
        }
        finally {
            & docker rm -f $cid 2>$null | Out-Null
        }
    }
}

# List the entries of an exported rootfs tar. Listing (not extraction) keeps
# the checks cross-platform: Windows bsdtar cannot materialize the symlink
# entries contained in exported rootfs tars.
function Get-TarEntries([string]$tarPath) {
    $tarExe = 'tar'
    if ($env:SystemRoot -and (Test-Path -LiteralPath (Join-Path $env:SystemRoot 'System32\tar.exe'))) {
        $tarExe = Join-Path $env:SystemRoot 'System32\tar.exe'
    }
    $entries = & $tarExe -tf $tarPath 2>$null
    if ($LASTEXITCODE -ne 0) { throw "tar listing failed for $tarPath" }
    return @($entries | ForEach-Object { $_.Trim().Replace('\', '/') } | Where-Object { $_ -ne '' })
}

# Step 2: Docker build contract failure checks. Throws with every violation.
#   - final stage USER is 65532
#   - final fs contains the binary and CA certificates, and no shell / Go
#     toolchain / git / source (*.go) / testdata / .git
#   - binary is static (no dynamic linker in the exported fs)
#   - Dockerfile builder contract: -mod=vendor and CGO_ENABLED=0
function Test-ImageContract([string]$imageRef) {
    $violations = New-Object System.Collections.Generic.List[string]

    $user = (& docker image inspect --format '{{.Config.User}}' $imageRef 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "docker image inspect failed for $imageRef" }
    if ($user -ne '65532' -and $user -ne '65532:65532') {
        $violations.Add("final stage user is '$user' (contract: 65532)")
    }

    $dockerfileText = Get-Content -LiteralPath $dockerFile -Raw -Encoding utf8
    if ($dockerfileText -notmatch '-mod=vendor') {
        $violations.Add('Dockerfile builder does not use -mod=vendor')
    }
    if ($dockerfileText -notmatch 'CGO_ENABLED=0') {
        $violations.Add('Dockerfile builder does not set CGO_ENABLED=0')
    }

    if (-not (Test-Path -LiteralPath $rootfsTar)) { Export-ImageFsTar $imageRef $rootfsTar }
    $entries = Get-TarEntries $rootfsTar
    $entrySet = @{}
    foreach ($e in $entries) { $entrySet[$e] = $true }

    if (-not $entrySet.ContainsKey('usr/local/bin/geo-smokescreen')) {
        $violations.Add('final fs is missing /usr/local/bin/geo-smokescreen')
    }
    if (-not $entrySet.ContainsKey('etc/ssl/certs/ca-certificates.crt')) {
        $violations.Add('final fs is missing CA certificates (/etc/ssl/certs/ca-certificates.crt)')
    }
    foreach ($shell in @('bin/sh', 'bin/bash', 'bin/dash', 'bin/ash', 'bin/zsh', 'usr/bin/sh', 'usr/bin/bash', 'usr/bin/env', 'bin/busybox')) {
        if ($entrySet.ContainsKey($shell)) { $violations.Add("final fs contains shell '$shell'") }
    }
    foreach ($goBin in @('usr/local/go', 'bin/go', 'usr/bin/go', 'usr/local/bin/go')) {
        if ($entrySet.ContainsKey($goBin)) { $violations.Add("final fs contains Go toolchain at '$goBin'") }
    }
    foreach ($gitBin in @('usr/bin/git', 'bin/git')) {
        if ($entrySet.ContainsKey($gitBin)) { $violations.Add("final fs contains git at '$gitBin'") }
    }
    $goSources = @($entries | Where-Object { $_ -like '*.go' })
    if ($goSources.Count -gt 0) { $violations.Add("final fs contains Go source file(s): $($goSources -join ', ')") }
    $testdataHits = @($entries | Where-Object { $_ -match '(^|/)testdata(/|$)' -or $_ -eq 'deadline_vectors.json' -or $_ -match 'deadline_vectors\.json$' })
    if ($testdataHits.Count -gt 0) { $violations.Add("final fs contains testdata: $($testdataHits -join ', ')") }
    $gitHits = @($entries | Where-Object { $_ -match '(^|/)\.git(/|$)' })
    if ($gitHits.Count -gt 0) { $violations.Add("final fs contains .git: $($gitHits -join ', ')") }
    $dynamicLinkers = @($entries | Where-Object { $_.Split('/')[-1] -like 'ld-linux*' })
    if ($dynamicLinkers.Count -gt 0) { $violations.Add("final fs contains dynamic linker(s) => binary may not be static: $($dynamicLinkers -join ', ')") }

    if ($violations.Count -gt 0) {
        $msg = ('Image contract VIOLATIONS for {0}:' -f $imageRef)
        foreach ($v in $violations) { $msg += "`n  - $v" }
        throw $msg
    }
    Write-Host "[contract] OK for $imageRef (user 65532; binary + CA certs only; no shell/Go/git/source/testdata; static)"
}

# Parse the govulncheck JSON stream. v1.7.0 exits 0 even with findings, so
# the gate MUST parse the stream. The stream is a sequence of concatenated
# pretty-printed JSON docs (config / SBOM / finding / osv / progress); each
# top-level object is split out with a .NET balancing-groups regex (string
# literals and nested braces are handled), then classified. A finding is
# "affecting" iff its trace contains a function-level element (module-only
# traces are imported but not called).
function Get-GovulncheckSummary([string]$jsonPath) {
    $text = [System.IO.File]::ReadAllText($jsonPath)
    $pattern = '(?s)\{(?>[^{}"\\]|"(?:\\.|[^"\\])*"|\{(?<D>)|\}(?<-D>))*(?(D)(?!))\}'
    $rx = [regex]$pattern
    $docCount = 0
    $affecting = 0
    $moduleLevel = 0
    $ids = New-Object System.Collections.Generic.HashSet[string]
    foreach ($m in $rx.Matches($text)) {
        $doc = $null
        try { $doc = $m.Value | ConvertFrom-Json } catch { continue }
        if ($null -eq $doc) { continue }
        $docCount++
        $finding = $doc.finding
        if ($null -eq $finding) { continue }
        if ($finding.osv) { [void]$ids.Add([string]$finding.osv) }
        $isAffecting = $false
        if ($null -ne $finding.trace) {
            foreach ($el in $finding.trace) {
                if ($el.PSObject.Properties['function']) { $isAffecting = $true; break }
            }
        }
        if ($isAffecting) { $affecting++ } else { $moduleLevel++ }
    }
    return @{ docCount = $docCount; affecting = $affecting; moduleLevel = $moduleLevel; ids = ($ids | Sort-Object) }
}

# Parse the trivy scan JSON and return @{ total; high; critical }.
function Get-TrivySummary([string]$jsonPath) {
    $scan = Get-Content -LiteralPath $jsonPath -Raw -Encoding utf8 | ConvertFrom-Json
    $total = 0; $high = 0; $critical = 0
    foreach ($res in $scan.Results) {
        if ($null -eq $res.Vulnerabilities) { continue }
        foreach ($v in $res.Vulnerabilities) {
            $total++
            switch ($v.Severity) {
                'HIGH'     { $high++ }
                'CRITICAL' { $critical++ }
            }
        }
    }
    return @{ total = $total; high = $high; critical = $critical }
}

# ---------------------------------------------------------------------------
# Standalone image contract check (Step 2 RED/GREEN demonstration).
# ---------------------------------------------------------------------------
if (Test-Path -LiteralPath $artifacts) { Remove-Item -LiteralPath $artifacts -Recurse -Force }
New-Item -ItemType Directory -Path $artifacts -Force | Out-Null

if ($ContractCheckImage) {
    Write-Step "image contract check (standalone) against $ContractCheckImage"
    try {
        Test-ImageContract $ContractCheckImage
        Write-Host "[contract] PASS: $ContractCheckImage" -ForegroundColor Green
    }
    finally {
        Remove-Item -LiteralPath $rootfsTar -Force -ErrorAction SilentlyContinue
    }
    exit 0
}

# ---------------------------------------------------------------------------
# 0. prerequisites
# ---------------------------------------------------------------------------
foreach ($p in @($forkDir, $testdataDir, $dockerFile)) {
    if (-not (Test-Path -LiteralPath $p)) { throw "Required path not found: $p" }
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'docker CLI not found on PATH' }
& docker version --format '{{.Server.Version}}' 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'docker daemon is not reachable (docker version failed)' }

# ---------------------------------------------------------------------------
# 1. lock validation (Step 1): reject tag-only / latest / non-@sha256
# ---------------------------------------------------------------------------
Write-Step 'lock validation'
$images = Read-LockFile $imagesLock
$tools  = Read-LockFile $toolsLock
Assert-DigestRef 'builder' $images.builder $imagesLock
Assert-DigestRef 'runtime' $images.runtime $imagesLock
Assert-DigestRef 'syft'    $tools.syft    $toolsLock
Assert-DigestRef 'trivy'   $tools.trivy   $toolsLock
if ([string]::IsNullOrWhiteSpace($images.resolved_at)) { throw "images.lock.json missing resolved_at" }
if ([string]::IsNullOrWhiteSpace($tools.resolved_at))  { throw "tools.lock.json missing resolved_at" }
$gvnVersion = $tools.govulncheck
if ($gvnVersion -notmatch '^golang\.org/x/vuln/cmd/govulncheck@v[0-9][A-Za-z0-9.+-]*$') {
    throw "tools.lock.json govulncheck is not a pinned module@version: $gvnVersion"
}
Write-Host "[lock] builder   = $($images.builder)"
Write-Host "[lock] runtime   = $($images.runtime)"
Write-Host "[lock] govulncheck = $gvnVersion"
Write-Host "[lock] syft      = $($tools.syft)"
Write-Host "[lock] trivy     = $($tools.trivy)"

$builderRef = $images.builder
$runtimeRef = $images.runtime
$syftRef    = $tools.syft
$trivyRef   = $tools.trivy
$builderDigest = ($builderRef -split '@sha256:')[1]
$runtimeDigest = ($runtimeRef -split '@sha256:')[1]
$syftDigest    = ($syftRef -split '@sha256:')[1]
$trivyDigest   = ($trivyRef -split '@sha256:')[1]

# ---------------------------------------------------------------------------
# 2. pull + digest verification
# ---------------------------------------------------------------------------
if (-not $SkipPull) {
    Write-Step 'pull and digest verification'
    Invoke-PullAndVerify 'builder' $builderRef $builderDigest
    Invoke-PullAndVerify 'runtime' $runtimeRef $runtimeDigest
    Invoke-PullAndVerify 'syft'    $syftRef    $syftDigest
    Invoke-PullAndVerify 'trivy'   $trivyRef   $trivyDigest
}

# ---------------------------------------------------------------------------
# 3. Go unit/race/vet in the builder container
# ---------------------------------------------------------------------------
Write-Step 'Go unit/race/vet (builder container)'
$raceLog = Join-Path $artifacts 'go-test-race.log'
& docker run --rm `
    -v "${forkDir}:/src/fork" `
    -v "${testdataDir}:/src/testdata" `
    -w /src/fork `
    -e GOCACHE=/tmp/gocache `
    -e GOMODCACHE=/tmp/gomodcache `
    -e GOFLAGS=-mod=vendor `
    $builderRef `
    bash -c 'go test -race ./... -count=1 -skip "TestInvalidUpstreamProxyConfiguratedFromEnv" && go vet ./...' 2>&1 |
    Tee-Object -FilePath $raceLog
if ($LASTEXITCODE -ne 0) { throw "Go unit/race/vet failed (see $raceLog)" }
Write-Host '[tests] race suite + vet PASS'

# ---------------------------------------------------------------------------
# 4. govulncheck gate (JSON stream; 0 affecting required)
# ---------------------------------------------------------------------------
Write-Step 'govulncheck (0 affecting gate)'
$gvnRunLog = Join-Path $artifacts 'govulncheck-run.log'
& docker run --rm `
    -v "${forkDir}:/src/fork" `
    -v "${artifacts}:/out" `
    -w /src/fork `
    -e GOCACHE=/tmp/gocache `
    -e GOMODCACHE=/tmp/gomodcache `
    $builderRef `
    bash -c 'unset GOFLAGS; go run "$1" -json ./... > /out/govulncheck.json 2>/tmp/gvn.err; rc=$?; tail -5 /tmp/gvn.err; exit $rc' bash $gvnVersion 2>&1 |
    Tee-Object -FilePath $gvnRunLog
if ($LASTEXITCODE -ne 0) { throw "govulncheck run failed (see $gvnRunLog)" }
$gvnJson = Join-Path $artifacts 'govulncheck.json'
if (-not (Test-Path -LiteralPath $gvnJson)) { throw 'govulncheck produced no JSON output' }
$gvn = Get-GovulncheckSummary $gvnJson
# The gate must not pass vacuously (review Fix round 1 / Minor 3):
# govulncheck always emits config / SBOM / progress docs; if a tool upgrade
# changes the JSON stream format so that no document can be parsed, fail
# loudly instead of letting affecting=0 slip through silently.
if ($gvn.docCount -eq 0) { throw "govulncheck gate: parsed 0 documents from JSON stream (format change?); refusing to pass vacuously" }
Write-Host "[govulncheck] $($gvn.docCount) docs, $($gvn.affecting) affecting / $($gvn.moduleLevel) module-level; osv: $($gvn.ids -join ', ')"
if ($gvn.affecting -gt 0) { throw "govulncheck gate: $($gvn.affecting) affecting finding(s) (must be 0)" }
$gvnSummary = Join-Path $artifacts 'govulncheck-summary.txt'
Set-Content -LiteralPath $gvnSummary -Value ("docs={0}; affecting={1}; module_level={2}; osv={3}" -f $gvn.docCount, $gvn.affecting, $gvn.moduleLevel, ($gvn.ids -join ',')) -Encoding ascii

# ---------------------------------------------------------------------------
# 5. static binary + final image (multi-stage Dockerfile)
# ---------------------------------------------------------------------------
$shortRev = 'unknown'
try {
    $rev = (& git -C $repoRoot rev-parse --short HEAD 2>$null | Out-String).Trim()
    if ($rev) { $shortRev = $rev }
} catch { }
# rev-unknown must never pass the Step 5 version assertion vacuously (final
# fix wave): on git failure / empty output the fallback 'unknown' would let
# rev-unknown satisfy the rev-<shortRev> regex without real provenance. Fail
# loudly unless the revision is a plausible short git hash.
if ($shortRev -notmatch '^[0-9a-f]{4,}$') {
    throw "cannot determine a valid short git revision (got '$shortRev'); refusing to build/tag an image with a vacuous rev-unknown version string"
}
$imageTag = "geo-smokescreen:local-$shortRev"

Write-Step 'docker build (static binary + final image)'
$buildLog = Join-Path $artifacts 'docker-build.log'
& docker build -f $dockerFile -t $imageTag `
    --build-arg "BUILDER_IMAGE=$builderRef" `
    --build-arg "RUNTIME_IMAGE=$runtimeRef" `
    --build-arg "GIT_REV=$shortRev" `
    $proxyDir 2>&1 | Tee-Object -FilePath $buildLog
if ($LASTEXITCODE -ne 0) { throw "docker build failed (see $buildLog)" }
$imageId = (& docker image inspect --format '{{.Id}}' $imageTag | Out-String).Trim()
if ($imageId -notmatch '^sha256:[a-f0-9]{64}$') { throw "unexpected image ID: '$imageId'" }
Write-Host "[build] image ID = $imageId"

# ---------------------------------------------------------------------------
# 6. image contract check (Step 2, GREEN)
# ---------------------------------------------------------------------------
Write-Step 'image contract check'
Test-ImageContract $imageId

# ---------------------------------------------------------------------------
# 7. SBOM (syft)
# ---------------------------------------------------------------------------
Write-Step 'SBOM (syft)'
$tarPath = Join-Path $artifacts 'geo-smokescreen.tar'
& docker save $imageId -o $tarPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'docker save failed' }
$syftLog = Join-Path $artifacts 'syft.log'
& docker run --rm `
    -v "${artifacts}:/out" `
    $syftRef `
    /out/geo-smokescreen.tar -o spdx-json=/out/geo-smokescreen.sbom.json 2>&1 | Tee-Object -FilePath $syftLog
if ($LASTEXITCODE -ne 0) { throw "syft SBOM generation failed (see $syftLog)" }
$sbomPath = Join-Path $artifacts 'geo-smokescreen.sbom.json'
if (-not (Test-Path -LiteralPath $sbomPath)) { throw 'syft produced no SBOM file' }
Write-Host ('[sbom] {0} bytes' -f (Get-Item -LiteralPath $sbomPath).Length)

# ---------------------------------------------------------------------------
# 8. trivy vulnerability gate (0 HIGH/CRITICAL)
# ---------------------------------------------------------------------------
Write-Step 'trivy vulnerability gate (0 HIGH/CRITICAL)'
$trivyLog = Join-Path $artifacts 'trivy.log'
& docker run --rm `
    -v "${artifacts}:/out" `
    $trivyRef `
    image --input /out/geo-smokescreen.tar --scanners vuln --severity HIGH,CRITICAL --exit-code 1 --timeout 15m -f json -o /out/trivy-scan.json 2>&1 |
    Tee-Object -FilePath $trivyLog
if ($LASTEXITCODE -ne 0) { throw "trivy gate FAILED: HIGH/CRITICAL vulnerabilities found (see $trivyLog)" }
$scanPath = Join-Path $artifacts 'trivy-scan.json'
if (-not (Test-Path -LiteralPath $scanPath)) { throw 'trivy produced no scan JSON' }
$trivy = Get-TrivySummary $scanPath
Write-Host "[trivy] total=$($trivy.total) high=$($trivy.high) critical=$($trivy.critical) (gate: high+critical must be 0)"

# ---------------------------------------------------------------------------
# 9. runtime verification (Step 5)
# ---------------------------------------------------------------------------
if (-not $SkipRuntimeVerify) {
    Write-Step 'runtime verification (Step 5)'

    $verOut = (& docker run --rm --entrypoint /usr/local/bin/geo-smokescreen $imageId --version 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0) { throw "geo-smokescreen --version exited $LASTEXITCODE" }
    if ([string]::IsNullOrWhiteSpace($verOut)) { throw 'geo-smokescreen --version produced no output' }
    $verStr = $verOut.Trim()
    # Version string traceability (review Fix round 1 / Important 1): the
    # image must report exactly rev-<shortRev>. The vendored versioninfo
    # (fork/vendor/github.com/carlmjohnson/versioninfo/variables.go, see
    # fork/PATCHES.md) defaults DirtyBuild=false at source level -- the -X
    # linker flag cannot override a bool, so the default was flipped in the
    # fork because a container build has no .git in the build context and
    # would otherwise report -dirty unconditionally (meaningless and
    # misleading). Revision stays injected by the Dockerfile -X ldflag
    # (-ldflags -X github.com/carlmjohnson/versioninfo.Revision=<GIT_REV>).
    # This assertion requires an exact rev-<shortRev> match and no -dirty
    # suffix, so a silently failing Revision -X injection cannot pass
    # (non-empty alone is not enough).
    if ($verStr -notmatch ("rev-{0}($|\s|-)" -f [regex]::Escape($shortRev))) {
        throw "version string '$verStr' does not match rev-$shortRev (with optional -dirty suffix); ldflags -X Revision injection failed?"
    }
    if ($verStr -match '-dirty') {
        throw "version string '$verStr' contains '-dirty'; the vendored versioninfo defaults DirtyBuild=false (source-level flip, -X cannot override a bool; see fork/PATCHES.md), so this means the default was reverted or real VCS metadata leaked in -- the container build must report exactly rev-$shortRev (Revision -X injection failed?)"
    }
    Write-Host "[version] $verStr"

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    & docker run --rm --entrypoint /usr/local/bin/geo-smokescreen $imageId healthcheck --url http://127.0.0.1:1/healthz 2>&1 | Out-Null
    $hcRc = $LASTEXITCODE
    $sw.Stop()
    $hcSecs = [math]::Round($sw.Elapsed.TotalSeconds, 2)
    Write-Host "[healthcheck] exit=$hcRc elapsed=${hcSecs}s (expected: non-zero within ~2s + docker overhead)"
    if ($hcRc -eq 0) { throw 'healthcheck against 127.0.0.1:1 must exit non-zero' }
    # Timeout rationale (review Fix round 1 / Minor 6): the brief requires a
    # non-zero exit within 2s. The healthcheck process itself fails instantly
    # (127.0.0.1:1 refuses connections); measured cold start of a single
    # `docker run --rm` on this host is ~0.33s. To accommodate occasional
    # Windows Docker Desktop scheduling overhead, 8s is the docker-overhead
    # grace upper bound -- the in-process failure is instantaneous and is not
    # affected by this grace.
    if ($sw.Elapsed.TotalSeconds -gt 8) { throw "healthcheck took ${hcSecs}s (must be within ~2s + docker overhead)" }

    # exported fs: no toolchain / fork source / testdata (export already done
    # by the contract check; re-assert the Step 5 subset on the tar listing)
    if (-not (Test-Path -LiteralPath $rootfsTar)) { Export-ImageFsTar $imageId $rootfsTar }
    $fsEntries = Get-TarEntries $rootfsTar
    $goSources = @($fsEntries | Where-Object { $_ -like '*.go' })
    $testdata  = @($fsEntries | Where-Object { $_ -match '(^|/)testdata(/|$)' -or $_ -match 'deadline_vectors\.json$' })
    $goTree    = @($fsEntries | Where-Object { $_ -like 'usr/local/go/*' -or $_ -eq 'usr/local/go' })
    if ($goSources.Count -gt 0 -or $testdata.Count -gt 0 -or $goTree.Count -gt 0) {
        throw "Step 5 fs check FAILED: toolchain/source/testdata present in image ($($goSources.Count) go files, $($testdata.Count) testdata, $($goTree.Count) go tree)"
    }
    Write-Host '[Step5 fs] exported rootfs has no toolchain, fork source or testdata'
}

# ---------------------------------------------------------------------------
# 10. output immutable digest
# ---------------------------------------------------------------------------
Write-Step 'output LINK_CHECK_PROXY_IMAGE digest'
$digestFile = Join-Path $artifacts 'link-check-proxy-image.digest'
Set-Content -LiteralPath $digestFile -Value "LINK_CHECK_PROXY_IMAGE=$imageId" -Encoding ascii
$summaryFile = Join-Path $artifacts 'build-summary.txt'
@(
    "image=$imageId",
    "image_tag=$imageTag",
    "git_rev=$shortRev",
    "builder=$builderRef",
    "runtime=$runtimeRef",
    "govulncheck=$gvnVersion",
    "govulncheck_docs=$($gvn.docCount)",
    "govulncheck_affecting=$($gvn.affecting)",
    "govulncheck_module_level=$($gvn.moduleLevel)",
    "trivy_total=$($trivy.total)",
    "trivy_high=$($trivy.high)",
    "trivy_critical=$($trivy.critical)",
    # Digest transfer semantics (Important 2 confirmation; see task-9-report.md
    # Fix round 1): this file and link-check-proxy-image.digest are produced by
    # the test pipeline (build.ps1); after human review the digest value is
    # consumed read-only as the Jenkinsfile.prod LINK_CHECK_PROXY_IMAGE_DIGEST
    # parameter (^sha256:[a-f0-9]{64}$ validated, tags/floating refs rejected),
    # and is exported at deploy time as LINK_CHECK_PROXY_IMAGE for compose's
    # image: ${LINK_CHECK_PROXY_IMAGE:?...} required form. This task only
    # produces the immutable identifier; transferring/loading the proxy image
    # to production hosts is the Task 10/12 deploy handoff.
    "digest_semantics=immutable digest produced here; consumed read-only by Jenkinsfile.prod LINK_CHECK_PROXY_IMAGE_DIGEST; image transfer/load is Task 10/12"
) | Set-Content -LiteralPath $summaryFile -Encoding utf8

# clean up the exported rootfs tar (kept only for the contract / Step 5 checks)
Remove-Item -LiteralPath $rootfsTar -Force -ErrorAction SilentlyContinue

Write-Host ''
Write-Host "LINK_CHECK_PROXY_IMAGE=$imageId" -ForegroundColor Green
Write-Host "[build] DONE. Artifacts in $artifacts" -ForegroundColor Green
