# -*- coding: utf-8 -*-
"""运行智能体离线轨迹评测（regression / capability）。

用法::

    python scripts/run_agent_eval.py
    python scripts/run_agent_eval.py --suite regression --strict
    python scripts/run_agent_eval.py --suite capability --strict
    python scripts/run_agent_eval.py --id export_docx_must_file
    python scripts/run_agent_eval.py --json out.json --strict

本脚本只做 fixture 级轨迹 + L0 验收，不调用线上 LLM。
在线影子见 AGENT_EVAL_SHADOW / services.agent_eval.maybe_shadow_score。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.agent_eval import run_suite, summarize  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="AgentForge agent trajectory eval runner")
    ap.add_argument("--suite", default="regression", help="evals/<suite>/ 下的用例集")
    ap.add_argument("--id", action="append", default=[], help="只跑指定用例 id，可重复")
    ap.add_argument("--json", dest="json_out", default="", help="写出完整 JSON 报告")
    ap.add_argument("--strict", action="store_true", help="有失败则 exit 1")
    args = ap.parse_args()

    report = run_suite(args.suite, case_ids=args.id or None)
    print(summarize(report))
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"wrote {args.json_out}")

    if report.get("error"):
        return 2
    if args.strict and not report.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
