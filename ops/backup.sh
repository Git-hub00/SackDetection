#!/usr/bin/env bash
# Nightly backup (TDD §12): pg_dump + config snapshot to /data/backups, 7-day rotation.
set -euo pipefail

# Cron runs with an arbitrary cwd; docker compose discovers its file from cwd
# and the tar paths below are relative — anchor to the repo root and load the
# site's .env so POSTGRES_* match reality instead of falling back to defaults.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "${SCRIPT_DIR}/.."
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
KEEP_DAYS=7

mkdir -p "${BACKUP_DIR}"

# Database dump straight out of the compose postgres service.
docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-sackcount}" "${POSTGRES_DB:-sackcount}" \
  | gzip > "${BACKUP_DIR}/db-${STAMP}.sql.gz"

# Config snapshot (tunables + compose + env template — never .env itself).
tar czf "${BACKUP_DIR}/config-${STAMP}.tar.gz" config/ docker-compose.yml docker-compose.gpu.yml .env.example

# Rotate.
find "${BACKUP_DIR}" -name '*.gz' -mtime "+${KEEP_DAYS}" -delete

echo "backup complete: ${BACKUP_DIR} db-${STAMP}.sql.gz"
