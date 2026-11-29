#!/usr/bin/env bash
# Compose backup 服务内执行的每日备份任务。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=backup-lib.sh
source "$SCRIPT_DIR/backup-lib.sh"

BACKUP_ROOT="${BACKUP_ROOT:-/backups}"
LOG_FILE="$BACKUP_ROOT/backup.log"
mkdir -p "$BACKUP_ROOT"

TS="$(date +%Y%m%d-%H%M%S)"
DEST="$BACKUP_ROOT/$TS"
mkdir -p "$DEST/minio"

trap 'fail "容器备份中断"' ERR

log "==> 容器备份开始：$DEST"

log "==> pg_dump -Fc ..."
PGPASSWORD="$DB_PASSWORD" pg_dump -Fc \
  -h "${PGHOST:-postgres}" -p "${PGPORT:-5432}" -U "${PGUSER:-erp}" \
  -d "${PGDATABASE:-erp}" > "$DEST/erp.dump"

log "==> Redis RDB ..."
REDISCLI_AUTH="${REDIS_PASSWORD:-}" redis-cli -h "${REDIS_HOST:-redis}" --rdb - \
  > "$DEST/redis_dump.rdb"

log "==> MinIO mc mirror ..."
mc alias set local "${MINIO_ENDPOINT:-http://minio:9000}" \
  "${MINIO_USER:-minioadmin}" "${MINIO_PASSWORD:-}" >/dev/null
mc mb --ignore-existing local/erp-backups >/dev/null
mc mirror --overwrite local/erp-backups "$DEST/minio" >/dev/null

write_checksums "$DEST"
apply_retention
touch "$BACKUP_ROOT/.last_success"
log "==> 容器备份完成：$DEST"
