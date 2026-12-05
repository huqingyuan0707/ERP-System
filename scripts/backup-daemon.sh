#!/usr/bin/env bash
# 在 backup 服务内常驻：启动即备份一次，然后按间隔循环。
# 每次备份结束后把结果写成 Prometheus 文本指标，供 Prometheus 抓取以实现备份告警。
set -euo pipefail
trap 'exit 0' TERM INT

BACKUP_ROOT="${BACKUP_ROOT:-/backups}"
# 指标目录与备份产物同盘，便于 nginx 以静态文件方式暴露给 Prometheus
METRICS_DIR="$BACKUP_ROOT/metrics"
METRICS_FILE="$METRICS_DIR/erp_backup.prom"
# 失败次数与最近成功时间戳单独落盘，保证守护脚本重启后历史不丢失
FAILURE_COUNT_FILE="$METRICS_DIR/.failures"
LAST_SUCCESS_FILE="$METRICS_DIR/.last_success_ts"

# 读取累计失败次数；文件不存在或内容被损坏时按 0 处理
read_failure_count() {
  local count=0
  if [ -f "$FAILURE_COUNT_FILE" ]; then
    count="$(cat "$FAILURE_COUNT_FILE" 2>/dev/null || echo 0)"
  fi
  # 只接受非负整数，非法内容一律回落为 0，避免写坏指标文件
  case "$count" in
    "" | *[!0-9]*) count=0 ;;
  esac
  printf '%s' "$count"
}

# 读取最近一次成功备份的 Unix 时间戳；从未成功过时为 0
read_last_success() {
  local ts=0
  if [ -f "$LAST_SUCCESS_FILE" ]; then
    ts="$(cat "$LAST_SUCCESS_FILE" 2>/dev/null || echo 0)"
  fi
  case "$ts" in
    "" | *[!0-9]*) ts=0 ;;
  esac
  printf '%s' "$ts"
}

# 原子替换写入指标文件：先写临时文件再 mv，
# 避免 Prometheus 在写入过程中抓到半截文件导致解析失败
write_metrics_file() {
  local last_success="$1"
  local failures="$2"
  local tmp_file
  mkdir -p "$METRICS_DIR"
  tmp_file="$(mktemp "$METRICS_DIR/.erp_backup.prom.XXXXXX")"
  {
    printf '# HELP erp_backup_last_success_timestamp_seconds 最近一次备份成功时的 Unix 时间戳。\n'
    printf '# TYPE erp_backup_last_success_timestamp_seconds gauge\n'
    printf 'erp_backup_last_success_timestamp_seconds %s\n' "$last_success"
    printf '# HELP erp_backup_failures_total 备份失败累计次数。\n'
    printf '# TYPE erp_backup_failures_total counter\n'
    printf 'erp_backup_failures_total %s\n' "$failures"
  } > "$tmp_file"
  # nginx 以 www-data 身份读取该文件，权限放宽到 644 才能被 Prometheus 抓取
  chmod 0644 "$tmp_file"
  mv -f "$tmp_file" "$METRICS_FILE"
}

# 执行一次备份并记录结果：成功则刷新成功时间戳，失败则累加失败计数
run_backup_once() {
  local status=0
  local failures
  local last_success
  bash /usr/local/bin/backup.sh || status=$?
  failures="$(read_failure_count)"
  last_success="$(read_last_success)"
  if [ "$status" -eq 0 ]; then
    # 备份成功：记录当前时间戳，成功时间戳只在成功时前进
    last_success="$(date +%s)"
    printf '%s' "$last_success" > "$LAST_SUCCESS_FILE"
  else
    # 备份失败：累加失败次数并持久化，重启后不丢
    failures=$((failures + 1))
    printf '%s' "$failures" > "$FAILURE_COUNT_FILE"
  fi
  # 指标写入失败不能影响备份主流程，因此忽略这里的错误
  write_metrics_file "$last_success" "$failures" || true
  return "$status"
}

# 先写一份初始指标，保证 Prometheus 一开始就能抓到该指标而不是 404
write_metrics_file "$(read_last_success)" "$(read_failure_count)" || true

INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"
while :; do
  # 备份失败不终止守护循环，与原有行为保持一致
  run_backup_once || true
  sleep "$INTERVAL"
done
