#!/usr/bin/env bash
# N-02 备份公共函数：日志、校验和、告警与保留策略。
# 被 backup.sh（宿主机）与 backup-container.sh（Compose backup 服务）共同 source。

BACKUP_ROOT="${BACKUP_ROOT:-backups}"
mkdir -p "$BACKUP_ROOT"
LOG_FILE="$BACKUP_ROOT/backup.log"

log() {
  printf '[%s] %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG_FILE"
}

alert() {
  local message="$1"
  if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
    curl -fsS -X POST -H 'Content-Type: application/json' \
      -d "{\"text\":\"ERP 备份告警：$message\"}" \
      "$ALERT_WEBHOOK_URL" >/dev/null 2>&1 || true
  fi
}

fail() {
  log "ERROR: $*"
  alert "$*"
  exit 1
}

write_checksums() {
  local dest="$1"
  (
    cd "$dest"
    find . -type f ! -name SHA256SUMS -print0 \
      | sort -z | xargs -0 sha256sum > SHA256SUMS
  )
  log "校验和已写入 $dest/SHA256SUMS"
}

verify_checksums() {
  local dest="$1"
  (cd "$dest" && sha256sum -c SHA256SUMS) || fail "校验和验证失败：$dest"
  log "校验和验证通过：$dest"
}

# 日备保留 DAILY 天；更早的备份每月保留 1 份，最多 MONTHLY 份。
apply_retention() {
  local daily="${BACKUP_KEEP_DAILY:-30}"
  local monthly="${BACKUP_KEEP_MONTHLY:-12}"
  local dir base day month age_days
  local -a dirs=()
  local -A seen_month=()
  local monthly_count=0

  while IFS= read -r dir; do
    dirs+=("$dir")
  done < <(find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name '????????-??????' | sort -r)

  for dir in "${dirs[@]}"; do
    base="${dir##*/}"
    day="${base:0:8}"
    month="${day:0:6}"
    age_days=$(( ($(date +%s) - $(date -d "$day" +%s)) / 86400 ))

    if [ "$age_days" -lt "$daily" ]; then
      continue
    fi
    if [ -z "${seen_month[$month]:-}" ] && [ "$monthly_count" -lt "$monthly" ]; then
      seen_month["$month"]=1
      monthly_count=$((monthly_count + 1))
      continue
    fi
    rm -rf "$dir"
    log "已清理过期备份：$dir"
  done
  log "保留策略完成：日备 $daily 天，月备 $monthly 份"
}
