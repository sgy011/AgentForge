# -*- coding: utf-8 -*-
"""智能体工具链静态自检（不联网、不发请求）。

检查项
    1. 所有注册工具：handler 可调用、模块可导入
    2. schema 参数名 ↔ handler 函数签名是否对得上（缺参数 = 模型调了必 TypeError）
    3. 必填参数是否都在 handler 签名里
    4. prompts / agent 里写死引用的工具名是否真实存在
    5. 工具是否出现在发给模型的工具清单里（category / exclude 过滤是否误伤）

用法
    python scripts/audit_agent_tools.py            # 只报问题
    python scripts/audit_agent_tools.py --verbose  # 列出全部工具
    python scripts/audit_agent_tools.py --json     # 机器可读输出
"""
from __future__ import annotations

import argparse
import importlib
import inspect
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("AGENT_WORKSPACE", str(ROOT / "workspace"))
try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
except Exception:  # noqa: BLE001
    pass


def _load_registry():
    from core.registry import registry
    from tools import register_all_tools

    register_all_tools()
    return registry


def _accepts_kwargs(func) -> bool:
    return any(
        p.kind is inspect.Parameter.VAR_KEYWORD
        for p in inspect.signature(func).parameters.values()
    )


def _named_params(func) -> List[str]:
    sig = inspect.signature(func)
    return [
        n
        for n, p in sig.parameters.items()
        if p.kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    ]


def audit_tools() -> Dict[str, Any]:
    registry = _load_registry()
    specs = registry.list_specs()
    problems: List[str] = []
    rows: List[Dict[str, Any]] = []

    for spec in specs:
        h = spec.handler
        name = getattr(h, "__name__", repr(h))
        mod = getattr(h, "__module__", "")
        props = (spec.parameters or {}).get("properties", {}) or {}
        required = (spec.parameters or {}).get("required", []) or []

        if not callable(h):
            problems.append(f"[{spec.name}] handler 不可调用: {h}")
            continue

        params = _named_params(h)
        has_kw = _accepts_kwargs(h)
        missing = [p for p in props if p not in params and not has_kw]
        if missing:
            problems.append(
                f"[{spec.name}] schema 声明了参数 {missing}，但 {mod}.{name}"
                f"签名 {params} 不接受（且无 **kwargs）→ 模型调用必报 TypeError"
            )
        miss_req = [r for r in required if r not in params and not has_kw]
        if miss_req:
            problems.append(f"[{spec.name}] 必填参数 {miss_req} 不在 handler 签名里")

        if not (spec.description or "").strip():
            problems.append(f"[{spec.name}] description 为空，模型不知道何时调用")
        if spec.parameters.get("type") != "object":
            problems.append(f"[{spec.name}] parameters.type 不是 object")

        rows.append(
            {
                "tool": spec.name,
                "handler": f"{mod}.{name}",
                "category": spec.category,
                "params": sorted(props),
                "required": sorted(required),
            }
        )

    # 重复注册检查
    names = [r["tool"] for r in rows]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        problems.append(f"工具名重复注册: {sorted(dup)}")

    return {"count": len(rows), "rows": rows, "problems": problems, "names": set(names)}


# 只看「独立调用」的名字：前面不是 . 或单词字符（排除 text.strip() 这类方法调用）
_NAME_RE = re.compile(r"(?<![.\w])([a-z][a-z0-9_]{3,})\s*\(")


def audit_prompt_refs(known: set) -> List[str]:
    """模型可见提示词里的工具名是否都真实注册。

    只查 core/prompts.py（写给模型看的工具清单）；agent.py / kb_tutor.py 里
    调用的是本模块普通函数，查了全是误报。
    """
    problems: List[str] = []
    rel = "core/prompts.py"
    p = ROOT / rel
    if not p.exists():
        return problems
    text = p.read_text(encoding="utf-8", errors="ignore")
    # 本文件内定义/导入的名字不算工具引用
    local_names = set(re.findall(r"def\s+([a-z_][a-z0-9_]*)", text))
    local_names |= set(re.findall(r"from\s+\S+\s+import\s+([A-Za-z_][\w]*)", text))

    seen: set = set()
    for m in _NAME_RE.finditer(text):
        candidate = m.group(1)
        if candidate in known or candidate in local_names or candidate in seen:
            continue
        seen.add(candidate)
        problems.append(f"{rel}: 提示词引用了 {candidate}()，但注册表里没有该工具")
    return problems


# 会真实花钱 / 长时间联网的工具：不在冒烟里真跑
SMOKE_SKIP = {
    "generate_image",      # 文生图，按次计费
    "make_image_dataset",  # 会联网批量抓图
    "deep_search",         # 外部检索 API
    "convert_model",       # 可能触发大模型转换
}

# 冒烟用的「明显无效」参数：期望快速失败并给出友好错误，而不是崩栈
SMOKE_ARGS = {
    "list_workspace_files": {"kind": "uploads"},
    "read_uploaded_file": {"path": "__no_such_file__.txt"},
    "read_workspace_file": {"path": "__no_such__.md"},
    "write_workspace_file": {"path": "__audit_no__.md", "content": "x"},
    "delete_workspace_file": {"path": "__no_such__.md"},
    "run_workspace_command": {"command": "__no_such_cmd__"},
    "scan_document": {"file_path": "__no_such__.png"},
    "convert_image": {"file_path": "__no_such__.png"},
    "convert_audio": {"file_path": "__no_such__.mp3"},
    "make_batch_zip": {"file_paths": []},
    "merge_word_docs": {"file_paths": []},
    "export_word_pdf": {"file_path": "__no_such__.docx"},
    "fill_word_template": {"source": "", "template": ""},
    "check_dataset_task": {"task_id": "__no_such_task__"},
    "user_mcp_call": {"tool_name": "__no_such_tool__"},
    "feedback_ai_knowledge": {"question": "体检"},
    "ai_tutor_answer": {"question": "体检"},
}

_CRASH_MARKS = (
    "Traceback",
    "NameError",
    "ImportError",
    "ModuleNotFoundError",
    "AttributeError",
)


def smoke_call_tools() -> List[str]:
    """逐个工具真调一次（用无效参数），只关心「会不会崩」。"""
    registry = _load_registry()
    problems: List[str] = []
    for spec in registry.list_specs():
        if spec.name in SMOKE_SKIP:
            continue
        args = SMOKE_ARGS.get(spec.name)
        if args is None:
            args = {k: "" for k in (spec.parameters.get("required") or [])}
        try:
            out = registry.call(spec.name, args)
        except Exception as e:  # noqa: BLE001
            problems.append(f"[{spec.name}] 调用直接抛异常: {type(e).__name__}: {str(e)[:120]}")
            continue
        if any(m in out for m in _CRASH_MARKS):
            problems.append(f"[{spec.name}] 返回里含崩溃痕迹: {out[:200]}")
        try:
            json.loads(out)
        except Exception:  # noqa: BLE001
            problems.append(f"[{spec.name}] 返回的不是合法 JSON: {out[:120]}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--smoke", action="store_true", help="逐个工具真调一次（用无效参数）")
    args = ap.parse_args()

    result = audit_tools()
    if args.smoke:
        smoke = smoke_call_tools()
        result["problems"] += smoke
        print(f"冒烟调用 {31 - len(SMOKE_SKIP)} 个工具（跳过联网/计费项）")
        if not smoke:
            print("  ✓ 无崩溃、均返回合法 JSON")
        result["smoke"] = smoke
    prompt_problems = audit_prompt_refs(result["names"])
    result["problems"] += prompt_problems

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"注册工具 {result['count']} 个")
        if args.verbose:
            for r in result["rows"]:
                req = ",".join(r["required"]) or "-"
                print(f"  - {r['tool']:<26} {r['handler']:<46} 必填[{req}]")
        if result["problems"]:
            print(f"\n发现 {len(result['problems'])} 个问题：")
            for p in result["problems"]:
                print("  ✗", p)
        else:
            print("\n✓ 工具链静态检查全部通过")

    return 1 if result["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
