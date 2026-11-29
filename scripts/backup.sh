#!/usr/bin/env bash
#
# 宿主机在线备份 ERP 数据（PostgreSQL 自定义格式 + Redis RDB + MinIO 镜像）。
# 用法：
#   bash scripts/backup.sh                 # 备份，按 .env 保留策略清理
#   bash scripts/backup.sh --down          # 备份后执行 docker compose down
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi

# shellcheck source=backup-lib.sh
source "$SCRIPT_DIR/backup-lib.sh"

BACKUP_ROOT="${BACKUP_ROOT:-$PROJECT_ROOT/backups}"
LOG_FILE="$BACKUP_ROOT/backup.log"
mkdir -p "$BACKUP_ROOT"

DOWN_FLAG=""
for arg in "$@"; do
  case "$arg" in
    --down) DOWN_FLAG=1 ;;
  esac
done

TS="$(date +%Y%m%d-%H%M%S)"
DEST="$BACKUP_ROOT/$TS"
mkdir -p "$DEST/minio"

trap 'fail "备份过程中断"' ERR

log "==> 开始备份：$DEST"

log "==> 备份 PostgreSQL（pg_dump -Fc）..."
docker compose exec -T postgres pg_dump -Fc -U erp erp > "$DEST/erp.dump"
log "    erp.dump ($(du -h "$DEST/erp.dump" | cut -f1))"

log "==> 备份 Redis RDB ..."
docker compose exec -T redis redis-cli --rdb - > "$DEST/redis_dump.rdb"
log "    redis_dump.rdb ($(du -h "$DEST/redis_dump.rdb" | cut -f1))"

if [ -n "${MINIO_USER:-}" ] && [ -n "${MINIO_PASSWORD:-}" ]; then
  log "==> 镜像 MinIO 导出文件 ..."
  docker compose run --rm --entrypoint sh \
    -e "MC_HOST_local=http://${MINIO_USER}:${MINIO_PASSWORD}@minio:9000" \
    -v "$DEST/minio:/backup" \
    minio -c 'mc mb --ignore-existing local/erp-backups && mc mirror --overwrite local/erp-backups /backup' \
    || fail "MinIO 镜像失败"
else
  log "==> 跳过 MinIO 镜像（缺少 MINIO_USER/MINIO_PASSWORD）"
fi

write_checksums "$DEST"
apply_retention
touch "$BACKUP_ROOT/.last_success"
log "==> 备份完成：$DEST"

if [ -n "$DOWN_FLAG" ]; then
  log "==> 执行 docker compose down ..."
  docker compose down
fi
