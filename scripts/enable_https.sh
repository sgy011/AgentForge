#!/usr/bin/env bash
# =============================================================================
# 启用 HTTPS 模式（阶段 0 · P0-1 收尾动作）
# -----------------------------------------------------------------------------
# 证书就绪后执行本脚本，一次性把三个必须联动的开关写进 .env：
#     AGENT_COOKIE_SECURE=1   会话 Cookie 加 Secure（否则 HTTPS 下可能被降级泄露）
#     AGENT_HSTS=1            下发 HSTS（只能在 HTTPS 就绪后开，否则站点打不开）
#     AGENT_TRUST_PROXY=1     信任 X-Forwarded-For（否则所有请求都算同一 IP）
#     AGENT_HTTPS_MODE=1      标记位（运维自检据此判断）
#
# 用法：
#   bash scripts/enable_https.sh toolstack.example.com          # 校验域名可达后写入并重启
#   bash scripts/enable_https.sh toolstack.example.com --check  # 只做校验，不改配置
#   bash scripts/enable_https.sh --disable                      # 回滚为纯 HTTP（应急）
# =============================================================================
set -uo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="$APP_DIR/.env"
DOMAIN="${1:-}"
MODE="${2:-}"

ok()   { echo -e "\033[32m✅\033[0m $*"; }
bad()  { echo -e "\033[31m❌\033[0m $*"; }
warn() { echo -e "\033[33m⚠️\033[0m $*"; }

set_env() {  # set_env KEY VALUE
  local k="$1" v="$2"
  if grep -qE "^\s*#?\s*${k}=" "$ENV_FILE" 2>/dev/null; then
    # 去掉注释前缀并替换值
    sed -i -E "s|^\s*#?\s*${k}=.*|${k}=${v}|" "$ENV_FILE"
  else
    printf '\n%s=%s\n' "$k" "$v" >> "$ENV_FILE"
  fi
}

if [ "$DOMAIN" = "--disable" ] || [ "$MODE" = "--disable" ]; then
  set_env AGENT_COOKIE_SECURE 0
  set_env AGENT_HSTS 0
  set_env AGENT_TRUST_PROXY 0
  set_env AGENT_HTTPS_MODE 0
  ok "已回滚为纯 HTTP 模式（Cookie Secure / HSTS / TrustProxy 全部置 0）"
  systemctl restart toolstack 2>/dev/null && ok "服务已重启" || warn "未通过 systemd 管理，请手工重启"
  exit 0
fi

if [ -z "$DOMAIN" ]; then
  bad "请传入域名：bash scripts/enable_https.sh <域名>"
  exit 2
fi

echo "== 前置校验：https://$DOMAIN =="
# 本机可能配了代理，先清掉，避免校验被代理劫持
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY
CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 12 "https://$DOMAIN/api/health" || echo 000)"
HSTS="$(curl -sI --max-time 12 "https://$DOMAIN/api/health" 2>/dev/null | tr -d '\r' | grep -i '^strict-transport-security' || true)"
REDIR="$(curl -sI --max-time 12 "http://$DOMAIN/api/health" 2>/dev/null | tr -d '\r' | grep -iE '^(HTTP/|location)' | head -2 || true)"

echo "  1) HTTPS /api/health 状态码：$CODE"
[ "$CODE" = "200" ] && ok "HTTPS 链路可用" || bad "HTTPS 不可用（状态码 $CODE），请先完成证书与 Nginx 配置"
echo "  2) HTTP 跳转："; echo "$REDIR" | sed 's/^/     /'
echo "$REDIR" | grep -qi '301\|302\|308' && ok "HTTP 已跳转 HTTPS" || warn "HTTP 未跳转，请确认 Nginx 中 80 段配置"
[ -n "$HSTS" ] && ok "HSTS 响应头已存在（应用层）" || warn "应用层尚无 HSTS，将由本脚本开启"

if [ "$MODE" = "--check" ]; then
  echo; warn "--check 模式：未修改任何配置"
  exit 0
fi

if [ "$CODE" != "200" ]; then
  bad "拒绝写入配置：HTTPS 尚未可用时开启 Secure/HSTS 会导致站点无法登录"
  exit 1
fi

echo
echo "== 写入 .env =="
cp "$ENV_FILE" "$ENV_FILE.bak.$(date +%Y%m%d_%H%M%S)"
set_env AGENT_COOKIE_SECURE 1
set_env AGENT_HSTS 1
set_env AGENT_TRUST_PROXY 1
set_env AGENT_HTTPS_MODE 1
grep -E '^AGENT_(COOKIE_SECURE|HSTS|TRUST_PROXY|HTTPS_MODE)=' "$ENV_FILE" | sed 's/^/  /'

echo
echo "== 重启服务 =="
( systemctl restart toolstack && ok "toolstack 已重启" ) || warn "请手工重启服务使配置生效"
sleep 3

echo
echo "== 复验 =="
H2="$(curl -sI --max-time 12 "https://$DOMAIN/api/health" 2>/dev/null | tr -d '\r' | grep -i '^strict-transport-security' || true)"
C2="$(curl -sI --max-time 12 -X POST "https://$DOMAIN/api/auth/login" -H 'Content-Type: application/json' -d '{}' 2>/dev/null | tr -d '\r' | grep -i '^set-cookie' || true)"
echo "  HSTS：${H2:-（无）}"
echo "  Cookie：${C2:-（无，登录成功时才下发 session）}"
echo "$H2" | grep -qi 'max-age' && ok "阶段 0 HTTPS 验收项 ① 通过" || bad "HSTS 未生效"
echo
echo "别忘了：① 用 curl -I http://$DOMAIN 确认 301；② 浏览器实测一次登录（Secure Cookie 生效后原 HTTP 会话失效属正常）"
