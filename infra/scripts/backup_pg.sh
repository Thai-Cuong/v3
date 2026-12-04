#!/usr/bin/env bash
# ==============================================================================
# Shopee Video Studio V3 — Nightly PostgreSQL 16 Backup Script (Oracle Ubuntu)
# Recommended Cron (03:00 daily):
#   0 3 * * * /opt/svs/v3/infra/scripts/backup_pg.sh >> /var/log/svs_pg_backup.log 2>&1
# ==============================================================================

set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${PROJECT_DIR:-$(cd "${SCRIPT_DIR}/../.." && pwd)}"

# Load non-empty backup/DB overrides from project .env if not already set in env
if [[ -f "${PROJECT_DIR}/.env" ]]; then
    while IFS='=' read -r raw_k raw_v || [[ -n "${raw_k}" ]]; do
        k="${raw_k#"${raw_k%%[![:space:]]*}"}"
        k="${k%"${k##*[![:space:]]}"}"
        [[ -z "${k}" || "${k}" == \#* ]] && continue
        v="${raw_v%$'\r'}"
        v="${v#"${v%%[![:space:]]*}"}"
        if [[ "${v}" == \"*\" ]]; then
            v="${v#\"}"
            v="${v%%\"*}"
        elif [[ "${v}" == \'*\' ]]; then
            v="${v#\'}"
            v="${v%%\'*}"
        else
            v="${v%%#*}"
            v="${v%"${v##*[![:space:]]}"}"
        fi
        case "${k}" in
            POSTGRES_USER) [[ -z "${POSTGRES_USER:-}" && -n "${v}" ]] && POSTGRES_USER="${v}" ;;
            POSTGRES_DB) [[ -z "${POSTGRES_DB:-}" && -n "${v}" ]] && POSTGRES_DB="${v}" ;;
            BACKUP_DIR) [[ -z "${BACKUP_DIR:-}" && -n "${v}" ]] && BACKUP_DIR="${v}" ;;
            RETENTION_DAYS) [[ -z "${RETENTION_DAYS:-}" && -n "${v}" ]] && RETENTION_DAYS="${v}" ;;
            DISK_WARN_PCT) [[ -z "${DISK_WARN_PCT:-}" && -n "${v}" ]] && DISK_WARN_PCT="${v}" ;;
        esac
    done < "${PROJECT_DIR}/.env"
fi

BACKUP_DIR="${BACKUP_DIR:-/opt/svs/backups}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"
POSTGRES_DB="${POSTGRES_DB:-svs_v3}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
DISK_WARN_PCT="${DISK_WARN_PCT:-80}"

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
FINAL_FILE="${BACKUP_DIR}/svs_v3_${TIMESTAMP}.sql.gz"
TMP_FILE="${FINAL_FILE}.tmp"
GLOBALS_FILE="${BACKUP_DIR}/globals_svs_v3_${TIMESTAMP}.sql.gz"
TMP_GLOBALS_FILE="${GLOBALS_FILE}.tmp"

cleanup() {
    if [[ -f "${TMP_FILE}" ]]; then
        rm -f "${TMP_FILE}"
    fi
    if [[ -f "${TMP_GLOBALS_FILE}" ]]; then
        rm -f "${TMP_GLOBALS_FILE}"
    fi
}
trap cleanup EXIT

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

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

# Best-effort dump of PostgreSQL global roles/grants after main DB backup is safely committed
GLOBALS_NOTE=""
if (
    cd "${PROJECT_DIR}"
    docker compose exec -T postgres pg_dumpall --globals-only -U "${POSTGRES_USER}" \
        | gzip -9 > "${TMP_GLOBALS_FILE}"
) && [[ -s "${TMP_GLOBALS_FILE}" ]] && gzip -t "${TMP_GLOBALS_FILE}"; then
    mv -f "${TMP_GLOBALS_FILE}" "${GLOBALS_FILE}"
    GLOBALS_NOTE=" + globals"
else
    rm -f "${TMP_GLOBALS_FILE}"
    echo "[$(date -Iseconds)] WARNING: Skipped pg_dumpall --globals-only (requires superuser role '${POSTGRES_USER}'). Main DB backup is intact." >&2
fi

BACKUP_SIZE="$(du -h "${FINAL_FILE}" | awk '{print $1}')"
echo "[$(date -Iseconds)] Backup completed successfully: ${FINAL_FILE} (${BACKUP_SIZE})${GLOBALS_NOTE}"

# Retain last 7 days of backups
find "${BACKUP_DIR}" -maxdepth 1 -type f \( -name 'svs_v3_*.sql.gz' -o -name 'globals_svs_v3_*.sql.gz' \) -mtime +"${RETENTION_DAYS}" -delete
echo "[$(date -Iseconds)] Retention policy applied (keep ${RETENTION_DAYS} days)."

# Disk utilization check (>= 80% warning)
DISK_USAGE_PCT="$(df -P "${BACKUP_DIR}" | awk 'NR==2 {gsub(/%/, "", $5); print $5}')"
if [[ -n "${DISK_USAGE_PCT}" && "${DISK_USAGE_PCT}" -ge "${DISK_WARN_PCT}" ]]; then
    echo "[$(date -Iseconds)] WARNING: Disk utilization on '${BACKUP_DIR}' is ${DISK_USAGE_PCT}% (>= ${DISK_WARN_PCT}%)." >&2
else
    echo "[$(date -Iseconds)] Disk utilization on '${BACKUP_DIR}': ${DISK_USAGE_PCT}% (OK)."
fi
