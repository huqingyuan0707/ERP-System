#!/usr/bin/env bash
# 在 backup 服务内常驻：启动即备份一次，然后按间隔循环。
set -euo pipefail
trap 'exit 0' TERM INT

INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"
while :; do
  bash /usr/local/bin/backup.sh || true
  sleep "$INTERVAL"
done
