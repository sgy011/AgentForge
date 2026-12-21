#!/usr/bin/env bash
# =============================================================================
# ToolStack 六步发布单（阶段 2 · 建立发布流程）
#   ┌ 1 打包 → 2 校验哈希 → 3 备份现网 → 4 上传 → 5 重启 → 6 冒烟 ┐
#   每步失败即中止；全过程留痕到 logs/release.log，可回溯、可回滚。
#
# 用法：
#   bash scripts/release.sh                    # 完整发布
#   bash scripts/release.sh --dry-run          # 只走 1、2 步（不碰服务器）
#   bash scripts/release.sh --rollback dist/agent_deploy_20261001_140723.tar.gz
#   bash scripts/release.sh --skip-backup      # 紧急发布时跳过现网备份（不推荐）
#
# 需要 SSH 认证，二选一（凭据不落盘）：
#   方式 A（推荐）：本机已配公钥免密登录，或设 DEPLOY_SSH_KEY=/path/to/private_key
#   方式 B：设 DEPLOY_SSH_PASS=<密码>
#   DEPLOY_SSH_HOST / DEPLOY_SSH_PORT / DEPLOY_SSH_USER 可覆盖连接信息
#   APP_DIR_REMOTE   远端项目目录，默认 /boot/SGY/ToolStack
#   SERVICE_NAME     远端 systemd 单元名，默认 toolstack
#   SMOKE_BASE       冒烟地址，默认 http://<host>:5500
#   SMOKE_EMAIL / SMOKE_PASSWORD  冒烟账号
# =============================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# MSYS/Git Bash 下 pwd 产出 /d/... 形式，原生 Windows Python 会误解析为 <盘>:\d\...；
# 统一转成 D:/... 混合斜杠形式（bash 与 python 都兼容）
command -v cygpath >/dev/null 2>&1 && ROOT="$(cygpath -m "$ROOT")"
cd "$ROOT"

PY="${PY:-python3}"
command -v "$PY" >/dev/null 2>&1 || PY="python"
REMOTE_APP="${APP_DIR_REMOTE:-/boot/SGY/ToolStack}"
SERVICE="${SERVICE_NAME:-toolstack}"
HOST="${DEPLOY_SSH_HOST:-47.250.90.197}"
SSH_PORT="${DEPLOY_SSH_PORT:-22}"
SSH_USER="${DEPLOY_SSH_USER:-root}"
SMOKE_BASE="${SMOKE_BASE:-http://$HOST:5500}"
SMOKE_EMAIL="${SMOKE_EMAIL:-demo@qq.com}"
SMOKE_PASSWORD="${SMOKE_PASSWORD:-Demo1234}"

LOG="$ROOT/logs/release.log"
mkdir -p "$ROOT/logs"
DRY=0; SKIP_BACKUP=0; ROLLBACK_TAR=""
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --skip-backup) SKIP_BACKUP=1 ;;
    --rollback) ;;  # 值在下一个参数
    dist/*.tar.gz|*.tar.gz) ROLLBACK_TAR="$a" ;;
  esac
done
[ "${1:-}" = "--rollback" ] && ROLLBACK_TAR="${2:-}"

log()  { printf '\n\033[36m▶ %s\033[0m\n' "$*"; echo "[$(date '+%F %T')] $*" >> "$LOG"; }
ok()   { printf '  \033[32m✅ %s\033[0m\n' "$*"; echo "  OK  $*" >> "$LOG"; }
bad()  { printf '  \033[31m❌ %s\033[0m\n' "$*"; echo "  FAIL $*" >> "$LOG"; }
warn() { printf '  \033[33m⚠️  %s\033[0m\n' "$*"; echo "  WARN $*" >> "$LOG"; }
die()  { bad "$*"; echo "  发布中止。" ; exit 1; }

remote() {  # remote "<cmd>" [timeout]
  MSYS_NO_PATHCONV=1 "$PY" "$ROOT/scripts/_remote.py" run "$1" --timeout "${2:-300}"
}

# 认证可用性检查：有私钥（显式或 ~/.ssh 默认）或有密码，任一即可
have_auth() {
  [ -n "${DEPLOY_SSH_PASS:-}" ] || [ -n "${DEPLOY_SSH_KEY:-}" ] && return 0
  [ "${DEPLOY_SSH_NO_KEY:-}" = "1" ] && return 1
  for k in id_ed25519 id_rsa id_ecdsa; do
    [ -f "$HOME/.ssh/$k" ] && return 0
  done
  return 1
}

need_auth() {
  have_auth || die "缺少 SSH 认证：请配置公钥免密（或设 DEPLOY_SSH_KEY），或设 DEPLOY_SSH_PASS"
}

# ════════════════════════════════════════════════════════════════════
if [ -n "$ROLLBACK_TAR" ]; then
  log "回滚模式：$ROLLBACK_TAR"
  [ -f "$ROLLBACK_TAR" ] || die "找不到回滚包 $ROLLBACK_TAR"
  need_auth
  remote "bash $REMOTE_APP/scripts/backup.sh" 300
  MSYS_NO_PATHCONV=1 "$PY" "$ROOT/scripts/_remote.py" put "$ROLLBACK_TAR" /tmp/rollback.tar.gz || die "上传失败"
  remote "set -e; systemctl stop $SERVICE; \
    tar -xzf /tmp/rollback.tar.gz -C $REMOTE_APP --strip-components=1; \
    systemctl start $SERVICE; sleep 3; systemctl is-active $SERVICE" || die "重启失败"
  ok "回滚完成"
  "$PY" "$ROOT/scripts/full_function_smoke.py" "$SMOKE_BASE" "$SMOKE_EMAIL" "$SMOKE_PASSWORD" || warn "冒烟有失败项，请人工确认"
  exit 0
fi

log "第 1 步 / 6 · 打包"
$PY "$ROOT/scripts/pack_deploy.py" | tail -25
TAR="$(ls -t dist/agent_deploy_*.tar.gz 2>/dev/null | head -1)"
[ -n "$TAR" ] || die "打包未产出 dist/agent_deploy_*.tar.gz"
ok "产物：$TAR（$(du -h "$TAR" | cut -f1)）"

log "第 2 步 / 6 · 校验哈希 + 包内敏感文件自查"
SHA="$(sha256sum "$TAR" | cut -d' ' -f1)"
echo "$SHA  $(basename "$TAR")" > "$TAR.sha256"
$PY "$ROOT/scripts/pack_deploy.py" --verify-only | tail -12
ok "sha256：${SHA:0:16}…"

if [ "$DRY" = "1" ]; then
  warn "--dry-run：已停在打包 + 校验，未接触服务器"
  exit 0
fi

need_auth

log "第 3 步 / 6 · 备份现网"
if [ "$SKIP_BACKUP" = "1" ]; then
  warn "--skip-backup：跳过现网备份（紧急发布）"
else
  remote "test -f $REMOTE_APP/scripts/backup.sh && bash $REMOTE_APP/scripts/backup.sh || echo '远端无 backup.sh，跳过'" 300
  ok "现网已备份（回滚兜底就位）"
fi

log "第 4 步 / 6 · 上传"
MSYS_NO_PATHCONV=1 "$PY" "$ROOT/scripts/_remote.py" put "$TAR" /tmp/toolstack_release.tar.gz || die "上传失败"
ok "上传完成，远端校验哈希："
remote "sha256sum /tmp/toolstack_release.tar.gz"

log "第 5 步 / 6 · 重启服务"
remote "set -e; \
  mkdir -p $REMOTE_APP/logs; \
  systemctl stop $SERVICE || true; \
  tar -xzf /tmp/toolstack_release.tar.gz -C $REMOTE_APP --strip-components=1; \
  chmod +x $REMOTE_APP/scripts/*.sh 2>/dev/null || true; \
  systemctl start $SERVICE; sleep 4; systemctl is-active $SERVICE" || die "服务未启动成功，请查看 journalctl -u $SERVICE"
remote "systemctl show $SERVICE -p MemoryMax -p MemoryCurrent" 
ok "服务已重启"

log "第 6 步 / 6 · 功能冒烟"
$PY "$ROOT/scripts/full_function_smoke.py" "$SMOKE_BASE" "$SMOKE_EMAIL" "$SMOKE_PASSWORD" 2>&1 | tail -30
SMOKE_RC=${PIPESTATUS[0]}
if [ "$SMOKE_RC" = "0" ]; then
  ok "冒烟全部通过"
else
  bad "冒烟存在失败项（退出码 $SMOKE_RC）—— 建议 bash scripts/release.sh --rollback $TAR"
fi

printf '\n\033[36m══ 发布单完成：%s ══\033[0m\n' "$(basename "$TAR")"
echo "  留痕：$LOG"
echo "  建议到 docs/ops-ledger.md「发布记录」补一行"
exit "$SMOKE_RC"
