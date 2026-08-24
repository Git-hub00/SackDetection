#!/usr/bin/env bash
# Nightly backup (TDD §12): pg_dump + config snapshot to /data/backups, 7-day rotation.
set -euo pipefail

# Cron runs with an arbitrary cwd; docker compose discovers its file from cwd
# and the tar paths below are relative — anchor to the repo root.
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
cd "${SCRIPT_DIR}/.."

BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
KEEP_DAYS=7

mkdir -p "${BACKUP_DIR}"

# Database dump straight out of the compose postgres service. POSTGRES_USER/DB
# are read inside the container (compose already parsed .env with its own
# dialect — sourcing .env as shell would break on passwords with spaces or $).
# Written to .tmp and moved only on success: a failed run must never leave a
# zero-byte .gz masquerading as a valid backup through the rotation window.
docker compose exec -T postgres sh -c 'exec pg_dump -U "${POSTGRES_USER:-sackcount}" "${POSTGRES_DB:-sackcount}"' \
  | gzip > "${BACKUP_DIR}/db-${STAMP}.sql.gz.tmp"
mv "${BACKUP_DIR}/db-${STAMP}.sql.gz.tmp" "${BACKUP_DIR}/db-${STAMP}.sql.gz"

# Config snapshot (tunables + compose + env template — never .env itself).
tar czf "${BACKUP_DIR}/config-${STAMP}.tar.gz" config/ docker-compose.yml docker-compose.gpu.yml .env.example

# Rotate.
find "${BACKUP_DIR}" -name '*.gz' -mtime "+${KEEP_DAYS}" -delete

echo "backup complete: ${BACKUP_DIR} db-${STAMP}.sql.gz"
