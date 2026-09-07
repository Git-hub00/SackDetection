#!/usr/bin/env bash
#
# ops/deploy.sh — deploy this stack on the VM, and put it back if the deploy is bad.
#
#   cd /opt/sackcount/SackDetection && sudo ./ops/deploy.sh
#
# The runbook is ops/DEPLOY.md. Read that first if you have not deployed this before;
# this header is the summary, not the instructions.
#
# What it does, in order:
#
#   1/9 Preflight      — docker, .env, credentials, compose syntax, media root.
#                        Nothing has changed on the host if this stage fails.
#   2/9 Record         — the current commit, the current database revision, and a
#                        `:previous` tag on every image now running. This is what a
#                        rollback restores.
#   3/9 Datastores up  — postgres, redis, minio, waited on their healthchecks. Before
#                        the backup because pg_dump needs postgres running, and before
#                        the build because a stack that cannot bring up its database
#                        should fail in ten seconds rather than after a five-minute
#                        image build.
#   4/9 Backup         — pg_dump BEFORE any migration runs. Refuses to continue if the
#                        dump cannot be written (--skip-backup overrides, deliberately).
#   5/9 Update         — git fast-forward (or a named --ref).
#   6/9 Build          — every image with a build section. All of them: `build api`
#                        builds ONE image and three workers silently keep old code.
#   7/9 Migrate        — `alembic upgrade head`. NOT automatic on api start; a deploy
#                        without this step fails later as `column ... does not exist`.
#   8/9 Start          — the rest of the stack.
#   9/9 Health gate    — through nginx, and it reads the PAYLOAD, not just the 200.
#                        An api with a dead database answers 200 on purpose.
#
#   Roll back          — on any failure from the build onward: restore the image tags,
#                        reset the tree, recreate. Never `down -v`. Never a volume.
#
# The step numbers are the ones the script prints, so a header and a console line can be
# read against each other. They were out of order here — the header listed the backup
# third and the datastores sixth, while the body runs datastores 3/9 and the backup 4/9 —
# and this header is the operator-facing summary of a script that can roll back
# production.
#
# It is idempotent: running it twice with nothing new to deploy ends in the same
# healthy state. It never destroys data — no `down -v`, no volume is ever removed,
# and the database is never downgraded (see rollback() for why).
#
# Exit codes, because they are the thing a cron or a wrapper should branch on:
#   0  deployed and healthy
#   1  deploy failed, rollback ran, the stack is healthy again on the OLD version
#   2  deploy failed, rollback ran, the stack is STILL unhealthy — a person is needed
#   3  preflight failed; nothing was changed
#   4  another deploy is already running

set -Eeuo pipefail

# ── Where we are ────────────────────────────────────────────────────────────────
# Resolved from the script's own path, not from $PWD: this is run from cron, from an
# SSH one-liner and by hand, and `docker compose` picks its file out of the working
# directory. Getting that wrong deploys nothing and says it succeeded.
# `readlink -f` is GNU. The BSD readlink on macOS before 12.3 has no -f: it prints a usage
# line to stderr and NOTHING to stdout, and that empty string flows through `dirname ""` ->
# `.` and `cd . && pwd` -> $PWD, so the line below silently resolves to the PARENT of
# wherever the operator was standing. `set -e` never fires, because every command
# substitution in the chain "succeeds". So it is probed, with a POSIX fallback, and it
# refuses rather than guessing. ops/package.sh carries the same probe and the reason why.
if [ -n "$(readlink -f "$0" 2>/dev/null || true)" ]; then
    resolve_path() { readlink -f "$1"; }
elif [ -n "$(realpath "$0" 2>/dev/null || true)" ]; then
    resolve_path() { realpath "$1"; }
else
    resolve_path() {
        local p="$1" d b n=0
        while [ -L "$p" ]; do
            n=$((n + 1)); [ "$n" -le 40 ] || return 1
            d="$(dirname "$p")"; b="$(readlink "$p")" || return 1
            case "$b" in /*) p="$b" ;; *) p="${d}/${b}" ;; esac
        done
        d="$(cd "$(dirname "$p")" 2>/dev/null && pwd)" || return 1
        printf '%s/%s' "$d" "$(basename "$p")"
    }
fi
SCRIPT_PATH="$(resolve_path "$0" 2>/dev/null || true)"
if [ -z "$SCRIPT_PATH" ] || [ ! -f "$SCRIPT_PATH" ]; then
    printf 'FAILED  cannot resolve this script'"'"'s own path from %s; refusing to guess the repository root\n' "$0" >&2
    exit 1
fi
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

# ── Options ─────────────────────────────────────────────────────────────────────
REF=""                                   # deploy this git ref instead of pulling
DO_GIT=1                                 # --no-git: deploy the tree as it stands
# The prefix of the images this stack builds locally, so step 2's filter and the rollback
# hint printed at the end cannot drift apart. They already had: the hint said
# `sackdetection-*` (the compose PROJECT prefix, which also names stale untagged images, so
# the glob looks plausible) while the tags only ever exist as `sackcount-*`. An operator
# following it during a rollback finds nothing to retag, at the one moment nobody has time
# to work out why.
IMAGE_PREFIX="sackcount-"
DO_BUILD=1                               # --no-build: reuse the images already built
DO_BACKUP=1                              # --skip-backup: no pre-migration dump
USE_GPU=0                                # --gpu: add docker-compose.gpu.yml
ALLOW_DIRTY=0                            # --allow-dirty: deploy over local edits
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-180}"  # seconds to wait for a healthy stack
DRY_RUN=0
BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
ENV_FILE="${DEPLOY_ENV_FILE:-}"          # empty = compose's own .env in the repo root

usage() {
    # Print the leading comment block and stop at the first line that is not a
    # comment, rather than at a hard-coded line number: a fixed range printed the
    # top of the code as soon as the header grew.
    sed -n '2,/^[^#]/p' "$SCRIPT_PATH" | sed '$d' \
        | sed 's/^#\{1,2\} \{0,1\}//;s/^#$//'
    cat <<'USAGE'

Options:
  --ref REF          deploy this branch/tag/commit instead of fast-forwarding
  --no-git           do not touch git; deploy the working tree as it is
  --no-build         do not rebuild images; deploy what is already built
  --skip-backup      skip the pre-migration pg_dump (you are choosing this risk)
  --gpu              add docker-compose.gpu.yml (needs the NVIDIA container toolkit)
  --allow-dirty      proceed with uncommitted changes in the tree
  --timeout SECONDS  how long to wait for health before rolling back (default 180)
  --dry-run          print every command, change nothing
  -h, --help         this text

Environment:
  BACKUP_DIR         where the pre-migration dump goes (default /data/backups)
  DEPLOY_ENV_FILE    an .env outside the repo, passed to compose as --env-file
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --ref)          REF="${2:?--ref needs a git ref}"; shift 2 ;;
        --no-git)       DO_GIT=0; shift ;;
        --no-build)     DO_BUILD=0; shift ;;
        --skip-backup)  DO_BACKUP=0; shift ;;
        --gpu)          USE_GPU=1; shift ;;
        --allow-dirty)  ALLOW_DIRTY=1; shift ;;
        --timeout)      HEALTH_TIMEOUT="${2:?--timeout needs seconds}"; shift 2 ;;
        --dry-run)      DRY_RUN=1; shift ;;
        -h|--help)      usage; exit 0 ;;
        *)              echo "unknown option: $1" >&2; usage >&2; exit 3 ;;
    esac
done

# ── Output ──────────────────────────────────────────────────────────────────────
if [ -t 1 ]; then
    C_RED=$'\033[31m'; C_GRN=$'\033[32m'; C_YEL=$'\033[33m'; C_DIM=$'\033[2m'; C_OFF=$'\033[0m'
else
    C_RED=""; C_GRN=""; C_YEL=""; C_DIM=""; C_OFF=""
fi
_stamp() { date '+%H:%M:%S'; }
step()  { printf '\n%s== %s ==%s\n' "$C_DIM" "$*" "$C_OFF"; }
info()  { printf '%s  %s\n' "$(_stamp)" "$*"; }
ok()    { printf '%s  %s%s%s\n' "$(_stamp)" "$C_GRN" "$*" "$C_OFF"; }
warn()  { printf '%s  %sWARNING %s%s\n' "$(_stamp)" "$C_YEL" "$*" "$C_OFF" >&2; }
fail()  { printf '%s  %sFAILED  %s%s\n' "$(_stamp)" "$C_RED" "$*" "$C_OFF" >&2; }
die_preflight() { fail "$*"; printf '\nNothing on this host was changed.\n' >&2; exit 3; }

# run: echo every command that touches the host, and honour --dry-run.
run() {
    printf '%s  %s+ %s%s\n' "$(_stamp)" "$C_DIM" "$*" "$C_OFF"
    [ "$DRY_RUN" -eq 1 ] && return 0
    "$@"
}

# ── compose wrapper ─────────────────────────────────────────────────────────────
COMPOSE_ARGS=(-f docker-compose.yml)
[ "$USE_GPU" -eq 1 ] && COMPOSE_ARGS+=(-f docker-compose.gpu.yml)
[ -n "$ENV_FILE" ] && COMPOSE_ARGS=(--env-file "$ENV_FILE" "${COMPOSE_ARGS[@]}")
dc() { docker compose "${COMPOSE_ARGS[@]}" "$@"; }
dcrun() { run docker compose "${COMPOSE_ARGS[@]}" "$@"; }

# ── One deploy at a time ────────────────────────────────────────────────────────
# Two concurrent deploys race on the image tags and on `alembic upgrade head`, and
# the losing one rolls the winner back. flock is in util-linux; if it is somehow
# absent we say so rather than silently dropping the guard.
LOCK_FILE="${TMPDIR:-/tmp}/sackcount-deploy.lock"
if command -v flock >/dev/null 2>&1; then
    # fd-based, and not `exec flock ... "$0" "$@"`: re-execing the script through flock
    # throws away the exit code we want to report and re-runs argument parsing. The
    # lock is held for the whole run because the shell keeps fd 9 open.
    exec 9>"$LOCK_FILE"
    if ! flock --nonblock 9; then
        fail "another deploy is already running (lock: ${LOCK_FILE})"
        exit 4
    fi
else
    warn "flock not found — running without the concurrent-deploy guard"
fi

# A net, not a handler: every failure that matters below is handled explicitly. This
# catches the ones that are not, and names the command rather than a line inside a
# helper function — "aborted on line 118" pointed at `"$@"` inside run(), which is
# true and useless.
trap 'fail "unhandled failure: ${BASH_COMMAND} (called from line ${BASH_LINENO[0]:-$LINENO})"; printf "\nThe stack may be part-deployed. Check: docker compose ps\n" >&2' ERR

###############################################################################
# 1. Preflight — everything that can be checked before anything is changed
###############################################################################
step "1/9  Preflight"

command -v docker >/dev/null 2>&1 || die_preflight "docker is not installed"
docker version --format '{{.Server.Version}}' >/dev/null 2>&1 \
    || die_preflight "the docker daemon is not reachable (try: sudo systemctl start docker, or run this with sudo)"
docker compose version >/dev/null 2>&1 \
    || die_preflight "the 'docker compose' plugin is missing (this stack needs Compose v2; 'docker-compose' v1 will not do)"
info "docker $(docker version --format '{{.Server.Version}}'), compose $(docker compose version --short)"

# .env, and the credentials in it. Compose would refuse the stack itself — every
# secret in docker-compose.yml is `${VAR:?}` with no default — but it would do so
# AFTER the build, and the message is nicer here.
if [ -n "$ENV_FILE" ]; then
    [ -f "$ENV_FILE" ] || die_preflight "DEPLOY_ENV_FILE=${ENV_FILE} does not exist"
    ENV_PATH="$ENV_FILE"
else
    [ -f "${REPO_ROOT}/.env" ] || die_preflight ".env not found. Copy .env.example to .env and fill it in (ops/DEPLOY.md §2)"
    ENV_PATH="${REPO_ROOT}/.env"
fi

# Read values without sourcing the file: a password containing a space, a '$' or a
# backtick is legal in .env and is not legal shell.
env_value() { sed -n "s/^[[:space:]]*$1=//p" "$ENV_PATH" | head -n1; }
for key in POSTGRES_PASSWORD DATABASE_URL REDIS_URL MINIO_ACCESS_KEY MINIO_SECRET_KEY; do
    value="$(env_value "$key")"
    [ -n "$value" ] || die_preflight "${key} is missing or empty in ${ENV_PATH}. Every credential this stack uses is required and has no default — see .env.example"
done

# The placeholders in .env.example are not passwords. On a host reachable from the
# internet with no login in front of it (R-06), shipping one is the whole breach.
#
# SCANNED, not listed. This was a hand-written list of three keys, and the list was wrong
# in both directions at once:
#
#   * it MISSED DATABASE_URL, MINIO_ACCESS_KEY and MTX_PUBLISH_USER. DATABASE_URL is the
#     one .env.example spends twenty lines on, because the password appears in it twice in
#     two encodings — so the placeholder most likely to survive an edit was the one nobody
#     checked, and it sailed through preflight to fail an hour later in `alembic upgrade
#     head`, after a full build, the datastores and a pg_dump, and then roll back;
#   * it DEMANDED MTX_PUBLISH_PASS, which .env.example documents as optional and
#     `--profile ingest` only, and which nothing in this script or in the default stack
#     ever reads. So the documented happy path — `cp .env.example .env`, fill in the three
#     credentials the stack actually needs — was refused at the gate, while ci.yml
#     validates the same file and passes it. Two gates in one commit disagreeing about one
#     file is worse than either verdict.
#
# A scan cannot drift from the file it is scanning: a credential added to .env.example is
# covered the day it is added, with nobody having to remember this line exists.
# >>> preflight-placeholder-scan
# Markers, because backend/tests/test_deploy_preflight.py extracts what is between them
# and runs THIS code against generated .env files. Testing a copy of a preflight is
# testing a copy: the check that matters is the one that ships, and the reason this one is
# tested at all is that its predecessor refused the documented happy path while missing
# the three credentials most likely to be wrong. Keep the block self-contained — it may
# read ENV_PATH, COMPOSE_PROFILES and die_preflight, and nothing else.
INGEST_KEYS='MTX_PUBLISH_USER|MTX_PUBLISH_PASS'
# The ingest services carry `profiles: ["ingest"]`, so they are not started unless a
# profile selects them. `COMPOSE_PROFILES` is how docker compose is told, and it is what
# `dc`/`dcrun` inherit — so it is also the honest answer to "is this run deploying the
# ingest stack". Checked as a substring rather than an exact match because the variable is
# comma-separated and may name several.
case ",${COMPOSE_PROFILES:-}," in
    *,ingest,*) INGEST_KEYS='' ;;   # this run DOES deploy ingest, so those keys are required
esac
# Reduced to `<line>: <KEY>` and never the value. The whole point of the message is which
# lines still need editing, and a preflight that echoed the offending lines verbatim would
# print half-edited credentials into a terminal, a CI log and whatever scrollback the
# operator later pastes into a ticket.
PLACEHOLDERS="$(
    grep -nE '^[[:space:]]*[A-Z0-9_]+=.*(REPLACE_ME|REPLACE|change-me|changeme|CHANGEME)' "$ENV_PATH" |
        sed -E 's/^([0-9]+):[[:space:]]*([A-Z0-9_]+)=.*/\1: \2/' || true
)"
if [ -n "$INGEST_KEYS" ] && [ -n "$PLACEHOLDERS" ]; then
    # Only the optional ingest keys are exempt, and only while this run is not deploying
    # them. Everything else is still a hard stop.
    PLACEHOLDERS="$(printf '%s\n' "$PLACEHOLDERS" | grep -vE ": (${INGEST_KEYS})\$" || true)"
fi
if [ -n "$PLACEHOLDERS" ]; then
    printf '\nStill holding a placeholder in %s:\n%s\n\n' "$ENV_PATH" "$PLACEHOLDERS" >&2
    die_preflight "${ENV_PATH} still has placeholder values from .env.example (the lines are listed above). Set real values — this stack has no login of its own, so these are the only credentials that exist"
fi
# <<< preflight-placeholder-scan
if [ "$(printf '%s' "$(env_value MINIO_SECRET_KEY)" | wc -c)" -lt 8 ]; then
    die_preflight "MINIO_SECRET_KEY is shorter than 8 characters; MinIO refuses to start and the whole stack waits on its healthcheck"
fi
ok ".env present, every credential set, no placeholders left"

dc config -q || die_preflight "docker-compose.yml did not validate — fix that before deploying"
ok "compose files validate"

# SAC-93. `dc config -q` above validates the FILE, not the host. It cannot test whether
# ops/mediamtx.yml exists, and nothing here used to: `grep -n mediamtx.yml ops/deploy.sh`
# returned nothing. So an operator who set a real long random publish password and forgot
# ops/make-ingest-config got a clean run of every check in this repository and port 1935
# published with MediaMTX's built-in defaults — anonymous publish, any IP.
#
# Delegated to ops/preflight-ingest.sh rather than inlined, because the operator who
# runs `docker compose --profile ingest up` by hand — ops/phone-over-internet.md §2 —
# needs the same check and must not get a second, differently-worded one. One script,
# two callers.
#
# Same COMPOSE_PROFILES test as the placeholder scan above: the ingest services carry
# `profiles: ["ingest"]`, so this run deploys them only if the profile selects them.
# Substring, because the variable is comma-separated and may name several.
# >>> preflight-ingest-gate
# Markers, because backend/tests/test_deploy_preflight.py extracts what is between them
# and RUNS THIS CODE against prepared trees. Naming the script in a comment is not the
# same as invoking it — a mutation that replaced the call with `true ||` left every
# text-matching assertion passing, which is the same "a check that reports success" shape
# as the defect this block exists for. Keep the block self-contained: it may read
# REPO_ROOT and COMPOSE_PROFILES and call die_preflight/ok/info, and nothing else.
case ",${COMPOSE_PROFILES:-}," in
    *,ingest,*)
        "${REPO_ROOT}/ops/preflight-ingest.sh" || die_preflight "the ingest preflight refused this host (see above). Port 1935 is public and has no login in front of it, so it does not start without the rendered config"
        ok "ingest preflight passed"
        ;;
    *)  info "not deploying the ingest profile; ops/preflight-ingest.sh not run" ;;
esac
# <<< preflight-ingest-gate

# The media root must exist and be writable by uid 10001 before the first `up`, or
# Docker creates it root-owned and every backend service loses write access to the
# volume it records into.
MEDIA_ROOT_HOST="$(env_value MEDIA_ROOT)"; MEDIA_ROOT_HOST="${MEDIA_ROOT_HOST:-./data}"
case "$MEDIA_ROOT_HOST" in /*) ;; *) MEDIA_ROOT_HOST="${REPO_ROOT}/${MEDIA_ROOT_HOST#./}" ;; esac
if [ ! -d "$MEDIA_ROOT_HOST" ]; then
    die_preflight "the media root ${MEDIA_ROOT_HOST} does not exist. Create it owned by the service user: sudo mkdir -p '${MEDIA_ROOT_HOST}' && sudo chown 10001:10001 '${MEDIA_ROOT_HOST}'"
fi
# `stat -c` is GNU and `stat -f` is BSD. Without the second form this reads `unknown` on
# every macOS run and then warns that the media root is owned by uid `unknown`, which is a
# false alarm about the one thing whose failure mode is silent.
MEDIA_OWNER="$(stat -c '%u' "$MEDIA_ROOT_HOST" 2>/dev/null \
    || stat -f '%u' "$MEDIA_ROOT_HOST" 2>/dev/null \
    || echo unknown)"
if [ "$MEDIA_OWNER" != "10001" ]; then
    warn "the media root ${MEDIA_ROOT_HOST} is owned by uid ${MEDIA_OWNER}, not 10001. The containers run as 10001 and will not be able to write clips or archives: sudo chown -R 10001:10001 '${MEDIA_ROOT_HOST}'"
fi

if [ "$USE_GPU" -eq 1 ] && ! docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q nvidia; then
    die_preflight "--gpu was given but this docker has no 'nvidia' runtime. Install the NVIDIA container toolkit (ops/install.md §1), or drop --gpu — the stack runs on CPU"
fi

if [ "$DO_GIT" -eq 1 ]; then
    git rev-parse --git-dir >/dev/null 2>&1 || die_preflight "${REPO_ROOT} is not a git checkout; use --no-git"
    if [ -z "$REF" ] && ! git rev-parse --abbrev-ref '@{upstream}' >/dev/null 2>&1; then
        die_preflight "this branch has no upstream to fast-forward from. Set one (git branch --set-upstream-to origin/<branch>), or pass --ref <ref>, or --no-git"
    fi
    if [ -n "$(git status --porcelain --untracked-files=no)" ] && [ "$ALLOW_DIRTY" -eq 0 ]; then
        git status --short --untracked-files=no >&2
        die_preflight "the working tree has uncommitted changes. A rollback resets this tree, so it would destroy them. Commit or stash them, or pass --allow-dirty and accept that"
    fi
fi

###############################################################################
# 2. Record the state a rollback returns to
###############################################################################
step "2/9  Recording the current state"

PREV_SHA=""
PREV_BRANCH=""
if git rev-parse --git-dir >/dev/null 2>&1; then
    PREV_SHA="$(git rev-parse HEAD)"
    PREV_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
    info "current commit ${PREV_SHA} on ${PREV_BRANCH}"
fi

# Tag every locally built image `:previous` so a rollback re-points a tag instead of
# rebuilding. Read out of the compose file rather than hard-coded, so a service added
# later is covered without anybody remembering to edit this list.
BUILT_IMAGES=()
while IFS= read -r image; do
    case "$image" in "${IMAGE_PREFIX}"*) BUILT_IMAGES+=("$image") ;; esac
done < <(dc config --images 2>/dev/null | sort -u)
info "locally built images: ${BUILT_IMAGES[*]:-none}"

ROLLBACK_TAGS_OK=1
for image in "${BUILT_IMAGES[@]:-}"; do
    [ -n "$image" ] || continue
    if docker image inspect "$image" >/dev/null 2>&1; then
        run docker tag "$image" "${image%:*}:previous"
    else
        ROLLBACK_TAGS_OK=0
        info "${image} does not exist yet (first deploy) — nothing to tag"
    fi
done
if [ "$ROLLBACK_TAGS_OK" -eq 1 ] && [ "${#BUILT_IMAGES[@]}" -gt 0 ]; then
    ok "every running image tagged :previous — a rollback will not need to rebuild"
else
    warn "not every image had a :previous tag to take. A rollback will rebuild from ${PREV_SHA:-the previous tree} instead, which is slower and can itself fail"
fi

###############################################################################
# 3. Datastores, then the pre-migration backup
###############################################################################
step "3/9  Datastores up"
# Before the backup, because pg_dump needs postgres running; and before the build,
# because a stack that cannot bring up its database should fail in ten seconds
# rather than after a five-minute image build.
WAIT_ARGS=()
if docker compose up --help 2>&1 | grep -q -- '--wait'; then
    WAIT_ARGS=(--wait --wait-timeout 180)
else
    warn "this Compose has no 'up --wait'; healthchecks will be polled by the health gate instead"
fi
if ! dcrun up -d "${WAIT_ARGS[@]}" postgres redis minio; then
    fail "postgres, redis or minio did not come up healthy"
    printf '\nNo new code has been built or started, so there is nothing to roll back.\n' >&2
    printf 'Look at:  docker compose logs postgres redis minio\n' >&2
    printf 'A wrong DATABASE_URL, a MINIO_SECRET_KEY under 8 characters, or a host port\n' >&2
    printf 'already in use are the usual causes — ops/DEPLOY.md §8.\n' >&2
    exit 3
fi
ok "postgres, redis and minio are up and healthy"

step "4/9  Pre-migration database backup"
PREDEPLOY_DUMP=""
if [ "$DO_BACKUP" -eq 0 ]; then
    warn "--skip-backup: no pre-migration dump was taken. A migration that goes wrong has nothing to restore from"
elif [ "$DRY_RUN" -eq 1 ]; then
    info "would pg_dump to ${BACKUP_DIR}"
else
    STAMP="$(date +%Y%m%d-%H%M%S)"
    PREDEPLOY_DUMP="${BACKUP_DIR}/predeploy-db-${STAMP}.sql.gz"
    mkdir -p "$BACKUP_DIR" || die_preflight "cannot create ${BACKUP_DIR}. Pass --skip-backup only if you have a backup elsewhere"
    # .tmp then mv, exactly as ops/backup.sh does: a failed dump must never leave a
    # zero-byte .gz that looks like a backup.
    if dc exec -T postgres sh -c 'exec pg_dump -U "${POSTGRES_USER:-sackcount}" "${POSTGRES_DB:-sackcount}"' \
        | gzip > "${PREDEPLOY_DUMP}.tmp"; then
        mv "${PREDEPLOY_DUMP}.tmp" "$PREDEPLOY_DUMP"
        ok "database dumped to ${PREDEPLOY_DUMP} ($(du -h "$PREDEPLOY_DUMP" | cut -f1))"
    else
        rm -f "${PREDEPLOY_DUMP}.tmp"
        fail "pg_dump failed"
        printf '\nRefusing to run migrations without a backup. Nothing has been changed.\nFix the dump, or accept the risk explicitly with --skip-backup.\n' >&2
        exit 3
    fi
fi

# The revision we are migrating FROM. Printed on rollback, because a rollback
# restores code and NOT the schema (see rollback()).
PREV_DB_REV="unknown"
if [ "$DRY_RUN" -eq 0 ]; then
    if docker image inspect sackcount-api:latest >/dev/null 2>&1; then
        PREV_DB_REV="$(dc run --rm --no-deps -T api alembic current 2>/dev/null | tr -d '\r' | grep -v '^$' | tail -n1 || true)"
        PREV_DB_REV="${PREV_DB_REV:-none (empty database)}"
    else
        # First deploy on this host: reading the revision would have to build the image
        # to do it, at the one moment the answer is certainly "none".
        PREV_DB_REV="none (no api image yet — first deploy)"
    fi
fi
info "database revision before this deploy: ${PREV_DB_REV}"

###############################################################################
# Rollback — used by every stage from here on
###############################################################################
rollback() {
    local reason="$1"
    trap - ERR
    step "ROLLBACK"
    fail "$reason"
    printf '\nPutting the previous version back. No volume is touched and no data is removed.\n\n' >&2

    # Images first: re-point :latest at what was running, so `up` below starts the
    # old code and so a later reboot does not quietly start the new code.
    local restored=1
    for image in "${BUILT_IMAGES[@]:-}"; do
        [ -n "$image" ] || continue
        if docker image inspect "${image%:*}:previous" >/dev/null 2>&1; then
            run docker tag "${image%:*}:previous" "$image"
        else
            restored=0
        fi
    done

    if [ -n "$PREV_SHA" ] && [ "$DO_GIT" -eq 1 ]; then
        # Return to the branch we started on and put it back where it was. Resetting
        # whatever branch --ref happened to leave us on would rewrite a branch this
        # deploy never owned; a detached HEAD is restored detached.
        if [ -n "$PREV_BRANCH" ] && [ "$PREV_BRANCH" != "HEAD" ]; then
            run git checkout --quiet "$PREV_BRANCH"
            run git reset --hard "$PREV_SHA"
        else
            run git checkout --quiet --detach "$PREV_SHA"
        fi
    fi

    if [ "$restored" -eq 0 ]; then
        warn "no :previous image for at least one service — rebuilding from ${PREV_SHA:-the current tree}"
        run docker compose "${COMPOSE_ARGS[@]}" build || fail "the rollback rebuild failed too"
    fi

    # --force-recreate, never `down`: the containers must come back on the old image,
    # and `down -v` would delete the database. There is no code path in this script
    # that removes a volume.
    dcrun up -d --force-recreate --remove-orphans || true

    printf '\n' >&2
    if wait_for_health "$((HEALTH_TIMEOUT / 2))"; then
        ok "rolled back to ${PREV_SHA:-the previous images} and the stack is healthy again"
        printf '\n%s\n' "The deploy did NOT go out. What to look at:" >&2
        printf '  docker compose logs --tail=200 api session-manager camera-workers\n' >&2
        [ -n "$PREDEPLOY_DUMP" ] && printf '  pre-deploy database dump: %s\n' "$PREDEPLOY_DUMP" >&2
        printf '  database revision before the deploy: %s\n' "$PREV_DB_REV" >&2
        printf '\n%s\n' "The DATABASE was not rolled back, on purpose: 'alembic downgrade' on a live" >&2
        printf '%s\n' "database can drop columns and the data in them, and these migrations are" >&2
        printf '%s\n' "additive — the previous code runs against the newer schema. If you do need the" >&2
        printf '%s\n' "old schema, that is a restore from the dump above and a decision for a person." >&2
        exit 1
    fi
    fail "the stack is STILL not healthy after the rollback — this needs a person now"
    printf '\n%s\n' "Start here:" >&2
    printf '  docker compose ps\n' >&2
    printf '  docker compose logs --tail=200\n' >&2
    [ -n "$PREDEPLOY_DUMP" ] && printf '  pre-deploy database dump: %s\n' "$PREDEPLOY_DUMP" >&2
    printf '  ops/DEPLOY.md §8 (when the health check fails)\n' >&2
    exit 2
}

###############################################################################
# The health gate
###############################################################################
# Asserted on the PAYLOAD, not on the status code. `/api/health` answers 200 with
# `"db": false` when the database is unreachable — deliberately, so the dashboard can
# explain the fault instead of refusing to load. A deploy that only looked at the 200
# is how a stack with a dead database was called a successful deploy.
#
# Fetched through nginx on port 80, which is the path a person actually uses: it
# proves the SPA is served AND that the /api proxy resolves the api container. Those
# have failed independently of the api being fine (a rebuilt api came back on a new
# address and every page answered 502 while the api logged a clean startup).
HEALTH_ASSERT_PY='
import json, sys
try:
    d = json.load(sys.stdin)
except Exception as exc:
    print("FAIL: /api/health did not return JSON: %s" % exc)
    raise SystemExit(1)
problems = []
if not d.get("db"):
    problems.append("the api cannot reach the database (health.db is false) — check DATABASE_URL and whether migrations ran")
if not d.get("redis"):
    problems.append("the api cannot reach redis (health.redis is false) — no counts and no heartbeats flow without it")
workers = d.get("workers") or {}
for name in ("session-manager", "camera-supervisor"):
    if not workers.get(name):
        problems.append("%s is not beating — NOTHING IS BEING COUNTED even though the dashboard loads" % name)
cameras = d.get("cameras") or []
offline = [c.get("name") or c.get("id") for c in cameras if c.get("status") == "OFFLINE"]
print("health: db=%s redis=%s workers=%s cameras=%d"
      % (bool(d.get("db")), bool(d.get("redis")),
         ",".join(sorted(k for k, v in workers.items() if v)) or "none", len(cameras)))
if offline:
    print("note: %d camera(s) offline, which is a camera or a URL and not this deploy: %s"
          % (len(offline), ", ".join(str(c) for c in offline)))
for p in problems:
    print("FAIL: " + p)
raise SystemExit(1 if problems else 0)
'

# Fetch /api/health through nginx. Uses the host's curl when there is one, and
# otherwise busybox wget inside the frontend container — so this works on a host with
# nothing installed but docker.
fetch_health() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --max-time 10 http://127.0.0.1/api/health 2>/dev/null
    else
        dc exec -T frontend wget -q -O - -T 10 http://127.0.0.1/api/health 2>/dev/null
    fi
}

# Is the DASHBOARD actually being served? Separate from the API on purpose: nginx can
# be perfectly healthy, proxy /api correctly, and serve nothing at / — that is exactly
# what a frontend image with no bundle in it looks like, and it presents as a blank
# page rather than as a failed deploy.
#
# The PAYLOAD, not the status code. This check used to compare `%{http_code}` to 200 and
# its own comment described the failure as "a 404", but that is not the failure: nginx
# answers 200 and serves its own placeholder when the frontend image has no bundle in it
# (ops/DEPLOY.md §3.1, SAC-72). A status-code check passes that, and ops/vm-autodeploy.sh
# then logs "deployed <sha> — healthy" over a dead dashboard with nobody watching. The
# title is asserted because it is the shortest string only the real app emits — the same
# thing ops/deploy-to-vm.sh greps for after a remote deploy, which was the only place in
# the repository that checked it. No line number: the commit that wrote this citation as
# ":205" also added three lines to that file's header and moved it to 208, inside the same
# diff. test_the_dashboard_title_is_the_same_string_everywhere_it_is_written pins the
# string in all three, and test_the_dashboard_gate_reads_the_body_and_not_the_status_code
# pins this function. Both in backend/tests/test_deploy_preflight.py, alongside
# test_every_test_name_cited_in_shipped_prose_exists, which now checks that the two names
# above resolve — the first version of this comment cited a test that did not exist, and
# that story is told in that test's own docstring rather than here, because a name written
# to explain a dead citation is indistinguishable from a dead citation.
DASHBOARD_MARK='<title>Sack Count</title>'
serves_dashboard() {
    local body
    if command -v curl >/dev/null 2>&1; then
        body="$(curl -sS --max-time 10 http://127.0.0.1/ 2>/dev/null || true)"
    else
        body="$(dc exec -T frontend wget -q -O - -T 10 http://127.0.0.1/ 2>/dev/null || true)"
    fi
    case "$body" in
        *"$DASHBOARD_MARK"*) return 0 ;;
        '') warn "/ returned nothing at all"; return 1 ;;
        *) warn "/ answered, but without ${DASHBOARD_MARK} — nginx is serving a placeholder, not the app"
           return 1 ;;
    esac
}

# Assert on the payload with python3 if the host has one, otherwise with the python
# inside the api container, which is guaranteed to exist because it runs the service.
assert_health() {
    if command -v python3 >/dev/null 2>&1; then
        python3 -c "$HEALTH_ASSERT_PY"
    else
        dc exec -T api python -c "$HEALTH_ASSERT_PY"
    fi
}

# A container that has exited or is restarting will never become healthy. Report it
# immediately instead of waiting out the whole timeout.
# NOTE the inverted return: 0 means "found something to report", because it is used as
# "if this finds trouble, stop waiting".
report_dead_containers() {
    local found=0 cid state name restarts
    while IFS= read -r cid; do
        [ -n "$cid" ] || continue
        read -r state name restarts <<<"$(docker inspect -f '{{.State.Status}} {{.Name}} {{.RestartCount}}' "$cid" 2>/dev/null || echo "unknown unknown 0")"
        case "$state" in
            running|created) [ "${restarts:-0}" -ge 3 ] && { fail "${name#/} has restarted ${restarts} times — it is crash-looping"; found=1; } ;;
            *) fail "${name#/} is ${state}"; found=1 ;;
        esac
    done < <(dc ps -aq 2>/dev/null)
    return $((1 - found))
}

wait_for_health() {
    local timeout="${1:-$HEALTH_TIMEOUT}" waited=0 payload="" last=""
    [ "$DRY_RUN" -eq 1 ] && { info "would wait up to ${timeout}s for a healthy stack"; return 0; }
    info "waiting up to ${timeout}s for the stack to report healthy"
    while [ "$waited" -lt "$timeout" ]; do
        if payload="$(fetch_health)" && [ -n "$payload" ]; then
            if last="$(printf '%s' "$payload" | assert_health 2>&1)"; then
                if serves_dashboard; then
                    printf '%s\n' "$last" | sed 's/^/    /'
                    printf '    dashboard: http://127.0.0.1/ serves the app (%s)\n' "$DASHBOARD_MARK"
                    return 0
                fi
                last="${last}
FAIL: the api is healthy but http://127.0.0.1/ does not serve ${DASHBOARD_MARK} — nginx is up and the dashboard bundle is not being served. Note this is a PAYLOAD check, not a status code: nginx answers 200 with its own placeholder when the frontend image has no bundle in it, which is the failure being caught here. Rebuild the frontend image"
            fi
        else
            last="no answer yet from http://127.0.0.1/api/health"
        fi
        sleep 5
        waited=$((waited + 5))
        if [ $((waited % 30)) -eq 0 ]; then
            info "still waiting (${waited}s/${timeout}s)"
            report_dead_containers && break
        fi
    done
    printf '%s\n' "${last:-no answer from /api/health}" | sed 's/^/    /' >&2
    report_dead_containers || true
    return 1
}

###############################################################################
# 5. Update the code
###############################################################################
step "5/9  Updating the checkout"
if [ "$DO_GIT" -eq 0 ]; then
    info "--no-git: deploying the tree as it stands"
elif [ -n "$REF" ]; then
    run git fetch --tags origin || rollback "git fetch failed"
    run git checkout --quiet "$REF" || rollback "git checkout ${REF} failed"
    ok "checked out ${REF} ($(git rev-parse --short HEAD))"
else
    run git fetch origin || rollback "git fetch failed"
    # --ff-only: a merge commit created unattended on a deploy host is a tree nobody
    # can reason about afterwards. If it will not fast-forward, that is a person's call.
    if ! run git merge --ff-only "@{upstream}"; then
        rollback "the checkout will not fast-forward onto its upstream. Sort the branch out by hand — this script will not create a merge commit on a deploy host"
    fi
    NEW_SHA="$(git rev-parse HEAD)"
    if [ "$NEW_SHA" = "$PREV_SHA" ]; then
        info "already at ${NEW_SHA} — nothing new to deploy, continuing anyway (this script is idempotent)"
    else
        ok "updated ${PREV_SHA:0:12} -> ${NEW_SHA:0:12}"
        git --no-pager log --oneline "${PREV_SHA}..${NEW_SHA}" | sed 's/^/    /' | head -20
    fi
fi

###############################################################################
# 6. Build
###############################################################################
step "6/9  Building images"
if [ "$DO_BUILD" -eq 0 ]; then
    info "--no-build: using the images already built"
else
    # No service names. `docker compose build api` builds ONE image, and the four
    # backend services have separate images from the same context — a deploy that
    # named only api left three workers running the previous code and looked
    # successful. The frontend is a separate image again and was missed the same way.
    # Naming nothing builds everything with a build section, including any service
    # added after this line was written.
    dcrun build --pull || rollback "the image build failed"
    ok "built: ${BUILT_IMAGES[*]:-nothing}"
fi

###############################################################################
# 7. Migrations
###############################################################################
step "7/9  Database migrations"
# NOT automatic on api start, whatever any older note says: session-manager crashed
# on `column sessions.human_count does not exist` for exactly this reason. Run before
# the new code starts, so the schema is ahead of the code rather than behind it.
if ! dcrun run --rm --no-deps -T api alembic upgrade head; then
    rollback "alembic upgrade head failed. The revision that failed was rolled back with its own transaction, but any revision that had already SUCCEEDED in this run is still applied — so the schema can sit between two versions. The pre-deploy dump is the way back to exactly the old one"
fi
if [ "$DRY_RUN" -eq 0 ]; then
    NEW_DB_REV="$(dc run --rm --no-deps -T api alembic current 2>/dev/null | tr -d '\r' | grep -v '^$' | tail -n1 || true)"
    ok "database revision: ${PREV_DB_REV} -> ${NEW_DB_REV:-unknown}"
fi

###############################################################################
# 8. Start everything
###############################################################################
step "8/9  Starting the stack"
# --remove-orphans: a service renamed or removed in the compose file leaves its old
# container running otherwise, which on this stack means two processes writing the
# same counts.
dcrun up -d --remove-orphans || rollback "docker compose up failed"

###############################################################################
# 9. Health gate
###############################################################################
step "9/9  Health check"
if ! wait_for_health "$HEALTH_TIMEOUT"; then
    rollback "the stack did not become healthy within ${HEALTH_TIMEOUT}s"
fi

trap - ERR
step "Deployed"
dc ps
cat <<SUMMARY

$( [ -n "$PREV_SHA" ] && printf 'commit    %s' "$(git rev-parse HEAD)" || true )
database  ${PREV_DB_REV} -> ${NEW_DB_REV:-unchanged}
$( [ -n "$PREDEPLOY_DUMP" ] && printf 'backup    %s' "$PREDEPLOY_DUMP" || true )
$( if [ "$DO_GIT" -eq 1 ] && [ -n "$PREV_SHA" ]; then
      printf 'rollback  ./ops/deploy.sh --ref %s   (or see ops/DEPLOY.md §6)' "$PREV_SHA"
   else
      # Under --no-git this script never moves HEAD, so PREV_SHA recorded in step 2 IS the
      # commit just deployed. Printing `--ref $PREV_SHA` here told the operator to redeploy
      # what they were trying to undo — a rollback hint that rolls nothing back, offered at
      # the one moment somebody is reading it in a hurry. The image tags are the real path
      # in this mode, so name them instead of guessing a commit.
      printf 'rollback  retag each %s*:previous -> :latest, then\n' "$IMAGE_PREFIX"
      printf '          docker compose up -d --force-recreate   (ops/DEPLOY.md §6)\n'
      printf '          no --ref is offered: --no-git deployed the tree as it stood, so\n'
      printf '          this script does not know which commit preceded it'
   fi )

The dashboard is on port 80. There is no login on it (BRD C6, risk R-06), so if the
cloud security group and host firewall are not restricted to the operator subnet,
this is now readable and writable by anyone on the internet. ops/DEPLOY.md §7.
SUMMARY
exit 0
