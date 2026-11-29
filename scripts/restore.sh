#!/usr/bin/env bash
#
# 从备份目录恢复 ERP 数据：校验 → 停写服务 → pg_restore → MinIO 回填 → 迁移 → 行数校验。
# 用法：bash scripts/restore.sh backups/20261129-120000 [--yes]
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

BACKUP_DIR="${1:-}"
ASSUME_YES=""
for arg in "$@"; do
  [ "$arg" = "--yes" ] && ASSUME_YES=1
done

if [ -z "$BACKUP_DIR" ] || [ ! -d "$BACKUP_DIR" ]; then
  echo "用法：bash scripts/restore.sh <备份目录> [--yes]" >&2
  exit 2
fi
[ -f "$BACKUP_DIR/erp.dump" ] || fail "缺少 erp.dump：$BACKUP_DIR"
[ -f "$BACKUP_DIR/SHA256SUMS" ] || fail "缺少 SHA256SUMS：$BACKUP_DIR"

verify_checksums "$BACKUP_DIR"

if [ -z "$ASSUME_YES" ]; then
  read -r -p "恢复会覆盖当前数据库，确认继续？[y/N] " answer
  case "$answer" in
    y | Y) ;;
    *) echo "已取消" && exit 0 ;;
  esac
fi

STOPPED=0
restart_services() {
  if [ "$STOPPED" = 1 ]; then
    docker compose up -d backend celery-worker celery-beat nginx >/dev/null 2>&1 || true
  fi
}
trap restart_services EXIT

log "==> 停止业务写入服务 ..."
docker compose stop backend celery-worker celery-beat nginx >/dev/null
STOPPED=1

log "==> pg_restore ..."
docker compose exec -T postgres pg_restore --clean --if-exists --exit-on-error \
  --no-owner -U erp -d erp < "$BACKUP_DIR/erp.dump"

if [ -d "$BACKUP_DIR/minio" ] && [ -n "${MINIO_USER:-}" ] && [ -n "${MINIO_PASSWORD:-}" ]; then
  log "==> 回填 MinIO 导出文件 ..."
  docker compose run --rm --entrypoint sh \
    -e "MC_HOST_local=http://${MINIO_USER}:${MINIO_PASSWORD}@minio:9000" \
    -v "$BACKUP_DIR/minio:/backup" \
    minio -c 'mc mirror --overwrite /backup local/erp-backups' || fail "MinIO 回填失败"
fi

log "==> 确认 Alembic 版本为 head ..."
docker compose exec -T backend alembic upgrade head

log "==> 恢复后行数校验 ..."
docker compose exec -T postgres psql -U erp -d erp -Atc "
  SELECT 'sys_user', count(*) FROM sys_user
  UNION ALL SELECT 'bd_goods', count(*) FROM bd_goods
  UNION ALL SELECT 'pur_order', count(*) FROM pur_order
  UNION ALL SELECT 'sal_order', count(*) FROM sal_order
  UNION ALL SELECT 'fin_receivable', count(*) FROM fin_receivable
  UNION ALL SELECT 'inv_stock_flow', count(*) FROM inv_stock_flow;
"

docker compose up -d backend celery-worker celery-beat nginx >/dev/null
STOPPED=0
log "==> 恢复完成：$BACKUP_DIR"
