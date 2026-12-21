#!/bin/bash
# 面板失败时：宝塔「终端」一键部署
#   cd /www/wwwroot/agent && bash run_prod.sh --daemon
#
# 需要 Python 3.9+（推荐 3.10/3.11）。系统自带 3.6 不可用。
set -e
cd "$(dirname "$0")"
ROOT="$(pwd)"

echo "======== 云栈助研 · 终端直部署 ========"
echo "目录: $ROOT"

MISS=0
for f in app.py asgi.py gunicorn.conf.py config.py requirements.txt; do
  if [ ! -f "$f" ]; then
    echo "[缺文件] $f"
    MISS=1
  fi
done
if [ "$MISS" = "1" ]; then
  echo "请把完整 agent/ 上传到本目录后再执行。"
  exit 1
fi

# ---- 选择 Python 3.9+（优先宝塔已装版本）----
pick_python() {
  local cands=()
  # 宝塔 Python 项目管理器常见路径
  for d in /www/server/pyporject_evn/versions/*/bin/python3 \
           /www/server/pyenv/versions/*/bin/python3 \
           /www/server/python_manager/versions/*/bin/python3; do
    [ -x "$d" ] && cands+=("$d")
  done
  # 系统多版本
  for d in python3.12 python3.11 python3.10 python3.9; do
    if command -v "$d" >/dev/null 2>&1; then
      cands+=("$(command -v "$d")")
    fi
  done
  # 显式指定： PY=/path/to/python3.11 bash run_prod.sh
  if [ -n "${PY:-}" ] && [ -x "$PY" ]; then
    cands=("$PY" "${cands[@]}")
  fi

  local p ver major minor
  for p in "${cands[@]}"; do
    [ -x "$p" ] || continue
    ver="$("$p" -c 'import sys; print("%d.%d"%sys.version_info[:2])' 2>/dev/null)" || continue
    major="${ver%%.*}"
    minor="${ver#*.}"
    if [ "$major" -gt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -ge 9 ]; }; then
      echo "$p"
      return 0
    fi
  done
  return 1
}

PY_BIN="$(pick_python || true)"
if [ -z "$PY_BIN" ]; then
  echo ""
  echo "[错误] 未找到 Python 3.9+（当前若只有 3.6，无法安装 fastapi）。"
  echo ""
  echo "请先安装 Python 3.11，任选其一："
  echo "  1) 宝塔 → 软件商店 → Python 项目管理器 → 版本管理 → 安装 3.11.x"
  echo "  2) 终端（示例）："
  echo "       # 装好后重新执行本脚本；或指定路径："
  echo "       PY=/www/server/pyporject_evn/versions/3.11.4/bin/python3 bash run_prod.sh --daemon"
  echo ""
  echo "自检已装版本："
  echo "  ls /www/server/pyporject_evn/versions/ 2>/dev/null"
  echo "  ls /www/server/pyenv/versions/ 2>/dev/null"
  (command -v python3 >/dev/null && python3 --version) || true
  exit 1
fi

echo "[Python] $PY_BIN ($("$PY_BIN" --version 2>&1))"

# 若已有用旧 3.6 建的 .venv，删掉重建
if [ -d .venv ]; then
  OLD_VER="$(.venv/bin/python -c 'import sys; print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo 0.0)"
  NEED_REBUILD=0
  case "$OLD_VER" in
    3.9|3.10|3.11|3.12|3.13) ;;
    *) NEED_REBUILD=1 ;;
  esac
  if [ "$NEED_REBUILD" = "1" ]; then
    echo "[venv] 旧环境 Python=$OLD_VER，删除后用 3.9+ 重建 ..."
    rm -rf .venv
  fi
fi

if [ ! -d .venv ]; then
  echo "[venv] 创建 .venv ..."
  "$PY_BIN" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# 二次确认 venv 版本
VVER="$(python -c 'import sys; print("%d.%d"%sys.version_info[:2])')"
MAJOR="${VVER%%.*}"; MINOR="${VVER#*.}"
if [ "$MAJOR" -lt 3 ] || { [ "$MAJOR" -eq 3 ] && [ "$MINOR" -lt 9 ]; }; then
  echo "[错误] .venv 仍是 Python $VVER，请: rm -rf .venv 后重跑，并先装 3.11"
  exit 1
fi

PIP_MIRROR="${PIP_MIRROR:-https://mirrors.aliyun.com/pypi/simple/}"
TRUSTED="${PIP_TRUSTED:-mirrors.aliyun.com}"

echo "[pip] 安装 requirements.txt ..."
python -m pip install -U pip -i "$PIP_MIRROR" --trusted-host "$TRUSTED"
python -m pip install -r requirements.txt -i "$PIP_MIRROR" --trusted-host "$TRUSTED"

if [ "${INSTALL_CHROMA:-0}" = "1" ]; then
  echo "[pip] 安装 chromadb（可选）..."
  python -m pip install "chromadb>=0.5.0" -i "$PIP_MIRROR" --trusted-host "$TRUSTED" || echo "chromadb 跳过"
fi

if [ ! -f .env ]; then
  if [ -f .env.example ]; then
    cp .env.example .env
    echo "[.env] 已从 .env.example 生成，请填入 DSZ_KEY"
  else
    cat > .env <<'EOF'
AGENT_HOST=0.0.0.0
AGENT_PORT=5100
AGENT_DEBUG=0
AGENT_SECRET_KEY=please-change-me
DSZ_KEY=
OPENAI_BASE_URL=https://api.deepseek.com
AGENT_CHAT_MODEL=deepseek-flash
EOF
  fi
fi

export AGENT_HOST=0.0.0.0
export AGENT_PORT="${AGENT_PORT:-5100}"
export AGENT_DEBUG=0

if grep -q '^AGENT_HOST=' .env 2>/dev/null; then
  sed -i 's/^AGENT_HOST=.*/AGENT_HOST=0.0.0.0/' .env
else
  echo 'AGENT_HOST=0.0.0.0' >> .env
fi

mkdir -p workspace/uploads workspace/downloads workspace/kb_chroma \
         workspace/zsk workspace/datasets workspace/profile logs

python -c "from services import auth_bridge; auth_bridge.bootstrap_auth_db(); print('auth ok')" || true

if command -v fuser >/dev/null 2>&1; then
  fuser -k "${AGENT_PORT}/tcp" 2>/dev/null || true
fi

echo "[start] http://0.0.0.0:${AGENT_PORT}"
echo "健康检查: curl http://127.0.0.1:${AGENT_PORT}/api/health"

DAEMON=0
for a in "$@"; do
  [ "$a" = "--daemon" ] && DAEMON=1
done

if [ "$DAEMON" = "1" ]; then
  nohup uvicorn asgi:app --host 0.0.0.0 --port "${AGENT_PORT}" --timeout-keep-alive 75 >> logs/error.log 2>&1 &
  echo $! > logs/agent.pid
  sleep 2
  curl -fsS "http://127.0.0.1:${AGENT_PORT}/api/health" || true
  echo ""
  echo "已后台启动 PID=$(cat logs/agent.pid)  日志: logs/error.log"
  echo "停止: kill \$(cat logs/agent.pid)"
else
  exec uvicorn asgi:app --host 0.0.0.0 --port "${AGENT_PORT}" --timeout-keep-alive 75
fi
