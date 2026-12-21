#!/bin/bash
# 把依赖装进「服务正在用的」那套 Python（解决 No module named fastapi）
# 宝塔终端执行：
#   cd /www/wwwroot/agent && bash install_prod.sh
#
# 默认对准日志路径：/www/server/python_manager/versions/3.11.4
set -e
cd "$(dirname "$0")"
ROOT="$(pwd)"

PIP_MIRROR="${PIP_MIRROR:-https://mirrors.aliyun.com/pypi/simple/}"
TRUSTED="${PIP_TRUSTED:-mirrors.aliyun.com}"

pick_py() {
  local cands=()
  if [ -n "${PY:-}" ] && [ -x "$PY" ]; then
    cands+=("$PY")
  fi
  for d in /www/server/python_manager/versions/3.11.4/bin/python3 \
           /www/server/python_manager/versions/*/bin/python3 \
           /www/server/pyporject_evn/versions/*/bin/python3; do
    [ -x "$d" ] && cands+=("$d")
  done
  for d in "$ROOT"/*_venv/bin/python "$ROOT"/.venv/bin/python; do
    [ -x "$d" ] && cands+=("$d")
  done
  command -v python3 >/dev/null 2>&1 && cands+=("$(command -v python3)")

  local p ver major minor
  for p in "${cands[@]}"; do
    [ -x "$p" ] || continue
    ver="$("$p" -c 'import sys; print("%d.%d"%sys.version_info[:2])' 2>/dev/null)" || continue
    major="${ver%%.*}"; minor="${ver#*.}"
    if [ "$major" -gt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -ge 9 ]; }; then
      echo "$p"
      return 0
    fi
  done
  return 1
}

PY_BIN="$(pick_py || true)"
if [ -z "$PY_BIN" ]; then
  echo "[错误] 未找到 Python 3.9+，请先在宝塔 Python 管理器安装 3.11"
  exit 1
fi

echo "[1/3] 使用环境: $PY_BIN ($("$PY_BIN" --version 2>&1))"
echo "      site-packages 与 uvicorn/gunicorn 应同属此版本目录"

echo "[2/3] 升级 pip 并安装 requirements.txt ..."
"$PY_BIN" -m pip install -U pip -i "$PIP_MIRROR" --trusted-host "$TRUSTED"
REQ="${REQUIREMENTS_FILE:-requirements.txt}"
"$PY_BIN" -m pip install -r "$ROOT/$REQ" -i "$PIP_MIRROR" --trusted-host "$TRUSTED"

echo "[3/3] 校验 fastapi / uvicorn ..."
"$PY_BIN" -c "import fastapi, uvicorn; print('fastapi', fastapi.__version__, '| uvicorn ok')"

mkdir -p workspace/uploads workspace/downloads workspace/kb_chroma \
         workspace/zsk workspace/datasets workspace/profile
"$PY_BIN" -c "from services import auth_bridge; auth_bridge.bootstrap_auth_db(); print('auth ok')"

echo ""
echo "完成。请在宝塔把启动命令改为下面之一后重启项目："
echo "  bash $ROOT/start_bt.sh"
echo "  $PY_BIN -m uvicorn asgi:app --host 0.0.0.0 --port 5100"
echo "  $PY_BIN -m gunicorn -c gunicorn.conf.py asgi:app"
echo ""
echo "若面板仍用旧命令，务必保证是同一套 Python："
echo "  $PY_BIN -m pip show fastapi uvicorn gunicorn"
