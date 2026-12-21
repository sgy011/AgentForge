#!/usr/bin/env bash
# =============================================================================
# ToolStack 服务器加固（阶段 1 一键落地，幂等可重复执行）
# -----------------------------------------------------------------------------
# 做四件事：
#   1. 主机防火墙 firewalld：只放行 22 / 80 / 443（应用端口 5500 视 HTTPS 状态决定）
#   2. 日志轮转 /etc/logrotate.d/toolstack
#   3. systemd 单元加固：MemoryMax / Restart=on-failure / --no-server-header
#   4. 安装每日备份 crontab（03:00）
#
# 用法（在服务器项目目录下执行）：
#   bash scripts/server_hardening.sh                 # 全部执行
#   bash scripts/server_hardening.sh --dry-run       # 只打印将执行的动作
#   bash scripts/server_hardening.sh --close-app-port  # HTTPS 就绪后关闭 5500 外网暴露
#
# ⚠️ 执行前请确认：SSH 端口就是 22，且云厂商安全组已放行 22/80/443，
#    否则开了 firewalld 可能把自己关在门外。
# =============================================================================
set -uo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
APP_PORT="${APP_PORT:-5500}"
SSH_PORT="${SSH_PORT:-22}"
DRY=0
CLOSE_APP_PORT=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --close-app-port) CLOSE_APP_PORT=1 ;;
  esac
done

run() {
  if [ "$DRY" = "1" ]; then echo "  [dry-run] $*"; else echo "  $ $*"; eval "$@"; fi
}
ok()   { echo -e "  \033[32m✅\033[0m $*"; }
warn() { echo -e "  \033[33m⚠️\033[0m $*"; }
bad()  { echo -e "  \033[31m❌\033[0m $*"; }
sec()  { echo; echo "── $* ─────────────────────────────────────────"; }

echo "ToolStack 服务器加固  APP_DIR=$APP_DIR  应用端口=$APP_PORT  SSH=$SSH_PORT"
[ "$DRY" = "1" ] && echo "（dry-run 模式：不实际改动）"

# ════════════════════════════════════════════════════════════════════
sec "1. 主机防火墙 firewalld"
if ! command -v firewall-cmd >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    run "apt-get install -y firewalld >/dev/null 2>&1"
  else
    run "yum install -y firewalld >/dev/null 2>&1"
  fi
fi

if command -v firewall-cmd >/dev/null 2>&1; then
  run "systemctl enable --now firewalld >/dev/null 2>&1"
  run "firewall-cmd --permanent --add-port=${SSH_PORT}/tcp >/dev/null"
  run "firewall-cmd --permanent --add-service=http  >/dev/null"
  run "firewall-cmd --permanent --add-service=https >/dev/null"

  HTTPS_UP=0
  (ss -lnt 2>/dev/null || netstat -lnt 2>/dev/null) | grep -qE ':(443)\b' && HTTPS_UP=1
  if [ "$HTTPS_UP" = "1" ] || [ "$CLOSE_APP_PORT" = "1" ]; then
    run "firewall-cmd --permanent --remove-port=${APP_PORT}/tcp >/dev/null 2>&1"
    ok "已关闭 ${APP_PORT} 外网暴露（改为仅 Nginx 反代 127.0.0.1:${APP_PORT}）"
  else
    run "firewall-cmd --permanent --add-port=${APP_PORT}/tcp >/dev/null"
    warn "443 尚未监听：暂时保留 ${APP_PORT} 外网可达。HTTPS 就绪后请执行 --close-app-port"
  fi
  run "firewall-cmd --reload >/dev/null"
  echo "  当前放行："
  firewall-cmd --list-all 2>/dev/null | sed 's/^/    /' || true
else
  bad "firewalld 安装失败，请手工处理（否则端口暴露完全依赖云安全组）"
fi

# ════════════════════════════════════════════════════════════════════
sec "2. 日志轮转"
if [ -d /etc/logrotate.d ]; then
  run "mkdir -p '$APP_DIR/logs'"
  if [ -f "$APP_DIR/deploy/logrotate-toolstack" ]; then
    run "sed 's#/opt/toolstack/logs#$APP_DIR/logs#' '$APP_DIR/deploy/logrotate-toolstack' > /etc/logrotate.d/toolstack"
  else
    cat > /etc/logrotate.d/toolstack <<EOF
$APP_DIR/logs/*.log {
    daily
    rotate 14
    missingok
    notifempty
    compress
    delaycompress
    copytruncate
    dateext
    dateformat -%Y%m%d
    su root root
    create 0640 root root
}
EOF
  fi
  run "chmod 644 /etc/logrotate.d/toolstack"
  run "logrotate -d /etc/logrotate.d/toolstack >/dev/null 2>&1" && ok "logrotate 配置语法校验通过" || warn "logrotate 干跑有告警，请人工确认"
else
  warn "系统无 /etc/logrotate.d（非标准 Linux？）——应用侧已启用进程内轮转兜底"
fi

# ════════════════════════════════════════════════════════════════════
sec "3. systemd 单元加固（内存上限 / 崩溃自愈 / 隐藏版本头）"
UNIT=/etc/systemd/system/toolstack.service
if [ -f "$UNIT" ]; then
  cp -n "$UNIT" "${UNIT}.bak.$(date +%Y%m%d_%H%M%S)" 2>/dev/null || true
  # 幂等：先删旧的重叠项，再追加
  if [ "$DRY" = "0" ]; then
    grep -v -E '^\s*(MemoryMax|MemoryHigh|Restart|RestartSec|TasksMax|NoNewPrivileges|PrivateTmp|LimitNOFILE)=' "$UNIT" > "${UNIT}.tmp"
    python3 - "$UNIT" <<'PYEOF'
import re, sys, pathlib
p = pathlib.Path(sys.argv[1])
s = p.read_text(encoding="utf-8")
extra = """
# —— 由 scripts/server_hardening.sh 注入（阶段 1）——
Restart=on-failure
RestartSec=5
MemoryHigh=1200M
MemoryMax=1400M
# TasksMax：代码执行跑在本单元的 cgroup 内，进程数防线由它提供
# （RLIMIT_NPROC 对 root 无效——本机实测 prlimit --nproc=4 仍能 fork 12 个进程）。
# 1024 偏松：fork 炸弹要先把 1400M 内存吃干、触发 OOM 才被杀；
# 收到 512 让它在 EAGAIN 阶段就失败，冲击小得多，且远高于常态用量（实测 ~18）。
TasksMax=512
NoNewPrivileges=true
PrivateTmp=true
LimitNOFILE=65535
"""
if "MemoryMax" not in s:
    if "[Install]" in s:
        s = s.replace("[Install]", extra.strip() + "\n\n[Install]", 1)
    else:
        s = s.rstrip() + "\n" + extra
if "--no-server-header" not in s:
    s = re.sub(r"(--workers\s+\d+)", r"\1 --no-server-header", s, count=1)
p.write_text(s, encoding="utf-8")
print("  已注入 MemoryMax/Restart/--no-server-header")
PYEOF
    rm -f "${UNIT}.tmp"
  else
    echo "  [dry-run] 注入 MemoryMax=1400M / Restart=on-failure / --no-server-header"
  fi
  run "systemctl daemon-reload"
  run "systemctl restart toolstack"
  sleep 2
  echo "  单元生效检查："
  systemctl show toolstack -p MemoryMax -p Restart -p MemoryCurrent 2>/dev/null | sed 's/^/    /' || true
else
  warn "未找到 $UNIT —— 请先完成部署（见 docs 部署步骤），再回来执行本步"
fi

# ════════════════════════════════════════════════════════════════════
sec "4. 每日备份 crontab（03:00）"
if [ -f "$APP_DIR/scripts/backup.sh" ]; then
  run "chmod +x '$APP_DIR/scripts/backup.sh'"
  LINE="0 3 * * * APP_DIR=$APP_DIR BACKUP_DIR=$APP_DIR/backups KEEP_DAYS=7 bash $APP_DIR/scripts/backup.sh >> $APP_DIR/logs/backup.log 2>&1"
  if [ "$DRY" = "0" ]; then
    ( crontab -l 2>/dev/null | grep -v 'scripts/backup.sh' ; echo "$LINE" ) | crontab -
    ok "已安装：$(crontab -l 2>/dev/null | grep 'scripts/backup.sh')"
    line=$(crontab -l 2>/dev/null | grep 'ops_check')
    if [ -z "$line" ]; then
      ( crontab -l 2>/dev/null ; echo "30 8 * * * cd $APP_DIR && $APP_DIR/.venv/bin/python scripts/ops_check.py --scope daily >> $APP_DIR/logs/ops_check.log 2>&1" ) | crontab -
      ok "已安装每日 08:30 运维自检"
    fi
  else
    echo "  [dry-run] 写入 crontab: $LINE"
  fi
else
  warn "缺少 scripts/backup.sh"
fi

# ════════════════════════════════════════════════════════════════════
sec "汇总"
echo "  1) 防火墙：$(firewall-cmd --state 2>/dev/null || echo 未启用)"
echo "  2) 日志轮转：$([ -f /etc/logrotate.d/toolstack ] && echo 已配置 || echo 未配置)"
echo "  3) systemd：$(systemctl is-active toolstack 2>/dev/null || echo 未知)  MemoryMax=$(systemctl show toolstack -p MemoryMax --value 2>/dev/null || echo -)"
echo "  4) 备份任务：$(crontab -l 2>/dev/null | grep -c 'scripts/backup.sh') 条"
echo
echo "下一步：① 立即手工跑一次备份并确认产出 → bash scripts/backup.sh"
echo "        ② 域名证书就绪后 → bash scripts/enable_https.sh <域名>"
