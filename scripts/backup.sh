#!/usr/bin/env bash
# =============================================================================
# ToolStack 每日备份（阶段 0 · P0-2 零备份）
# -----------------------------------------------------------------------------
# 做什么：
#   1) SQLite 在线备份（VACUUM INTO，不锁库、不中断服务）—— auth.db / community.db / rate_limit.db
#   2) 打包 workspace 关键目录（users / profile / community_attachments / moderation_words.txt）
#   3) 生成 sha256 校验文件
#   4) 滚动清理：保留最近 7 天
#   5) 可选：同步到异地（配 BACKUP_REMOTE 用 rclone，或 BACKUP_COPY_DIR 用本地挂载盘）
#
# 用法：
#   bash scripts/backup.sh                 # 正常备份
#   BACKUP_DIR=/data/backups bash scripts/backup.sh
#   安装定时任务（每天 03:00）：
#     bash scripts/backup.sh --install-cron
#
# 退出码：0 成功；非 0 失败（便于 cron 告警）
# =============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BACKUP_DIR="${BACKUP_DIR:-$APP_DIR/backups}"
KEEP_DAYS="${KEEP_DAYS:-7}"
WORKSPACE="${AGENT_WORKSPACE:-$APP_DIR/workspace}"
PY="${PY:-$APP_DIR/.venv/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3)"

STAMP="$(date +%Y%m%d_%H%M%S)"
DEST="$BACKUP_DIR/$STAMP"
PYTHONIOENCODING=utf-8

log() { printf '[backup %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { printf '[backup ERROR] %s\n' "$*" >&2; exit 1; }

if [ "${1:-}" = "--install-cron" ]; then
  mkdir -p "$BACKUP_DIR" "$APP_DIR/logs"
  LINE="0 3 * * * APP_DIR=$APP_DIR BACKUP_DIR=$BACKUP_DIR KEEP_DAYS=$KEEP_DAYS bash $APP_DIR/scripts/backup.sh >> $APP_DIR/logs/backup.log 2>&1"
  ( crontab -l 2>/dev/null | grep -v 'scripts/backup.sh' ; echo "$LINE" ) | crontab -
  log "已安装定时备份：$(crontab -l | grep 'scripts/backup.sh')"
  exit 0
fi

mkdir -p "$DEST"

# —— 1. SQLite 在线备份（VACUUM INTO：一致性快照，无需停服）——
shopt -s nullglob
DB_FOUND=0
for db in "$WORKSPACE"/*.db; do
  name="$(basename "$db" .db)"
  out="$DEST/${name}.db"
  log "备份数据库 $db -> $out"
  "$PY" - "$db" "$out" <<'PYEOF'
import sqlite3, sys, os, shutil, pathlib
src, dst = sys.argv[1], sys.argv[2]
try:
    pathlib.Path(dst).unlink()
except FileNotFoundError:
    pass
con = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
try:
    try:
        # 首选：VACUUM INTO（SQLite >= 3.27，一致性快照且压缩）
        con.execute("VACUUM INTO ?", (dst,))
    except sqlite3.OperationalError:
        # 降级 1：sqlite3 backup API（老版 SQLite 也支持，Python 3.7+）
        dst_con = sqlite3.connect(dst)
        try:
            with dst_con:
                con.backup(dst_con)
        finally:
            dst_con.close()
finally:
    con.close()
size = os.path.getsize(dst) if os.path.exists(dst) else 0
assert size > 0, "备份产物为空"
print(f"  ok {dst} ({size} bytes)")
PYEOF
  DB_FOUND=$((DB_FOUND+1))
done
[ "$DB_FOUND" -gt 0 ] || log "警告：workspace 下未找到 .db 文件（$WORKSPACE）"

# —— 2. 打包关键目录 ——
TARBALL="$DEST/workspace_data.tar.gz"
INCLUDE=()
# 默认不含 datasets（体积大且多为可再获取的素材）；需要时用 BACKUP_INCLUDE_DIRS 覆盖
for d in ${BACKUP_INCLUDE_DIRS:-users profile community_attachments reports}; do
  [ -e "$WORKSPACE/$d" ] && INCLUDE+=("$d")
done
for f in moderation_words.txt kb_catalog_state.json; do
  [ -e "$WORKSPACE/$f" ] && INCLUDE+=("$f")
done
if [ "${#INCLUDE[@]}" -gt 0 ]; then
  log "打包 workspace 数据：${INCLUDE[*]}"
  tar -czf "$TARBALL" -C "$WORKSPACE" "${INCLUDE[@]}"
else
  log "警告：workspace 无可打包目录"
fi

# —— 3. 校验 ——
( cd "$DEST" && sha256sum ./* > SHA256SUMS 2>/dev/null || true )
SIZE="$(du -sh "$DEST" | cut -f1)"
COUNT="$(find "$DEST" -type f | wc -l)"
log "本次备份完成：$DEST（$COUNT 个文件，$SIZE）"

# —— 4. 清理 7 天前的备份 ——
DELETED="$(find "$BACKUP_DIR" -maxdepth 1 -type d -name '20*' -mtime "+$KEEP_DAYS" -print -exec rm -rf {} + 2>/dev/null | wc -l)"
log "滚动清理：删除 $DELETED 个超过 ${KEEP_DAYS} 天的旧备份；当前保留 $(find "$BACKUP_DIR" -maxdepth 1 -type d -name '20*' | wc -l) 份"

# —— 5. 异地同步（可选）——
if [ -n "${BACKUP_REMOTE:-}" ] && command -v rclone >/dev/null 2>&1; then
  log "同步到异地：$BACKUP_REMOTE"
  rclone copy "$DEST" "$BACKUP_REMOTE/$STAMP" --quiet && log "异地同步完成"
elif [ -n "${BACKUP_COPY_DIR:-}" ] && [ -d "$BACKUP_COPY_DIR" ]; then
  cp -r "$DEST" "$BACKUP_COPY_DIR/" && log "复制到 $BACKUP_COPY_DIR 完成"
else
  log "未配置异地副本（BACKUP_REMOTE / BACKUP_COPY_DIR）。建议尽快配置，避免单机故障即数据全丢。"
fi

log "全部完成"
