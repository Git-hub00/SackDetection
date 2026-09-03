#!/usr/bin/env bash
#
# ops/package.sh — build the offline deployment bundle.
#
#   ./ops/package.sh                 # the common case: source bundle, ~215 MB
#   ./ops/package.sh --with-images   # air-gapped target: adds `docker save`, ~+1 GB
#
# The runbook is docs/PACKAGING.md. This header is the summary, not the instructions.
#
# WHAT THIS IS FOR
#
# Somebody who has never seen this repository has to take ONE file to ONE machine,
# follow ONE document, and end up with a stack they can paste an RTSP URL into. A
# `git clone` is not that: it is ~554 MB across 9,185 files, and 346.1 MB of it —
# 8,826 files, 62% of the bytes — is `training/`, the model training pipeline. A
# deployer never runs it. Nothing under `backend/app/` imports it; the detector the
# stack loads is the `.onnx` file in `models/`, and `training/` is how that file was
# produced, not what runs it. So it is excluded.
#
# The figures above are printed by this script on every run, and this comment used to say
# that made the claim "checked rather than remembered". It does not: printing a number
# beside a reader is not comparing it to anything, and these four went stale for months
# while being printed every time. Only the bundle row in docs/PACKAGING.md is under test.
#
# WHAT COMES OUT
#
#   dist/sackcount-<version>/         the bundle, as a directory
#   dist/sackcount-<version>.tar.gz   the same thing, as one file to move
#
# and inside it a MANIFEST.txt with a sha256 for every file, so the person at the far
# end can prove the bytes that left are the bytes that arrived. `--verify` re-checks an
# extracted bundle against its own manifest.
#
# THE MANIFEST IS DETERMINISTIC, AND THAT IS A REQUIREMENT
#
# `ops/package.sh` and `ops/package.ps1` are twins: the same tree packaged on Linux,
# macOS and Windows must produce a BYTE-IDENTICAL MANIFEST.txt. That is what makes the
# sha256 worth printing — a digest that depends on which laptop built the bundle
# proves nothing about the bundle. So:
#
#   * the file list comes from `git ls-files`, not from walking the filesystem, so a
#     stray `node_modules`, a rendered `ops/mediamtx.yml` or somebody's `.env` cannot
#     be swept in by accident;
#   * paths are written with forward slashes and sorted bytewise (`LC_ALL=C`), because
#     PowerShell's default sort is culture-dependent and would reorder the file on a
#     Turkish-locale machine;
#   * every line ends LF, never CRLF;
#   * NOTHING in the bundle carries a build timestamp. A date in VERSION would change
#     the digest on every run and there would be nothing left to compare. The time you
#     built it is not a property of what you built.
#
# The one exception is `--with-images`: `docker save` writes non-reproducible metadata
# into its tar, so that file's digest differs between two runs of the same script on
# the same host. It is still manifested — the digest still proves the copy arrived
# intact — it just is not reproducible. This is stated in the output rather than
# quietly true.
#
# WHAT IS NOT IN HERE
#
# No secret, and no default for one. `.env` and `.env.*` are gitignored at every depth
# so `git ls-files` cannot reach them, and this script refuses to build a bundle that
# contains one anyway (see `secret_kind`, which is the whole of that list and is read by
# both the build side and `--verify`). Both halves of that sentence were needed: until
# this round `.gitignore` said only `.env`, so `backend/.env.production` was neither
# ignored nor refused, and it shipped. What ships is `.env.example`, whose every
# credential is a REPLACE_ME. The stack has no login of its own (BRD C6, risk R-06); the credentials
# in `.env` are the only ones that exist anywhere in it, and a bundle that arrived
# with working ones would be a breach in a tarball.

set -Eeuo pipefail

# ── Output ──────────────────────────────────────────────────────────────────────
# Defined first, because the very next thing this script does is resolve its own path
# and it has to be able to say so out loud when it cannot.
if [ -t 1 ]; then
    C_GRN=$'\033[32m'; C_YEL=$'\033[33m'; C_RED=$'\033[31m'; C_DIM=$'\033[2m'; C_OFF=$'\033[0m'
else
    C_GRN=""; C_YEL=""; C_RED=""; C_DIM=""; C_OFF=""
fi
step() { printf '\n%s== %s ==%s\n' "$C_DIM" "$*" "$C_OFF"; }
info() { printf '  %s\n' "$*"; }
ok()   { printf '  %s%s%s\n' "$C_GRN" "$*" "$C_OFF"; }
warn() { printf '  %sWARNING %s%s\n' "$C_YEL" "$*" "$C_OFF" >&2; }
die()  { printf '\n%sFAILED  %s%s\n' "$C_RED" "$*" "$C_OFF" >&2; exit 1; }

# ── Where we are ────────────────────────────────────────────────────────────────
# From the script's own path, not $PWD: this gets run from the repo root, from cron
# and from an editor's terminal, and `git ls-files` answers about the working
# directory.
#
# `readlink -f` IS NOT PORTABLE. It is GNU coreutils; the BSD readlink on macOS before
# 12.3 has no -f at all — it prints a usage line to stderr and NOTHING to stdout. That
# empty string used to flow straight through `dirname ""` -> `.` and `cd . && pwd` ->
# $PWD, so REPO_ROOT silently became the PARENT of wherever the operator was standing.
# If that parent is itself a git checkout, this script packaged the WRONG REPOSITORY
# and exited 0: somebody else's files in the bundle, somebody else's commit in VERSION,
# and a MANIFEST.txt that verified perfectly. `set -e` never fired, because the failure
# was three command substitutions deep and every one of them "succeeded".
#
# So it is probed, exactly the way sha256sum and stat are probed below, there is a
# pure-POSIX fallback that works with a BSD readlink, and if NOTHING on this host can
# resolve a path the script refuses instead of guessing.
if [ -n "$(readlink -f "$0" 2>/dev/null || true)" ]; then
    resolve_path() { readlink -f "$1"; }
elif [ -n "$(realpath "$0" 2>/dev/null || true)" ]; then
    resolve_path() { realpath "$1"; }
else
    # POSIX only: follow symlinks by hand, then let `cd`+`pwd` absolutise the directory.
    # `readlink` with no flags is on every BSD and on macOS.
    resolve_path() {
        local p="$1" d b n=0
        while [ -L "$p" ]; do
            n=$((n + 1))
            [ "$n" -le 40 ] || return 1      # a symlink loop
            d="$(dirname "$p")"
            b="$(readlink "$p")" || return 1
            case "$b" in /*) p="$b" ;; *) p="${d}/${b}" ;; esac
        done
        d="$(cd "$(dirname "$p")" 2>/dev/null && pwd)" || return 1
        printf '%s/%s' "$d" "$(basename "$p")"
    }
fi

SCRIPT_PATH="$(resolve_path "$0" 2>/dev/null || true)"
if [ -z "$SCRIPT_PATH" ] || [ ! -f "$SCRIPT_PATH" ]; then
    die "cannot resolve this script's own path from '$0'. Without it the repository root is a guess, and a guess here packages whatever tree happens to be one directory up, with a VERSION naming its commit and a manifest that verifies. Install GNU coreutils (readlink -f) or realpath, or run it from a shell whose readlink follows POSIX"
fi

SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Second lock, independent of HOW the path was resolved: the repository about to be read
# must be the one this script lives in. If some future resolution failure lands
# REPO_ROOT somewhere else, this is what refuses — the check is on the relationship, not
# on the mechanism, so it holds against the next variant of the same bug.
if [ "$SCRIPT_PATH" != "${REPO_ROOT}/ops/$(basename "$SCRIPT_PATH")" ]; then
    die "resolved this script to ${SCRIPT_PATH} but derived a repository root of ${REPO_ROOT}, and those two disagree. Refusing to package a tree this script was not pointed at"
fi

# ── What ships ──────────────────────────────────────────────────────────────────
#
# A DENY list over `git ls-files`, not an allow list, and that is a deliberate choice:
# with an allow list, a file added to the deployment (a new ops script, a new
# migration) is missing from the bundle until somebody remembers to add it here, and
# the failure shows up on the target machine. With a deny list the default is "ships",
# and the mistake is a bundle slightly larger than it needs to be.
#
# Directory prefixes. Order is fixed and asserted against ops/package.ps1.
EXCLUDE_DIRS=(
    "training/"                 # 346.1 MB / 8,826 files. The whole point. Nothing under
                                # backend/app imports it; models/*.onnx is its output.
    "backend/tests/"            # the test suite runs in the repository, not on the VM
    "frontend/src/__tests__/"   # same
    "programs/"                 # BRD and programme governance — not deployment
    "tools/"                    # developer analysis helpers
    ".claude/"                  # agent role prompts
    ".github/"                  # CI
)
# Exact paths.
EXCLUDE_FILES=(
    ".gitattributes"            # repository metadata; there is no repository at the far end
    ".gitignore"                # same
    "GATES.md"                  # 134 KB gate ledger; a governance record, not an instruction
    "frontend/src/test-setup.ts"  # loaded by vitest only, never by `vite build`
)

# Images a DEFAULT `docker compose up` starts, in bytewise order.
#
# Held here rather than parsed out of the compose file because both twins have to
# agree on it exactly, and two YAML parsers agreeing is a bigger bet than two lists
# being equal. backend/tests/test_packaging.py parses docker-compose.yml with a real
# YAML parser and asserts this list is exactly the set of images belonging to services
# with no `profiles:` — so a service added to compose without being added here fails a
# test rather than a deployment.
#
# `bluenviron/mediamtx` is deliberately absent: it sits behind `profiles: ["ingest"]`
# and a default `up` never starts it. --with-images says so in its output.
BUNDLED_IMAGES=(
    "minio/minio:RELEASE.2025-09-07T16-13-09Z"
    "postgres:16"
    "redis:7"
    "sackcount-api:latest"
    "sackcount-camera-workers:latest"
    "sackcount-frontend:latest"
    "sackcount-session-manager:latest"
    "sackcount-upload-worker:latest"
)

# ── Options ─────────────────────────────────────────────────────────────────────
WITH_IMAGES=0
OUT_DIR="${REPO_ROOT}/dist"
DO_ARCHIVE=1
VERIFY_DIR=""
VERSION_OVERRIDE=""

usage() {
    sed -n '2,/^[^#]/p' "$SCRIPT_PATH" | sed '$d' | sed 's/^#\{1,2\} \{0,1\}//;s/^#$//'
    cat <<'USAGE'

Options:
  --with-images      also `docker save` the images a default `up` starts, so the
                     target needs no registry at all. Adds roughly 1 GB.
  --no-images        the default. The target pulls base images and builds.
  --out DIR          where the bundle goes (default: <repo>/dist)
  --no-archive       leave the staging directory, do not write the .tar.gz
  --version STRING   override the version instead of asking git
  --verify DIR       check an already-extracted bundle against its own MANIFEST.txt
                     and exit; builds nothing
  -h, --help         this text
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --with-images)  WITH_IMAGES=1; shift ;;
        --no-images)    WITH_IMAGES=0; shift ;;
        --out)          OUT_DIR="${2:?--out needs a directory}"; shift 2 ;;
        --no-archive)   DO_ARCHIVE=0; shift ;;
        --version)      VERSION_OVERRIDE="${2:?--version needs a string}"; shift 2 ;;
        --verify)       VERIFY_DIR="${2:?--verify needs a directory}"; shift 2 ;;
        -h|--help)      usage; exit 0 ;;
        *)              echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

# ── sha256, wherever we are ─────────────────────────────────────────────────────
# `sha256sum` is coreutils and is not on macOS; `shasum -a 256` is Perl and is not on a
# minimal Linux image. Resolved once rather than at every file.
if command -v sha256sum >/dev/null 2>&1; then
    sha256_of() { sha256sum "$1" | cut -d' ' -f1; }
    sha256_stdin() { sha256sum | cut -d' ' -f1; }
elif command -v shasum >/dev/null 2>&1; then
    sha256_of() { shasum -a 256 "$1" | cut -d' ' -f1; }
    sha256_stdin() { shasum -a 256 | cut -d' ' -f1; }
else
    die "no sha256sum and no shasum on PATH; cannot write a manifest that can be checked"
fi

# `stat` takes different flags on GNU and BSD, and getting it wrong prints an error to
# stderr and an empty string to stdout — which would silently total to zero bytes.
if stat -c '%s' "$0" >/dev/null 2>&1; then
    size_of() { stat -c '%s' "$1"; }
else
    size_of() { stat -f '%z' "$1"; }
fi

# ── One temp directory, one trap ────────────────────────────────────────────────
# Created here, before --verify rather than inside the build, because --verify needs a
# scratch file too and a second mktemp is a second thing to leak. Three separate
# mktemps and an `rm -f` at the end of each block leaks a file every time the script
# dies in the middle, which is exactly when nobody is watching.
TMPD="$(mktemp -d)"

# The half-written tarball. `tar` stopped by a full disk (ENOSPC) or by a signal exits
# non-zero having ALREADY written most of a file, and if that file is sitting at the
# canonical dist/sackcount-<version>.tar.gz then the next person finds a tarball of the
# right name, the wrong length and no reason to doubt it. So tar writes to a .partial,
# the rename is the commit, and this trap removes the .partial on every path out —
# failure, Ctrl-C, or the SIGTERM of a CI job being cancelled.
ARCHIVE_PARTIAL=""
cleanup() {
    rm -rf "$TMPD"
    if [ -n "${ARCHIVE_PARTIAL:-}" ]; then rm -f "$ARCHIVE_PARTIAL"; fi
    :
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

###############################################################################
# --verify: check an extracted bundle and stop
###############################################################################
# Lives here, before anything is built, because the person running it is at the far
# end of the transfer and has no repository — they have an extracted directory and
# this script, which ships inside that directory under ops/.
# ── The one list of paths that must never be inside a bundle ────────────────────
#
# `secret_kind` IS that list. It is a function and not a comment asserting that two
# `case` statements agree, because that assertion has now been false twice. The previous
# version of this file wrote the list out here AND again inside `refuse_secrets` thirty
# lines below, under a comment claiming they were "one list". They were not: this copy
# carried `*/.env.*` and that one did not. `.gitignore` said only `.env`, so
# `backend/.env.production` was not ignored either — `git check-ignore` exits 1 on it and
# a plain `git add -A` sweeps it in with no `-f`. The result was a file the PowerShell
# twin refused and this one packaged, wrote into MANIFEST.txt, and then blessed through
# `--verify`: a live credential in a tarball whose own verifier called it complete.
#
# Both callers now read this function and nothing else:
#   * `refuse_secrets`, on the build side, turns a non-empty kind into a refusal;
#   * `is_local_edit`, on the --verify side, reads one as a file that cannot have arrived
#     inside a bundle, so finding it is a local edit rather than a damaged transfer:
#     `cp .env.example .env` is step 4.3 of docs/PACKAGING.md, and ops/mediamtx.yml is
#     rendered on the target by ops/make-ingest-config.sh (or .ps1). It said "by
#     ops/deploy.sh" until SAC-135 round 4: deploy.sh only RUNS preflight-ingest.sh, which
#     refuses when the file is absent. ops/package.ps1's twin comment was already correct,
#     so the two disagreed.
#
# Matched on the LAST SEGMENT rather than with a path glob. `.env.*` as a glob also
# swallows `.env.d/anything`, because a `case` `*` crosses `/`, while the PowerShell twin
# compares the last segment only — and the two have to select the same files from the
# same tree, or the byte-identical-manifest guarantee is quietly conditional on the tree
# containing no env file. Prints the kind or nothing, and never fails, so it is safe to
# call under `set -e`.
secret_kind() {
    if [ "$1" = ".env.example" ]; then return 0; fi
    case "${1##*/}" in
        .env|.env.*) printf 'env'; return 0 ;;
    esac
    if [ "$1" = "ops/mediamtx.yml" ]; then printf 'ingest'; fi
    return 0
}

is_local_edit() { [ -n "$(secret_kind "$1")" ]; }

verify_bundle() {
    local root="$1" manifest="$1/MANIFEST.txt"
    [ -f "$manifest" ] || die "$manifest does not exist; that directory is not an extracted bundle"

    local bad=0 checked=0 path want got
    local listed="${TMPD}/verify-listed" present="${TMPD}/verify-present"
    : > "$listed"
    while IFS= read -r line; do
        case "$line" in ''|'#'*|'TOTAL '*) continue ;; esac
        want="${line%% *}"
        path="${line#*  }"
        printf '%s\n' "$path" >> "$listed"
        if [ ! -f "${root}/${path}" ]; then
            printf '  MISSING  %s\n' "$path" >&2; bad=$((bad + 1)); continue
        fi
        got="$(sha256_of "${root}/${path}")"
        if [ "$got" != "$want" ]; then
            printf '  CHANGED  %s\n' "$path" >&2; bad=$((bad + 1)); continue
        fi
        checked=$((checked + 1))
    done < "$manifest"

    # ── The other direction, and this is the half that was missing ──────────────
    #
    # A loop over the manifest can only ever prove that what the manifest NAMES is
    # intact. It cannot see a file the manifest does not name, and that is not a
    # hypothetical: ops/package.ps1 skipped every dot-prefixed file for want of a
    # `-Force`, wrote a manifest two lines short of the bundle it had just staged, and
    # this function declared it good — 187 files verified, exit 0, with .env.example
    # unmanifested and therefore permanently unverifiable at the far end. A short
    # bundle whose own verifier says it is complete is the worst outcome this check can
    # have, so the bundle is walked as well and compared back.
    #
    # It also closes the other direction of `--verify`: a file ADDED to an extracted
    # bundle used to pass silently.
    # `-type f` alone walked past every symlink in the bundle, and a symlink is a file
    # the manifest does not name: `ln -s /etc/hostname leaked-pointer` inside an extracted
    # bundle passed this check with "verified" and exit 0, while the PowerShell twin
    # reported UNLISTED and exited 1 on the same directory. So both types are listed. No
    # `-L`: find must report the link itself rather than descend through it, both because
    # a symlinked directory is itself the unaccounted entry and because following one out
    # of the bundle is how this loop would hang on a cycle.
    ( cd "$root" && find . \( -type f -o -type l \) ! -name MANIFEST.txt -print | sed 's|^\./||' ) \
        | LC_ALL=C sort > "$present"
    LC_ALL=C sort -o "$listed" "$listed"
    while IFS= read -r path; do
        [ -n "$path" ] || continue
        if is_local_edit "$path"; then continue; fi
        printf '  UNLISTED %s\n' "$path" >&2; bad=$((bad + 1))
    done < <(LC_ALL=C comm -13 "$listed" "$present")

    # The TOTAL line is re-derived, not trusted. A manifest with lines deleted from it
    # would otherwise verify perfectly: every remaining line matches, and nothing
    # notices the ones that are gone.
    local want_total got_total
    want_total="$(sed -n 's/^TOTAL .*sha256=//p' "$manifest")"
    got_total="$(grep -v -e '^#' -e '^TOTAL ' -e '^$' "$manifest" | sha256_stdin)"
    if [ "$want_total" != "$got_total" ]; then
        printf '  TOTAL line does not match the lines above it: the manifest itself has been edited\n' >&2
        bad=$((bad + 1))
    fi

    if [ "$bad" -ne 0 ]; then
        die "$bad problem(s); ${checked} file(s) verified. Do not deploy this copy — transfer it again"
    fi
    ok "${checked} files verified against MANIFEST.txt, the manifest against itself, and the bundle against the manifest"
}

if [ -n "$VERIFY_DIR" ]; then
    # Resolved before it is printed, not after: `--verify .` is how this is almost always
    # run, and a banner reading "Verifying ." tells the person checking a transfer nothing
    # about WHICH copy was checked. The absolute path is the only useful thing to paste
    # into a handover note. ops/package.ps1 resolves in the same place.
    VERIFY_DIR="$(cd "$VERIFY_DIR" 2>/dev/null && pwd)" \
        || die "$VERIFY_DIR is not a directory"
    step "Verifying ${VERIFY_DIR}"
    verify_bundle "$VERIFY_DIR"
    exit 0
fi

###############################################################################
# 1. Version
###############################################################################
cd "${REPO_ROOT}"
step "1/6  Version"

if [ -n "$VERSION_OVERRIDE" ]; then
    VERSION="$VERSION_OVERRIDE"
    COMMIT="(--version was given; no commit recorded)"
    info "version from --version"
elif git rev-parse --git-dir >/dev/null 2>&1; then
    # `--always` is what makes this work in a tree with no tags: describe falls back to
    # the short commit instead of failing with "No names found". `--dirty` is not
    # cosmetic — a bundle built over uncommitted edits cannot be reproduced from the
    # commit it names, and the person holding it three months from now has no other
    # way to find that out.
    VERSION="$(git describe --tags --always --dirty 2>/dev/null || echo unknown)"
    COMMIT="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
    case "$VERSION" in
        *-dirty) warn "the working tree has uncommitted changes; this bundle cannot be rebuilt from ${COMMIT}" ;;
    esac
else
    # Packaging an extracted bundle, or a tarball of the source. Not an error: it just
    # means the version cannot be derived, and saying so beats inventing one.
    VERSION="unknown"
    COMMIT="unknown"
    warn "not a git checkout; version recorded as 'unknown'"
fi
NAME="sackcount-${VERSION}"
info "version ${VERSION}"
info "commit  ${COMMIT}"

###############################################################################
# 2. The file list
###############################################################################
step "2/6  Choosing files"

command -v git >/dev/null 2>&1 || die "git is not on PATH; the file list comes from git ls-files"
git rev-parse --git-dir >/dev/null 2>&1 || die "${REPO_ROOT} is not a git checkout; run this from the repository"

ALL_LIST="${TMPD}/all"; SHIP_LIST="${TMPD}/ship"; SKIP_LIST="${TMPD}/skip"
: > "$ALL_LIST"; : > "$SHIP_LIST"; : > "$SKIP_LIST"

# -z and NUL-delimited throughout: a path with a space in it is not hypothetical, and
# a word-split file list silently ships half a filename.
git ls-files -z > "$ALL_LIST"

# A tracked path containing a NEWLINE is the one shape the twins cannot both handle:
# this script reads NUL-delimited records and survives it, and ops/package.ps1 reads
# git's line-oriented output and would split the path in two — so the same tree would
# produce two different manifests and the byte-identity guarantee would be quietly
# false. Refused here, on both platforms, rather than left to differ.
NUL_N="$(tr -dc '\0' < "$ALL_LIST" | wc -c | tr -d ' ')"
LINE_N="$(tr '\0' '\n' < "$ALL_LIST" | grep -c '' || true)"
if [ "$NUL_N" != "$LINE_N" ]; then
    die "a tracked path contains a newline. Rename it: the manifest is line-oriented, and ops/package.ps1 cannot read such a path at all, so the two twins would disagree"
fi

# The filter, applied to one path. Kept as a function so the deny lists are read in
# one place and the two loops below cannot drift.
is_excluded() {
    local path="$1" prefix file
    for prefix in "${EXCLUDE_DIRS[@]}"; do
        case "$path" in "${prefix}"*) return 0 ;; esac
    done
    for file in "${EXCLUDE_FILES[@]}"; do
        [ "$path" = "$file" ] && return 0
    done
    return 1
}

while IFS= read -r -d '' path; do
    if is_excluded "$path"; then printf '%s\n' "$path" >> "$SKIP_LIST"
    else printf '%s\n' "$path" >> "$SHIP_LIST"
    fi
done < "$ALL_LIST"

# LC_ALL=C so the order is by byte, not by the collation of whoever is running this.
# The PowerShell twin sorts with StringComparer::Ordinal, which is the same order.
LC_ALL=C sort -o "$SHIP_LIST" "$SHIP_LIST"

SHIP_N="$(wc -l < "$SHIP_LIST" | tr -d ' ')"
SKIP_N="$(wc -l < "$SKIP_LIST" | tr -d ' ')"
[ "$SHIP_N" -gt 0 ] || die "the file list is empty; nothing would be packaged"

# Sizes, measured rather than remembered. This is the claim the header makes, printed
# from the tree in front of us, so it is wrong loudly instead of quietly.
bytes_of_list() { local total=0 p; while IFS= read -r p; do total=$((total + $(size_of "$p"))); done < "$1"; printf '%s' "$total"; }
SHIP_BYTES="$(bytes_of_list "$SHIP_LIST")"
SKIP_BYTES="$(bytes_of_list "$SKIP_LIST")"
mb() { awk -v b="$1" 'BEGIN { printf "%.1f", b / 1048576 }'; }

info "ship  $(printf '%5d' "$SHIP_N") files  $(printf '%8s' "$(mb "$SHIP_BYTES")") MB"
info "skip  $(printf '%5d' "$SKIP_N") files  $(printf '%8s' "$(mb "$SKIP_BYTES")") MB   (excluded, see the header)"
TRAINING_N="$(grep -c '^training/' "$SKIP_LIST" || true)"
TRAINING_BYTES=0
if [ "$TRAINING_N" -gt 0 ]; then
    grep '^training/' "$SKIP_LIST" > "${TMPD}/training"
    TRAINING_BYTES="$(bytes_of_list "${TMPD}/training")"
fi
info "  of which training/  $(printf '%5d' "$TRAINING_N") files  $(printf '%8s' "$(mb "$TRAINING_BYTES")") MB"

# ── Nothing that is a secret, or that shelters one ──────────────────────────────
#
# `git ls-files` already cannot see `.env` or `ops/mediamtx.yml` — both are gitignored.
# This is the second lock, and it is here because the first one is a property of a
# *configuration file* somebody could change: a `git add -f .env`, or a future version
# of this script that walks the filesystem instead, and the bundle leaves with a
# working password in it. This system has no login of its own, so that password is the
# whole of its security.
# The list itself is `secret_kind`, defined once beside `is_local_edit` above. This
# function only decides what to SAY about a match; it does not decide what a match is.
refuse_secrets() {
    local path kind
    while IFS= read -r path; do
        kind="$(secret_kind "$path")"
        case "$kind" in
            env)
                die "refusing to package ${path}: it is an environment file and may hold live credentials" ;;
            ingest)
                die "refusing to package ops/mediamtx.yml: it is the RENDERED ingest config and contains the publish password. Ship ops/mediamtx.template.yml, which is what is in the list" ;;
        esac
    done < "$1"
}
refuse_secrets "$SHIP_LIST"
ok "no environment file and no rendered ingest config in the list"

###############################################################################
# 3. Stage
###############################################################################
step "3/6  Staging"

STAGE="${OUT_DIR}/${NAME}"
if [ -e "$STAGE" ]; then
    info "removing the previous ${STAGE}"
    rm -rf "$STAGE"
fi
mkdir -p "$STAGE"

# cp one file at a time, creating parents. `cp --parents` is GNU-only and `rsync` is
# not guaranteed present on a macOS or a slim Linux host; a loop is slower and runs
# everywhere. `-p` preserves the executable bit, which is the difference between
# `./ops/deploy.sh` and `bash: ./ops/deploy.sh: Permission denied` at the far end.
while IFS= read -r path; do
    mkdir -p "${STAGE}/$(dirname "$path")"
    cp -p "$path" "${STAGE}/${path}"
done < "$SHIP_LIST"
ok "${SHIP_N} files staged into ${STAGE}"

###############################################################################
# 4. Images, if asked
###############################################################################
step "4/6  Images"

IMAGES_TAR=""
if [ "$WITH_IMAGES" -eq 1 ]; then
    command -v docker >/dev/null 2>&1 || die "--with-images needs docker on PATH"
    docker info >/dev/null 2>&1 || die "--with-images needs a running docker daemon (docker info failed)"

    missing=""
    for image in "${BUNDLED_IMAGES[@]}"; do
        docker image inspect "$image" >/dev/null 2>&1 || missing="${missing}    ${image}"$'\n'
    done
    if [ -n "$missing" ]; then
        printf '\nThese images are not on this host:\n%s\n' "$missing" >&2
        die "build and pull everything first — 'docker compose build && docker compose pull' — then run this again. A bundle missing an image looks complete and fails on a machine with no registry"
    fi

    mkdir -p "${STAGE}/images"
    IMAGES_TAR="${STAGE}/images/sackcount-images.tar"
    info "saving ${#BUNDLED_IMAGES[@]} images (this takes a while and is mostly disk)"
    docker save -o "$IMAGES_TAR" "${BUNDLED_IMAGES[@]}"
    ok "$(mb "$(size_of "$IMAGES_TAR")") MB of images saved"
    warn "docker save is not reproducible: its tar carries metadata that changes between runs, so THIS file's digest will differ from a second run of the same script on the same host. Every other digest in MANIFEST.txt is stable."
else
    info "no images saved (the default). The target builds them."
fi

###############################################################################
# 5. VERSION and MANIFEST.txt
###############################################################################
step "5/6  VERSION and MANIFEST.txt"

# No date. See the header: a timestamp here would change the manifest digest on every
# run, and a digest that always changes is not a check.
{
    printf 'version %s\n' "$VERSION"
    printf 'commit  %s\n' "$COMMIT"
    printf 'images  %s\n' "$([ "$WITH_IMAGES" -eq 1 ] && echo included || echo excluded)"
} > "${STAGE}/VERSION"

# Every file now in the staging directory, including VERSION and any image tar, and
# excluding only MANIFEST.txt itself — which cannot contain its own digest.
STAGED_LIST="${TMPD}/staged"
( cd "$STAGE" && find . -type f ! -name MANIFEST.txt -print | sed 's|^\./||' | LC_ALL=C sort ) > "$STAGED_LIST"

LINES="${TMPD}/lines"
while IFS= read -r path; do
    printf '%s  %s\n' "$(sha256_of "${STAGE}/${path}")" "$path"
done < "$STAGED_LIST" > "$LINES"

TOTAL_N="$(wc -l < "$LINES" | tr -d ' ')"
TOTAL_BYTES=0
while IFS= read -r path; do TOTAL_BYTES=$((TOTAL_BYTES + $(size_of "${STAGE}/${path}"))); done < "$STAGED_LIST"
# The total digest is over the LINES, not over a concatenation of the files: that way
# a file renamed but not changed moves the total, which a content-only digest would
# not notice.
TOTAL_SHA="$(sha256_stdin < "$LINES")"

{
    printf '# sackcount deployment bundle\n'
    printf '# sha256  path   (paths relative to this file, sorted bytewise, LF line endings)\n'
    printf '# Check with:  ./ops/package.sh --verify .\n'
    cat "$LINES"
    printf 'TOTAL %s files %s bytes sha256=%s\n' "$TOTAL_N" "$TOTAL_BYTES" "$TOTAL_SHA"
} > "${STAGE}/MANIFEST.txt"

ok "MANIFEST.txt: ${TOTAL_N} files, $(mb "$TOTAL_BYTES") MB"
info "TOTAL sha256 ${TOTAL_SHA}"

# Read it back with the same code the far end will run. A manifest that does not
# verify where it was written will not verify anywhere.
verify_bundle "$STAGE"

###############################################################################
# 6. Archive
###############################################################################
step "6/6  Archive"

ARCHIVE=""
if [ "$DO_ARCHIVE" -eq 1 ]; then
    ARCHIVE="${OUT_DIR}/${NAME}.tar.gz"
    rm -f "$ARCHIVE"
    # Written to a .partial and renamed only once tar has exited 0. `tar` stopped by a
    # full disk exits 2 with most of a file already on disk; leaving that at the
    # canonical name hands the next person a tarball that looks finished. The rename is
    # the commit, and the EXIT trap removes the .partial on every other path out.
    #
    # -C so the tarball holds `sackcount-<version>/...` and never the absolute path of
    # whoever built it. No --owner/--numeric-owner: those are GNU-only and bsdtar on
    # macOS and Windows would reject them.
    ARCHIVE_PARTIAL="${ARCHIVE}.partial"
    rm -f "$ARCHIVE_PARTIAL"
    tar -czf "$ARCHIVE_PARTIAL" -C "$OUT_DIR" "$NAME" \
        || die "tar failed writing $(basename "$ARCHIVE_PARTIAL") (a full disk is the usual reason). ${ARCHIVE} was NOT created, so there is no half-written tarball wearing the real name"
    mv "$ARCHIVE_PARTIAL" "$ARCHIVE"
    ARCHIVE_PARTIAL=""
    ok "$ARCHIVE  ($(mb "$(size_of "$ARCHIVE")") MB)"
    ARCHIVE_SHA="$(sha256_of "$ARCHIVE")"
    info "sha256 ${ARCHIVE_SHA}"
else
    info "--no-archive: the staging directory is the bundle"
fi

###############################################################################
# What the target machine now needs
###############################################################################
printf '\n%s== What the target machine needs ==%s\n' "$C_DIM" "$C_OFF"

if [ "$WITH_IMAGES" -eq 1 ]; then
    cat <<REPORT
  MODE: --with-images (air-gapped).

  Nothing to download. The target needs Docker and Docker Compose installed, and
  nothing else — no registry, no PyPI, no npm.

    docker load -i images/sackcount-images.tar
    ./ops/deploy.sh --no-git --no-build

  NOT included, because a default \`up\` does not start it: bluenviron/mediamtx:1.9.3,
  which is only used by \`--profile ingest\` (a camera the Docker host cannot reach —
  ops/phone-over-internet.md). If you need that on an air-gapped host, save it
  separately: docker pull bluenviron/mediamtx:1.9.3 && docker save -o mediamtx.tar bluenviron/mediamtx:1.9.3
REPORT
else
    printf '  MODE: --no-images (the default).\n\n'
    printf '  The target needs Docker, Docker Compose, and network access to pull and\n'
    printf '  build. `./ops/deploy.sh --no-git` does the build. It will fetch:\n\n'
    for image in "${BUNDLED_IMAGES[@]}"; do
        case "$image" in sackcount-*) continue ;; esac
        printf '    %s          (pulled)\n' "$image"
    done
    # From the Dockerfiles rather than a second hand-written list, so a changed base
    # image cannot leave this message stale.
    for dockerfile in backend/Dockerfile frontend/Dockerfile; do
        [ -f "${STAGE}/${dockerfile}" ] || continue
        while IFS= read -r base; do
            printf '    %s          (build base, %s)\n' "$base" "$dockerfile"
        done < <(sed -n 's/^FROM \([^ ]*\).*/\1/p' "${STAGE}/${dockerfile}")
    done
    printf '\n    PyPI       — the backend image runs `pip install`\n'
    printf '    npm        — the frontend image runs `npm ci`\n\n'
    printf '  If the target has no internet, rebuild this bundle with --with-images.\n'
fi

printf '\n%s== Next ==%s\n' "$C_DIM" "$C_OFF"
if [ -n "$ARCHIVE" ]; then
    printf '  Move %s to the target, then follow docs/PACKAGING.md §4.\n' "$(basename "$ARCHIVE")"
else
    printf '  %s is the bundle. docs/PACKAGING.md §4 installs it.\n' "$STAGE"
fi
