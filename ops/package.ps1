#Requires -Version 7.0
<#
ops/package.ps1 — build the offline deployment bundle. Windows twin of ops/package.sh.

    .\ops\package.ps1                 # the common case: source bundle, ~215 MB
    .\ops\package.ps1 -WithImages     # air-gapped target: adds `docker save`, ~+1 GB

The runbook is docs/PACKAGING.md. This header is the summary, not the instructions.

THIS IS A TWIN, AND THE THING IT MUST MATCH IS A FILE, NOT A FEELING

ops/package.sh and this script must produce a BYTE-IDENTICAL MANIFEST.txt from the same
tree. That is what makes publishing the digest worth doing: a digest that depended on
which laptop built the bundle would prove nothing about the bundle. Everything below
that looks pedantic is the reason it holds, and every one of these is a way PowerShell
differs from a shell by default:

  * Get-FileHash returns UPPERCASE hex. sha256sum returns lowercase. Every digest here
    is .ToLowerInvariant() before it is written.
  * Sort-Object is CULTURE-DEPENDENT. `LC_ALL=C sort` is not. Every sort here uses
    [System.StringComparer]::Ordinal, which is the same order on every machine.
  * Set-Content and Out-File write CRLF on Windows and add a BOM. Every file here is
    written with [System.IO.File]::WriteAllText and a UTF8Encoding($false), and every
    line is joined with "`n" — never "`r`n".
  * Paths come back with backslashes. The manifest uses forward slashes.
  * "{0:N1}" formats with the CURRENT culture, so a French-locale host would print
    "203,1". Console only, but it is fixed the same way: InvariantCulture.
  * ON UNIX, .NET TREATS A DOT-PREFIXED NAME AS HIDDEN. `Get-Item` on `.env.example`
    THROWS, and `Get-ChildItem -File -Recurse` silently SKIPS it. That second one is
    the worse of the two: it produced a MANIFEST.txt two lines shorter than the bundle
    beside it — no .env.example, no frontend/.dockerignore — which Verify-Bundle then
    declared good, so a `.ps1`-built bundle could never detect that the one file
    holding every credential name had arrived damaged. Every Get-Item and every
    Get-ChildItem below passes -Force, and Verify-Bundle now walks the bundle as well
    as the manifest so a short manifest cannot pass anywhere.

This script IS run by backend/tests/test_packaging.py, on any host with pwsh on PATH:
TestTheTwoPackagersAgree builds a bundle with each twin and asserts the two MANIFEST.txt
files are byte-identical, rather than reading either script's source and hoping. What
remains source-inspection is named there, with the reason it cannot be executed here.

WHAT IS NOT IN HERE

No secret, and no default for one. `.env` and `.env.*` are gitignored at every depth so
`git ls-files` cannot reach them, and this script refuses to build a bundle that contains
one anyway (see Get-SecretKind, which is the whole of that list and is read by both the
build side, Deny-Secrets, and the -Verify side, Test-LocalEdit). Both halves of that
sentence were needed: until SAC-99 `.gitignore` said only `.env`, so
`backend/.env.production` was not ignored, and the shell twin's build-side list lacked
`*/.env.*`, so that twin packaged it, wrote it into MANIFEST.txt and blessed it with
--verify while this script refused — one tree, two verdicts. What ships is `.env.example`,
whose every credential is a REPLACE_ME. The stack has no login of its own (BRD C6, risk
R-06); the credentials in `.env` are the only ones that exist anywhere in it, and a bundle
that arrived with working ones would be a breach in a tarball.
#>

[CmdletBinding()]
param(
    # also `docker save` the images a default `up` starts, so the target needs no
    # registry at all. Adds roughly 1 GB.
    [switch]$WithImages,
    # the default; present so the choice can be written down explicitly
    [switch]$NoImages,
    # where the bundle goes (default: <repo>/dist)
    [string]$Out = "",
    # leave the staging directory, do not write the .tar.gz
    [switch]$NoArchive,
    # override the version instead of asking git
    [string]$Version = "",
    # check an already-extracted bundle against its own MANIFEST.txt and exit
    [string]$Verify = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# ── Where we are ────────────────────────────────────────────────────────────────
# From the script's own path, not the current directory: this gets run from the repo
# root and from an editor's terminal, and `git ls-files` answers about the working
# directory.
$ScriptDir = Split-Path -Parent $PSCommandPath
$RepoRoot  = (Resolve-Path (Join-Path $ScriptDir "..")).Path

# ── What ships ──────────────────────────────────────────────────────────────────
#
# A DENY list over `git ls-files`, not an allow list, and that is a deliberate choice:
# with an allow list, a file added to the deployment (a new ops script, a new migration)
# is missing from the bundle until somebody remembers to add it here, and the failure
# shows up on the target machine. With a deny list the default is "ships", and the
# mistake is a bundle slightly larger than it needs to be.
#
# Directory prefixes. Order is fixed and asserted against ops/package.sh.
$ExcludeDirs = @(
    "training/"                  # 346.1 MB / 8,826 files. The whole point. Nothing under
                                 # backend/app imports it; models/*.onnx is its output.
    "backend/tests/"             # the test suite runs in the repository, not on the VM
    "frontend/src/__tests__/"    # same
    "programs/"                  # BRD and programme governance — not deployment
    "tools/"                     # developer analysis helpers
    ".claude/"                   # agent role prompts
    ".github/"                   # CI
)
# Exact paths.
$ExcludeFiles = @(
    ".gitattributes"             # repository metadata; there is no repository at the far end
    ".gitignore"                 # same
    "GATES.md"                   # 134 KB gate ledger; a governance record, not an instruction
    "frontend/src/test-setup.ts" # loaded by vitest only, never by `vite build`
)

# Images a DEFAULT `docker compose up` starts, in bytewise order.
#
# Held here rather than parsed out of the compose file because both twins have to agree
# on it exactly, and two YAML parsers agreeing is a bigger bet than two lists being
# equal. backend/tests/test_packaging.py parses docker-compose.yml with a real YAML
# parser and asserts this list is exactly the set of images belonging to services with
# no `profiles:` — so a service added to compose without being added here fails a test
# rather than a deployment.
#
# `bluenviron/mediamtx` is deliberately absent: it sits behind `profiles: ["ingest"]`
# and a default `up` never starts it. -WithImages says so in its output.
$BundledImages = @(
    "minio/minio:RELEASE.2025-09-07T16-13-09Z"
    "postgres:16"
    "redis:7"
    "sackcount-api:latest"
    "sackcount-camera-workers:latest"
    "sackcount-frontend:latest"
    "sackcount-session-manager:latest"
    "sackcount-upload-worker:latest"
)

if ($NoImages) { $WithImages = $false }
if ($Out -eq "") { $Out = Join-Path $RepoRoot "dist" }

# ── Output ──────────────────────────────────────────────────────────────────────
function Step($text) { Write-Host "" ; Write-Host "== $text ==" -ForegroundColor DarkGray }
function Info($text) { Write-Host "  $text" }
function Good($text) { Write-Host "  $text" -ForegroundColor Green }
function Warn($text) { Write-Host "  WARNING $text" -ForegroundColor Yellow }
function Die($text)  { Write-Host "" ; Write-Host "FAILED  $text" -ForegroundColor Red ; exit 1 }

# InvariantCulture, not "{0:N1}": on a host whose culture uses a comma for the decimal
# separator this would otherwise print 203,1 and a reader comparing it against the .sh
# output would think the two disagreed.
function Mb($bytes) {
    return ([double]$bytes / 1048576).ToString("0.0", [System.Globalization.CultureInfo]::InvariantCulture)
}

# ── sha256, lowercase, always ───────────────────────────────────────────────────
# Get-FileHash returns uppercase hex; sha256sum returns lowercase. A manifest that
# differed only in case would be byte-DIFFERENT while looking correct to a human, which
# is the worst kind of divergence.
function Sha256File($path) {
    return (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Sha256Text($text) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($text)
        return [System.BitConverter]::ToString($sha.ComputeHash($bytes)).Replace("-", "").ToLowerInvariant()
    } finally { $sha.Dispose() }
}

# -Force on every single file lookup. On Unix, .NET's FileSystemProvider marks a
# dot-prefixed name hidden, and Get-Item WITHOUT -Force throws "Could not find item" for
# a file that is sitting right there — `.env.example`, 10,961 bytes of it. Routed through
# one helper so a future call site cannot reintroduce the omission by hand.
function FileLength($path) {
    return (Get-Item -Force -LiteralPath $path).Length
}

# UTF-8 with NO BOM and LF line endings. Set-Content would add both a BOM and CRLF on
# Windows, and either one alone breaks byte-identity with the .sh twin.
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
function WriteLf($path, $text) {
    [System.IO.File]::WriteAllText($path, $text, $Utf8NoBom)
}

# The one sort used everywhere. Ordinal is the same order as `LC_ALL=C sort`.
function SortOrdinal($items) {
    $array = @($items)
    [System.Array]::Sort($array, [System.StringComparer]::Ordinal)
    return $array
}

# ── The one way a path is compared in this file ─────────────────────────────────
#
# Every sort here was already Ordinal. The COMPARISONS were not, and selection is what
# decides which files ship. PowerShell's `-eq` is case-insensitive AND culture-sensitive,
# `-ceq` is case-sensitive but STILL culture-sensitive, and a bare `String.StartsWith`
# is CurrentCulture. Measured on this host, with U+00AD SOFT HYPHEN in front of the path:
#
#   $p.StartsWith("training/")                              -> True   (culture)
#   $p.StartsWith("training/", [StringComparison]::Ordinal) -> False
#   $p -ceq ".env"   with a soft hyphen in front of $p      -> True   (!)
#   [string]::Equals($p, ".env", ::Ordinal)                 -> False
#   bash: case "$p" in ".env")                              -> no match
#
# A linguistic comparison treats an ignorable character as absent, so a tracked path
# carrying one is excluded — or refused — by this twin and shipped by the shell twin.
# Two manifests from one tree. `git` hands out bytes, the shell compares bytes, so this
# script compares bytes: OrdEq and OrdStarts are used for every path decision below.
function OrdEq($a, $b) {
    return [string]::Equals([string]$a, [string]$b, [System.StringComparison]::Ordinal)
}
function OrdStarts($s, $prefix) {
    return ([string]$s).StartsWith([string]$prefix, [System.StringComparison]::Ordinal)
}

###############################################################################
# -Verify: check an extracted bundle and stop
###############################################################################
# Defined before anything is built, because the person running it is at the far end of
# the transfer and has no repository — they have an extracted directory and this script,
# which ships inside that directory under ops/.
# ── The one list of paths that must never be inside a bundle ────────────────────
#
# `Get-SecretKind` IS that list, mirroring `secret_kind` in the shell twin one-for-one.
# It is a function rather than a comment claiming two blocks agree, because on the shell
# side that claim was false: the --verify list carried `*/.env.*` and the build list did
# not, so `backend/.env.production` was refused here and PACKAGED there, manifested, and
# then blessed by `--verify`. Both callers read this and nothing else — `Deny-Secrets` on
# the build side, `Test-LocalEdit` on the -Verify side, where a match means a file that
# cannot have arrived inside a bundle and is therefore a local edit rather than a damaged
# transfer: `Copy-Item .env.example .env` is step 4.3 of docs/PACKAGING.md, and
# ops/mediamtx.yml is rendered on the target.
#
# The last segment, compared with Ordinal, is what the shell twin's `${1##*/}` and `case`
# do to the byte. Returns the kind, or an empty string.
function Get-SecretKind($path) {
    if (OrdEq $path ".env.example") { return "" }
    $leaf = ([string]$path).Split("/")[-1]
    if ((OrdEq $leaf ".env") -or (OrdStarts $leaf ".env.")) { return "env" }
    if (OrdEq $path "ops/mediamtx.yml") { return "ingest" }
    return ""
}

function Test-LocalEdit($path) { return -not (OrdEq (Get-SecretKind $path) "") }

function Verify-Bundle($root) {
    $manifest = Join-Path $root "MANIFEST.txt"
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
        Die "$manifest does not exist; that directory is not an extracted bundle"
    }

    $bad = 0
    $checked = 0
    $entries = @()
    $listed = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($line in [System.IO.File]::ReadAllLines($manifest)) {
        if ($line -eq "" -or (OrdStarts $line "#") -or (OrdStarts $line "TOTAL ")) { continue }
        $entries += $line
        $want = $line.Substring(0, $line.IndexOf(" "))
        $path = $line.Substring($line.IndexOf("  ") + 2)
        [void]$listed.Add($path)
        $full = Join-Path $root $path
        if (-not (Test-Path -LiteralPath $full -PathType Leaf)) {
            Write-Host "  MISSING  $path" -ForegroundColor Red ; $bad++ ; continue
        }
        if ((Sha256File $full) -ne $want) {
            Write-Host "  CHANGED  $path" -ForegroundColor Red ; $bad++ ; continue
        }
        $checked++
    }

    # ── The other direction, and this is the half that was missing ──────────────
    #
    # A loop over the manifest can only ever prove that what the manifest NAMES is
    # intact. It cannot see a file the manifest does not name — and that is precisely
    # how this script shipped a bundle of 190 files with a 187-line manifest and then
    # printed "187 files verified" over it. A short bundle whose own verifier says it is
    # complete is the worst outcome this check can have, so the bundle is walked too.
    # -Force here for the same reason as everywhere else: without it the sweep is blind
    # to exactly the files the manifest was missing, and the check would agree with the
    # bug instead of catching it.
    # TrimEnd, because every relative path below is cut with Substring($rootFull.Length + 1)
    # and Resolve-Path keeps a trailing separator if the caller typed one. `-Verify dist/bundle/`
    # then shifted every path left by one character and reported all 189 of them UNLISTED —
    # exit 1, "do not deploy this copy", on a bundle that was perfectly intact. The shell
    # twin takes the trailing slash without complaint, so this was also a twin disagreement
    # about the same directory, and the failure lands on the stranger at the far end who
    # would re-transfer 169 MB and get the identical answer.
    $rootFull = (Resolve-Path -LiteralPath $root).Path
    if ($rootFull.Length -gt 1) {
        $rootFull = $rootFull.TrimEnd([System.IO.Path]::DirectorySeparatorChar, [char]'/')
    }
    foreach ($item in Get-ChildItem -LiteralPath $rootFull -Recurse -Force) {
        # NOT -File. That switch drops a symlink to a DIRECTORY, which the shell twin's
        # `find \( -type f -o -type l \)` reports, and the twins have to reach the same
        # verdict about the same directory or this check is worth nothing at the far end.
        # So every entry is walked and only a REAL directory is skipped: a symlink of
        # either kind is an entry the manifest does not name, which is exactly what this
        # sweep exists to find. -Recurse does not follow a symlinked directory (measured
        # on this host), so nothing here walks out of the bundle or around a cycle.
        if ($item.PSIsContainer -and -not $item.LinkType) { continue }
        if (OrdEq $item.Name "MANIFEST.txt") { continue }
        $rel = $item.FullName.Substring($rootFull.Length + 1).Replace("\", "/")
        if ($listed.Contains($rel)) { continue }
        if (Test-LocalEdit $rel) { continue }
        Write-Host "  UNLISTED $rel" -ForegroundColor Red ; $bad++
    }

    # The TOTAL line is re-derived, not trusted. A manifest with lines deleted from it
    # would otherwise verify perfectly: every remaining line matches, and nothing
    # notices the ones that are gone.
    $wantTotal = ""
    foreach ($line in [System.IO.File]::ReadAllLines($manifest)) {
        if (OrdStarts $line "TOTAL ") { $wantTotal = ($line -split "sha256=")[-1] }
    }
    $gotTotal = Sha256Text (($entries -join "`n") + "`n")
    if ($wantTotal -ne $gotTotal) {
        Write-Host "  TOTAL line does not match the lines above it: the manifest itself has been edited" -ForegroundColor Red
        $bad++
    }

    if ($bad -ne 0) {
        Die "$bad problem(s); $checked file(s) verified. Do not deploy this copy — transfer it again"
    }
    Good "$checked files verified against MANIFEST.txt, the manifest against itself, and the bundle against the manifest"
}

if ($Verify -ne "") {
    # Resolved before it is printed, not after: `-Verify .` is how this is almost always
    # run, and a banner reading "Verifying ." tells the person checking a transfer nothing
    # about WHICH copy was checked. The absolute path is the only useful thing to paste
    # into a handover note. ops/package.sh resolves in the same place.
    $VerifyRoot = (Resolve-Path -LiteralPath $Verify -ErrorAction SilentlyContinue)
    if (-not $VerifyRoot) { Die "$Verify is not a directory" }
    Step "Verifying $($VerifyRoot.Path)"
    Verify-Bundle $VerifyRoot.Path
    exit 0
}

###############################################################################
# 1. Version
###############################################################################
Push-Location $RepoRoot
try {

Step "1/6  Version"

$isGit = $false
& git rev-parse --git-dir *> $null
if ($LASTEXITCODE -eq 0) { $isGit = $true }

if ($Version -ne "") {
    $bundleVersion = $Version
    $commit = "(-Version was given; no commit recorded)"
    Info "version from -Version"
} elseif ($isGit) {
    # `--always` is what makes this work in a tree with no tags: describe falls back to
    # the short commit instead of failing with "No names found". `--dirty` is not
    # cosmetic — a bundle built over uncommitted edits cannot be reproduced from the
    # commit it names, and the person holding it three months from now has no other way
    # to find that out.
    $bundleVersion = (& git describe --tags --always --dirty) -join ""
    if ($LASTEXITCODE -ne 0 -or $bundleVersion -eq "") { $bundleVersion = "unknown" }
    $commit = (& git rev-parse HEAD) -join ""
    if ($LASTEXITCODE -ne 0 -or $commit -eq "") { $commit = "unknown" }
    if ($bundleVersion.EndsWith("-dirty", [System.StringComparison]::Ordinal)) {
        Warn "the working tree has uncommitted changes; this bundle cannot be rebuilt from $commit"
    }
} else {
    # Packaging an extracted bundle, or a tarball of the source. Not an error: it just
    # means the version cannot be derived, and saying so beats inventing one.
    $bundleVersion = "unknown"
    $commit = "unknown"
    Warn "not a git checkout; version recorded as 'unknown'"
}
$name = "sackcount-$bundleVersion"
Info "version $bundleVersion"
Info "commit  $commit"

###############################################################################
# 2. The file list
###############################################################################
Step "2/6  Choosing files"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Die "git is not on PATH; the file list comes from git ls-files"
}
if (-not $isGit) { Die "$RepoRoot is not a git checkout; run this from the repository" }

# core.quotepath=off so a non-ASCII path comes back as itself rather than as
# \303\251 escapes, which would be hashed under a name that does not exist.
$allPaths = @(& git -c core.quotepath=off ls-files)
if ($LASTEXITCODE -ne 0) { Die "git ls-files failed" }

# A tracked path containing a NEWLINE is the one shape the twins cannot both handle:
# ops/package.sh reads NUL-delimited records and survives it, and this script reads
# git's line-oriented output and would split the path in two — so the same tree would
# produce two different manifests and the byte-identity guarantee would be quietly
# false. Refused here, on both platforms, rather than left to differ.
# `git ls-files` QUOTES any path it has to escape: a name containing a newline comes back
# as the literal characters "we\nird.txt" — double quotes and a backslash-n — and not as a
# path. A leading double quote is therefore the signal, and it is the only signal available
# here.
#
# What used to be here compared the element count of `git ls-files -z` against the element
# count of `git ls-files`, mirroring the .sh. It could never fire: PowerShell splits a
# native command's output on newlines before the script gets to look at it, so both
# commands come back with the same element count whether or not a path contains a newline.
# The guard was dead for the whole life of this file, and the script instead crashed three
# steps later in Get-Item on the literal string `"we\nird.txt"`. Running this script from
# backend/tests/test_packaging.py is what found that; reading it did not.
#
# With core.quotepath=off a non-ASCII name is NOT quoted, so anything that reaches here has
# a control character, a double quote or a backslash in its name — every one of which this
# script would otherwise use verbatim as a path and fail on.
foreach ($p in $allPaths) {
    if (OrdStarts $p '"') {
        Die "a tracked path contains a newline, or another character git ls-files has to escape; it came back as $p. Rename it: the manifest is line-oriented, and this script cannot read such a path at all, so the two twins would disagree"
    }
}

function Test-Excluded($path) {
    foreach ($prefix in $ExcludeDirs) { if (OrdStarts $path $prefix) { return $true } }
    foreach ($file in $ExcludeFiles) { if (OrdEq $path $file) { return $true } }
    return $false
}

$ship = [System.Collections.Generic.List[string]]::new()
$skip = [System.Collections.Generic.List[string]]::new()
foreach ($path in $allPaths) {
    if (Test-Excluded $path) { $skip.Add($path) } else { $ship.Add($path) }
}

# Ordinal, so the order is by byte and not by the collation of whoever is running this.
# The shell twin sorts with `LC_ALL=C sort`, which is the same order.
$shipSorted = SortOrdinal $ship
if ($shipSorted.Count -eq 0) { Die "the file list is empty; nothing would be packaged" }

function Bytes-Of($paths) {
    $total = [long]0
    foreach ($p in $paths) { $total += (FileLength $p) }
    return $total
}
$shipBytes = Bytes-Of $shipSorted
$skipBytes = Bytes-Of $skip

# Sizes, measured rather than remembered. This is the claim the header makes, printed
# from the tree in front of us, so it is wrong loudly instead of quietly.
Info ("ship  {0,5} files  {1,8} MB" -f $shipSorted.Count, (Mb $shipBytes))
Info ("skip  {0,5} files  {1,8} MB   (excluded, see the header)" -f $skip.Count, (Mb $skipBytes))
$trainingPaths = @($skip | Where-Object { OrdStarts $_ "training/" })
$trainingBytes = if ($trainingPaths.Count -gt 0) { Bytes-Of $trainingPaths } else { 0 }
Info ("  of which training/  {0,5} files  {1,8} MB" -f $trainingPaths.Count, (Mb $trainingBytes))

# ── Nothing that is a secret, or that shelters one ──────────────────────────────
#
# `git ls-files` already cannot see `.env` or `ops/mediamtx.yml` — both are gitignored.
# This is the second lock, and it is here because the first one is a property of a
# *configuration file* somebody could change: a `git add -f .env`, or a future version
# of this script that walks the filesystem instead, and the bundle leaves with a working
# password in it. This system has no login of its own, so that password is the whole of
# its security.
# The list itself is `Get-SecretKind`, defined once beside `Test-LocalEdit` above. This
# function only decides what to SAY about a match; it does not decide what a match is.
function Deny-Secrets($paths) {
    foreach ($path in $paths) {
        $kind = Get-SecretKind $path
        if (OrdEq $kind "env") {
            Die "refusing to package ${path}: it is an environment file and may hold live credentials"
        }
        if (OrdEq $kind "ingest") {
            Die "refusing to package ops/mediamtx.yml: it is the RENDERED ingest config and contains the publish password. Ship ops/mediamtx.template.yml, which is what is in the list"
        }
    }
}
Deny-Secrets $shipSorted
Good "no environment file and no rendered ingest config in the list"

###############################################################################
# 3. Stage
###############################################################################
Step "3/6  Staging"

$stage = Join-Path $Out $name
if (Test-Path -LiteralPath $stage) {
    Info "removing the previous $stage"
    Remove-Item -LiteralPath $stage -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $stage | Out-Null

foreach ($path in $shipSorted) {
    $dest = Join-Path $stage $path
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath $path -Destination $dest
}
Good "$($shipSorted.Count) files staged into $stage"

###############################################################################
# 4. Images, if asked
###############################################################################
Step "4/6  Images"

if ($WithImages) {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Die "-WithImages needs docker on PATH" }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) { Die "-WithImages needs a running docker daemon (docker info failed)" }

    $missing = @()
    foreach ($image in $BundledImages) {
        & docker image inspect $image *> $null
        if ($LASTEXITCODE -ne 0) { $missing += $image }
    }
    if ($missing.Count -gt 0) {
        Write-Host ""
        Write-Host "These images are not on this host:" -ForegroundColor Red
        foreach ($image in $missing) { Write-Host "    $image" }
        Die "build and pull everything first — 'docker compose build && docker compose pull' — then run this again. A bundle missing an image looks complete and fails on a machine with no registry"
    }

    New-Item -ItemType Directory -Force -Path (Join-Path $stage "images") | Out-Null
    $imagesTar = Join-Path $stage "images/sackcount-images.tar"
    Info "saving $($BundledImages.Count) images (this takes a while and is mostly disk)"
    & docker save -o $imagesTar @BundledImages
    if ($LASTEXITCODE -ne 0) { Die "docker save failed" }
    Good "$(Mb (FileLength $imagesTar)) MB of images saved"
    Warn "docker save is not reproducible: its tar carries metadata that changes between runs, so THIS file's digest will differ from a second run of the same script on the same host. Every other digest in MANIFEST.txt is stable."
} else {
    Info "no images saved (the default). The target builds them."
}

###############################################################################
# 5. VERSION and MANIFEST.txt
###############################################################################
Step "5/6  VERSION and MANIFEST.txt"

# No date. See the header: a timestamp here would change the manifest digest on every
# run, and a digest that always changes is not a check.
$imagesWord = if ($WithImages) { "included" } else { "excluded" }
WriteLf (Join-Path $stage "VERSION") (
    "version $bundleVersion`n" +
    "commit  $commit`n" +
    "images  $imagesWord`n"
)

# Every file now in the staging directory, including VERSION and any image tar, and
# excluding only MANIFEST.txt itself — which cannot contain its own digest.
$stageFull = (Resolve-Path -LiteralPath $stage).Path
# -Force, and it is load-bearing. Without it this enumeration silently omits every
# dot-prefixed file on Unix — .env.example and frontend/.dockerignore in this tree — and
# the manifest ships two lines short of the bundle beside it. The .sh twin's `find` has
# no such notion of hidden, which is exactly how the two manifests came to differ.
$staged = SortOrdinal @(
    Get-ChildItem -LiteralPath $stageFull -File -Recurse -Force |
        Where-Object { $_.Name -ne "MANIFEST.txt" } |
        ForEach-Object { $_.FullName.Substring($stageFull.Length + 1).Replace("\", "/") }
)

$lines = [System.Collections.Generic.List[string]]::new()
$totalBytes = [long]0
foreach ($path in $staged) {
    $full = Join-Path $stageFull $path
    $lines.Add("$(Sha256File $full)  $path")
    $totalBytes += (FileLength $full)
}
# The total digest is over the LINES, not over a concatenation of the files: that way a
# file renamed but not changed moves the total, which a content-only digest would not
# notice.
$linesText = ($lines -join "`n") + "`n"
$totalSha = Sha256Text $linesText

WriteLf (Join-Path $stage "MANIFEST.txt") (
    "# sackcount deployment bundle`n" +
    "# sha256  path   (paths relative to this file, sorted bytewise, LF line endings)`n" +
    "# Check with:  ./ops/package.sh --verify .`n" +
    $linesText +
    "TOTAL $($lines.Count) files $totalBytes bytes sha256=$totalSha`n"
)

Good "MANIFEST.txt: $($lines.Count) files, $(Mb $totalBytes) MB"
Info "TOTAL sha256 $totalSha"

# Read it back with the same code the far end will run. A manifest that does not verify
# where it was written will not verify anywhere.
Verify-Bundle $stageFull

###############################################################################
# 6. Archive
###############################################################################
Step "6/6  Archive"

$archive = ""
if (-not $NoArchive) {
    $archive = Join-Path $Out "$name.tar.gz"
    if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive -Force }
    # Written to a .partial and renamed only once tar has exited 0. tar stopped by a full
    # disk exits non-zero with most of a file already written, and leaving that at the
    # canonical name hands the next person a tarball that looks finished. The rename is
    # the commit; the .partial is removed on failure so nothing plausible is left behind.
    #
    # bsdtar ships with Windows 10 1803 and later. -C so the tarball holds
    # `sackcount-<version>/...` and never the absolute path of whoever built it. No
    # --owner/--numeric-owner: GNU-only, and bsdtar would reject them.
    $partial = "$archive.partial"
    if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
    & tar -czf $partial -C $Out $name
    if ($LASTEXITCODE -ne 0) {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
        Die "tar failed (a full disk is the usual reason); $archive was NOT created, so there is no half-written tarball wearing the real name. Windows 10 1803+ has tar.exe; on an older host use 7-Zip and pass -NoArchive here"
    }
    Move-Item -LiteralPath $partial -Destination $archive
    Good "$archive  ($(Mb (FileLength $archive)) MB)"
    Info "sha256 $(Sha256File $archive)"
} else {
    Info "-NoArchive: the staging directory is the bundle"
}

###############################################################################
# What the target machine now needs
###############################################################################
Write-Host ""
Write-Host "== What the target machine needs ==" -ForegroundColor DarkGray

if ($WithImages) {
    Write-Host @"
  MODE: -WithImages (air-gapped).

  Nothing to download. The target needs Docker and Docker Compose installed, and
  nothing else — no registry, no PyPI, no npm.

    docker load -i images/sackcount-images.tar
    ./ops/deploy.sh --no-git --no-build

  NOT included, because a default ``up`` does not start it: bluenviron/mediamtx:1.9.3,
  which is only used by ``--profile ingest`` (a camera the Docker host cannot reach —
  ops/phone-over-internet.md). If you need that on an air-gapped host, save it
  separately: docker pull bluenviron/mediamtx:1.9.3 && docker save -o mediamtx.tar bluenviron/mediamtx:1.9.3
"@
} else {
    Write-Host "  MODE: -NoImages (the default)."
    Write-Host ""
    Write-Host "  The target needs Docker, Docker Compose, and network access to pull and"
    Write-Host "  build. ``./ops/deploy.sh --no-git`` does the build. It will fetch:"
    Write-Host ""
    foreach ($image in $BundledImages) {
        if (OrdStarts $image "sackcount-") { continue }
        Write-Host "    $image          (pulled)"
    }
    # From the Dockerfiles rather than a second hand-written list, so a changed base
    # image cannot leave this message stale.
    foreach ($dockerfile in @("backend/Dockerfile", "frontend/Dockerfile")) {
        $full = Join-Path $stage $dockerfile
        if (-not (Test-Path -LiteralPath $full -PathType Leaf)) { continue }
        foreach ($line in [System.IO.File]::ReadAllLines($full)) {
            if ($line -cmatch '^FROM ([^ ]+)') {
                Write-Host "    $($Matches[1])          (build base, $dockerfile)"
            }
        }
    }
    Write-Host ""
    Write-Host "    PyPI       — the backend image runs ``pip install``"
    Write-Host "    npm        — the frontend image runs ``npm ci``"
    Write-Host ""
    Write-Host "  If the target has no internet, rebuild this bundle with -WithImages."
}

Write-Host ""
Write-Host "== Next ==" -ForegroundColor DarkGray
if ($archive -ne "") {
    Write-Host "  Move $(Split-Path -Leaf $archive) to the target, then follow docs/PACKAGING.md §4."
} else {
    Write-Host "  $stage is the bundle. docs/PACKAGING.md §4 installs it."
}

} finally { Pop-Location }
