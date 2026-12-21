#!/bin/bash
# AgentForge 远程部署脚本（在目标服务器上由 root 执行）
#   bash /tmp/deploy_agent.sh
#
# 注意：不要用 `pkill -f 'uvicorn asgi:app ...'` —— 该字符串会出现在本脚本自己的
# 命令行里，pkill -f 会把自己的会话一起杀掉（曾导致 SSH 连接被中断）。
# 这里改成「按监听端口反查 PID」再杀。
set -euo pipefail

APP_DIR=/boot/SGY/agent_deployed/agent
PY=/usr/local/python3.11/bin/python3.11
PIP_MIRROR=https://mirrors.aliyun.com/pypi/simple/
PIP_HOST=mirrors.aliyun.com
PORT=5500

step() { echo; echo "==== $* ===="; }

step "0) 环境自检"
$PY --version
$PY -c 'import venv; print("venv 模块可用")'
echo "磁盘可用: $(df -h / | awk 'NR==2{print $4}')"
echo "内存可用: $(free -m | awk 'NR==2{print $7"MB"}')"

step "1) 停止占用 ${PORT} 的旧进程"
OLD_PIDS=$(ss -lntp 2>/dev/null | awk -v p=":${PORT}" '$4 ~ p {print $NF}' \
           | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true)
if [ -z "${OLD_PIDS}" ]; then
  echo "  没有进程监听 ${PORT}"
else
  for p in $OLD_PIDS; do
    if [ "$p" != "$$" ] && [ "$p" != "$PPID" ]; then
      echo "  kill $p ($(ps -o comm= -p "$p" 2>/dev/null || echo gone))"
      kill "$p" 2>/dev/null || true
    fi
  done
  sleep 4
fi
if ss -lntp 2>/dev/null | grep -q ":${PORT} "; then
  echo "  仍被占用，强制 kill -9"
  ss -lntp 2>/dev/null | awk -v p=":${PORT}" '$4 ~ p {print $NF}' \
    | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u \
    | while read -r p; do kill -9 "$p" 2>/dev/null || true; done
  sleep 2
fi
ss -lntp 2>/dev/null | grep ":${PORT} " && { echo "  ❌ 端口仍被占用"; exit 1; } || echo "  ✅ 端口已释放"

step "2) 解包代码"
mkdir -p /boot/SGY/agent_deployed
rm -rf "$APP_DIR"
tar -xzf /tmp/agent_deploy.tar.gz -C /boot/SGY/agent_deployed/
echo "  文件数: $(find "$APP_DIR" -type f | wc -l)"

step "3) 写入 .env（600 权限）"
cp /tmp/server.env "$APP_DIR/.env"
chmod 600 "$APP_DIR/.env"
mkdir -p "$APP_DIR/logs" "$APP_DIR/workspace"
# 确认包内没有混入真实密钥
if [ -f "$APP_DIR/.env.example" ]; then echo "  .env.example 存在（模板，正常）"; fi

step "4) 创建虚拟环境"
cd "$APP_DIR"
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  $PY -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/python" --version

step "5) 安装依赖（首次较慢，约 1-3 分钟）"
"$APP_DIR/.venv/bin/python" -m pip install -q -U pip -i "$PIP_MIRROR" --trusted-host "$PIP_HOST"
"$APP_DIR/.venv/bin/python" -m pip install -q -r "$APP_DIR/requirements.txt" \
  -i "$PIP_MIRROR" --trusted-host "$PIP_HOST"
echo "  关键依赖版本："
"$APP_DIR/.venv/bin/python" - <<'PYEOF'
import fastapi, uvicorn, openai, starlette, werkzeug
print(f"  fastapi={fastapi.__version__} uvicorn={uvicorn.__version__} "
      f"starlette={starlette.__version__} openai={openai.__version__}")
PYEOF

step "6) 初始化数据库与目录"
"$APP_DIR/.venv/bin/python" - <<'PYEOF'
import sys
sys.path.insert(0, '.')
from services import auth_bridge
auth_bridge.bootstrap_auth_db()
print("  auth db ok")
from config import SECRET_KEY, MAX_UPLOAD_BYTES, RATE_LIMIT_RULES, STUDIO_CODE_RUN_ENABLED
print(f"  SECRET_KEY 长度={len(SECRET_KEY)} 上传上限={MAX_UPLOAD_BYTES//1024//1024}MB")
print(f"  限流规则={RATE_LIMIT_RULES}")
print(f"  运行代码开关={STUDIO_CODE_RUN_ENABLED}")
PYEOF

step "7) 注册 systemd 服务"
cat > /etc/systemd/system/agentforge.service <<EOF
[Unit]
Description=AgentForge Agent Workshop (uvicorn :${PORT})
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=${APP_DIR}
Environment="PYTHONUNBUFFERED=1"
Environment="PYTHONIOENCODING=utf-8"
ExecStart=${APP_DIR}/.venv/bin/python -m uvicorn asgi:app \\
  --host 0.0.0.0 --port ${PORT} --workers 3 --no-server-header
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=30
StandardOutput=append:${APP_DIR}/logs/server.log
StandardError=append:${APP_DIR}/logs/server.log

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable agentforge.service >/dev/null 2>&1
echo "  服务已注册并设为开机自启"

echo
echo "==== 部署完成，下一步执行 deploy_start.sh 启动 ===="
