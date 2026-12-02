#!/usr/bin/env bash
# ==============================================================================
# Shopee Video Studio V3 — Nightly PostgreSQL 16 Backup Script (Oracle Ubuntu)
# Recommended Cron (03:00 daily):
#   0 3 * * * /opt/svs/v3/infra/scripts/backup_pg.sh >> /var/log/svs_pg_backup.log 2>&1
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${PROJECT_DIR:-$(cd "${SCRIPT_DIR}/../.." && pwd)}"
BACKUP_DIR="${BACKUP_DIR:-/opt/svs/backups}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"
POSTGRES_DB="${POSTGRES_DB:-svs_v3}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
DISK_WARN_PCT="${DISK_WARN_PCT:-80}"

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
FINAL_FILE="${BACKUP_DIR}/svs_v3_${TIMESTAMP}.sql.gz"
TMP_FILE="${FINAL_FILE}.tmp"

cleanup() {
    if [[ -f "${TMP_FILE}" ]]; then
        rm -f "${TMP_FILE}"
    fi
}
trap cleanup EXIT

mkdir -p "${BACKUP_DIR}"

echo "[$(date -Iseconds)] Starting PostgreSQL backup for database '${POSTGRES_DB}'..."

(
    cd "${PROJECT_DIR}"
    docker compose exec -T postgres pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" \
        | gzip -9 > "${TMP_FILE}"
)

if [[ ! -s "${TMP_FILE}" ]]; then
    echo "[$(date -Iseconds)] ERROR: Backup file is empty: ${TMP_FILE}" >&2
    exit 1
fi

gzip -t "${TMP_FILE}"
mv -f "${TMP_FILE}" "${FINAL_FILE}"

BACKUP_SIZE="$(du -h "${FINAL_FILE}" | awk '{print $1}')"
echo "[$(date -Iseconds)] Backup completed successfully: ${FINAL_FILE} (${BACKUP_SIZE})"

# Retain last 7 days of backups
find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'svs_v3_*.sql.gz' -mtime +"${RETENTION_DAYS}" -delete
echo "[$(date -Iseconds)] Retention policy applied (keep ${RETENTION_DAYS} days)."

# Disk utilization check (>= 80% warning)
DISK_USAGE_PCT="$(df -P "${BACKUP_DIR}" | awk 'NR==2 {gsub(/%/, "", $5); print $5}')"
if [[ -n "${DISK_USAGE_PCT}" && "${DISK_USAGE_PCT}" -ge "${DISK_WARN_PCT}" ]]; then
    echo "[$(date -Iseconds)] WARNING: Disk utilization on '${BACKUP_DIR}' is ${DISK_USAGE_PCT}% (>= ${DISK_WARN_PCT}%)." >&2
else
    echo "[$(date -Iseconds)] Disk utilization on '${BACKUP_DIR}': ${DISK_USAGE_PCT}% (OK)."
fi
