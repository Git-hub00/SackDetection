#!/usr/bin/env bash
# Nightly backup (TDD §12): pg_dump + config snapshot to /data/backups, 7-day rotation.
set -euo pipefail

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
