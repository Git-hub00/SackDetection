#!/usr/bin/env bash
# Nightly backup (TDD §12): pg_dump + config snapshot to /data/backups, 7-day rotation.
set -euo pipefail

# Cron runs with an arbitrary cwd; docker compose discovers its file from cwd
# and the tar paths below are relative — anchor to the repo root.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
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
