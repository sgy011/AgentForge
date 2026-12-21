#!/usr/bin/env bash
# =============================================================================
# ToolStack 常用运行时环境一键安装（幂等）
# -----------------------------------------------------------------------------
# 覆盖对话里高频能力：
#   - ffmpeg（音频转码 convert_audio）
#   - Chromium 系统库 + Playwright 浏览器（图片数据集 make_image_dataset）
#   - Python：requirements.txt / requirements-prod / requirements-cosight / playwright
#   - 常用字体 / ca-certificates / curl
#
# 用法（在项目根目录）：
#   bash scripts/setup_runtime_env.sh
#   bash scripts/setup_runtime_env.sh --venv /path/to/.venv
#   bash scripts/setup_runtime_env.sh --skip-pip
#   bash scripts/setup_runtime_env.sh --skip-playwright
# =============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${ROOT}/.venv"
SKIP_PIP=0
SKIP_PW=0
PIP_INDEX="${PIP_INDEX:-https://mirrors.aliyun.com/pypi/simple/}"
PIP_HOST="${PIP_TRUSTED_HOST:-mirrors.aliyun.com}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --venv) VENV="$2"; shift 2 ;;
    --skip-pip) SKIP_PIP=1; shift ;;
    --skip-playwright) SKIP_PW=1; shift ;;
    -h|--help)
      sed -n '2,20p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 2
      ;;
  esac
done

ok() { echo -e "  \033[32mOK\033[0m $*"; }
warn() { echo -e "  \033[33mWARN\033[0m $*"; }
bad() { echo -e "  \033[31mFAIL\033[0m $*"; }
sec() { echo; echo "── $* ──"; }

echo "ToolStack runtime setup  ROOT=$ROOT  VENV=$VENV"

# ── 1. 系统包 ──────────────────────────────────────────────────────────────
sec "1. 系统依赖"
install_static_ffmpeg() {
  if command -v ffmpeg >/dev/null 2>&1; then
    return 0
  fi
  local dest="/usr/local/bin/ffmpeg"
  local tmp="/tmp/ffmpeg-release-amd64-static.tar.xz"
  echo "  尝试安装静态 ffmpeg → $dest"
  if curl -fsSL -o "$tmp" \
      "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"; then
    mkdir -p /tmp/ffmpeg-static
    tar -xJf "$tmp" -C /tmp/ffmpeg-static --strip-components=1 2>/dev/null \
      || tar -xf "$tmp" -C /tmp/ffmpeg-static --strip-components=1
    if [[ -f /tmp/ffmpeg-static/ffmpeg ]]; then
      install -m 755 /tmp/ffmpeg-static/ffmpeg /usr/local/bin/ffmpeg
      [[ -f /tmp/ffmpeg-static/ffprobe ]] && install -m 755 /tmp/ffmpeg-static/ffprobe /usr/local/bin/ffprobe || true
      ok "静态 ffmpeg 已安装"
      return 0
    fi
  fi
  warn "静态 ffmpeg 下载失败"
  return 1
}

install_yum() {
  local pkgs=(
    curl ca-certificates
    atk at-spi2-atk cups-libs libdrm
    libXcomposite libXdamage libXrandr mesa-libgbm
    pango alsa-lib nss nspr libxkbcommon
    libX11 libXext libXfixes libXcursor libXi libxcb
    gtk3 libatomic
    fontconfig dejavu-sans-fonts
  )
  yum install -y "${pkgs[@]}" || dnf install -y "${pkgs[@]}"
  # Alibaba Cloud / 精简源常无 ffmpeg，优先官方包，失败则静态二进制
  yum install -y ffmpeg ffmpeg-devel 2>/dev/null \
    || dnf install -y ffmpeg ffmpeg-devel 2>/dev/null \
    || install_static_ffmpeg || true
}

install_apt() {
  apt-get update -y
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    curl ca-certificates \
    libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
    libxcomposite1 libxdamage1 libxrandr2 libgbm1 \
    libpango-1.0-0 libasound2 libnss3 libnspr4 libxkbcommon0 \
    libx11-6 libxext6 libxfixes3 libxcursor1 libxi6 libxcb1 \
    libgtk-3-0 libatomic1 \
    fonts-dejavu-core fontconfig \
    || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg \
    || install_static_ffmpeg || true
}

if command -v yum >/dev/null 2>&1 || command -v dnf >/dev/null 2>&1; then
  install_yum || warn "yum/dnf 部分包可能失败（可忽略已装齐的）"
  ok "RHEL/Alinux 系统包处理完成"
elif command -v apt-get >/dev/null 2>&1; then
  install_apt
  ok "Debian/Ubuntu 系统包处理完成"
else
  warn "未识别包管理器，跳过系统包"
fi

if command -v ffmpeg >/dev/null 2>&1; then
  ok "ffmpeg $(ffmpeg -version 2>/dev/null | head -1)"
else
  bad "ffmpeg 仍不可用"
fi

# ── 2. Python venv 包 ─────────────────────────────────────────────────────
sec "2. Python 依赖"
PY="${VENV}/bin/python"
PIP="${VENV}/bin/pip"
if [[ ! -x "$PY" ]]; then
  bad "找不到 venv: $PY"
  exit 1
fi
ok "python $($PY -V 2>&1)"

if [[ "$SKIP_PIP" = "1" ]]; then
  warn "跳过 pip 安装 (--skip-pip)"
else
  "$PIP" install -U pip setuptools wheel \
    -i "$PIP_INDEX" --trusted-host "$PIP_HOST" >/dev/null
  for req in requirements.txt requirements-prod.txt requirements-cosight.txt; do
    if [[ -f "$ROOT/$req" ]]; then
      echo "  pip install -r $req"
      "$PIP" install -r "$ROOT/$req" \
        -i "$PIP_INDEX" --trusted-host "$PIP_HOST" || warn "$req 部分失败"
      ok "$req"
    else
      warn "缺少 $req，跳过"
    fi
  done
  # 明确确保抓图 / Chroma SQLite 补丁（即使 requirements 未写入旧环境）
  "$PIP" install -U 'playwright>=1.40.0' 'pysqlite3-binary>=0.5.0' \
    -i "$PIP_INDEX" --trusted-host "$PIP_HOST" || warn "playwright/pysqlite3 pip 失败"
fi

# ── 3. Playwright 浏览器 ──────────────────────────────────────────────────
sec "3. Playwright Chromium"
if [[ "$SKIP_PW" = "1" ]]; then
  warn "跳过 playwright install (--skip-playwright)"
else
  if "$PY" -c "import playwright" 2>/dev/null; then
    "$PY" -m playwright install chromium || warn "playwright install chromium 失败"
    # Debian 系可装 OS deps；RHEL 上面已手工装库，apt 缺失时忽略
    "$PY" -m playwright install-deps chromium 2>/dev/null || true
    if "$PY" - <<'PY'
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
    b.new_page()
    b.close()
print("chromium_ok")
PY
    then
      ok "Chromium 可启动"
    else
      bad "Chromium 启动失败（检查共享库）"
    fi
  else
    bad "playwright 模块未安装"
  fi
fi

# ── 4. 自检摘要 ───────────────────────────────────────────────────────────
sec "4. 自检"
"$PY" - <<'PY'
import importlib, shutil, sys
try:
    import pysqlite3
    sys.modules["sqlite3"] = pysqlite3
except Exception:
    pass
mods = [
    "fastapi", "uvicorn", "openai", "PIL", "docx", "pypdf", "cv2", "numpy",
    "playwright", "chromadb", "mcp", "lagent", "duckduckgo_search", "pysqlite3",
]
print("python", sys.version.split()[0])
print("ffmpeg", shutil.which("ffmpeg") or "MISSING")
for m in mods:
    try:
        importlib.import_module(m)
        print(f"  + {m}")
    except Exception as e:
        print(f"  - {m}: {type(e).__name__}: {e}")
PY

ok "常用环境配置完成"
echo "提示：若刚装完依赖，请重启 uvicorn/gunicorn 使 worker 加载新模块。"
