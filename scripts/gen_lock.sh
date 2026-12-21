#!/usr/bin/env bash
# =============================================================================
# 生成依赖锁定文件（阶段 3 · P2-1 依赖版本未锁定）
# -----------------------------------------------------------------------------
# 现状：requirements*.txt 大量使用 >=，无 lock 文件 → 构建不可复现，
#       今天能装的版本明天可能被上游替换（供应链风险 + 线上行为漂移）。
#
# 本脚本做三件事：
#   1. 在**部署环境的 venv** 里 pip freeze，产出 requirements.lock（全部 ==）
#   2. 校验顶层依赖（requirements.txt）在 lock 中都有对应版本
#   3. 打印与 requirements.txt 的实际差异，便于人工确认后收敛
#
# 用法（服务器上执行，或在任意使用该 venv 的机器上）：
#   bash scripts/gen_lock.sh
#   VENV=/boot/SGY/ToolStack/.venv bash scripts/gen_lock.sh
#
# 之后发布即可：
#   pip install -r requirements.lock        # 可复现安装
# =============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${VENV:-$ROOT/.venv}"
PIP="$VENV/bin/pip"
[ -x "$PIP" ] || PIP="$VENV/Scripts/pip.exe"
[ -x "$PIP" ] || PIP="$(command -v pip3 || command -v pip)"

echo "使用 pip：$PIP"
"$PIP" --version

LOCK="$ROOT/requirements.lock"
SRC="$ROOT/requirements.txt"

echo
echo "== 1. pip freeze -> $LOCK =="
{
  echo "# ToolStack 依赖锁定文件（自动生成，请勿手工编辑）"
  echo "# 生成时间：$(date '+%Y-%m-%d %H:%M:%S')"
  echo "# 生成主机：$(hostname)   Python：$("$VENV/bin/python" --version 2>/dev/null || python3 --version)"
  echo "# 安装方式：pip install -r requirements.lock"
  echo "#"
  echo "# 为什么需要：requirements.txt 用 >=，构建不可复现；本文件全部 == 精确锁定。"
  echo "# 升级依赖的流程：改 requirements.txt -> 在测试机 pip install -U -> 重跑本脚本 -> 跑 pytest 与冒烟 -> 发布"
  echo
  "$PIP" freeze --exclude-editable | grep -v '^-e' | sort
} > "$LOCK"

TOTAL="$(grep -c '==' "$LOCK" || true)"
echo "  锁定 $TOTAL 个包"

echo
echo "== 2. 顶层依赖覆盖校验 =="
MISSING=0
while IFS= read -r line; do
  line="$(echo "$line" | sed 's/#.*//' | xargs || true)"
  [ -z "$line" ] && continue
  case "$line" in -r*|--*) continue ;; esac
  name="$(echo "$line" | sed -E 's/[<>=!~\[].*//' | xargs)"
  if grep -qiE "^${name//_/[_-]}==" "$LOCK"; then
    ver="$(grep -iE "^${name//_/[_-]}==" "$LOCK" | head -1)"
    echo "  ✅ $name -> $ver"
  else
    echo "  ❌ $name 未出现在 lock 中（可能是间接依赖或名称不一致）"
    MISSING=$((MISSING+1))
  fi
done < "$SRC"

echo
echo "== 3. 完成 =="
echo "  lock 文件：$LOCK（$TOTAL 个包，$(du -h "$LOCK" | cut -f1)）"
if [ "$MISSING" -gt 0 ]; then
  echo "  ⚠️ 有 $MISSING 个顶层依赖未在 lock 中找到，请人工核对（大小写/包名差异）"
fi
echo
echo "建议：把 requirements.lock 提交到版本库，并在 CI / 发布脚本中改用它。"
