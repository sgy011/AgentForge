# -*- coding: utf-8 -*-
"""发布门禁一键跑（修改五）。

用法::

    python scripts/check_release_gates.py
    python scripts/check_release_gates.py --base http://127.0.0.1:5000
    python scripts/check_release_gates.py --skip-live --json logs/release_gates.json

默认跑：regression/capability --strict、session isolation、（可选）live health。
退出码 0 = 全部通过。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]


def _run(cmd: List[str], *, name: str) -> Dict[str, Any]:
    print(f"\n==> {name}\n$ {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    ok = proc.returncode == 0
    print(f"[{'PASS' if ok else 'FAIL'}] {name} exit={proc.returncode}")
    return {"name": name, "ok": ok, "exit_code": proc.returncode, "cmd": cmd}


def _run_kb_gold(py: str) -> Dict[str, Any]:
    """专栏/KB 金标召回门禁：eval_gold_qa 低于阈值则失败。"""
    print("\n==> kb_gold_eval\n$ inline eval_gold_qa")
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from services.kb_iterate import eval_gold_qa

        report = eval_gold_qa()
        ok = bool(report.get("ok"))
        print(
            f"[{'PASS' if ok else 'FAIL'}] kb_gold_eval "
            f"recall={report.get('recall_at_k')} "
            f"min={report.get('min_recall')} "
            f"hit={report.get('hit')}/{report.get('total')} "
            f"gate={report.get('gate')}"
        )
        return {
            "name": "kb_gold_eval",
            "ok": ok,
            "exit_code": 0 if ok else 1,
            "recall_at_k": report.get("recall_at_k"),
            "min_recall": report.get("min_recall"),
            "hit": report.get("hit"),
            "total": report.get("total"),
            "gold_path": report.get("gold_path"),
        }
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] kb_gold_eval {type(e).__name__}: {e}")
        return {
            "name": "kb_gold_eval",
            "ok": False,
            "exit_code": 1,
            "error": str(e),
        }


def _live_health(base: str) -> Dict[str, Any]:
    url = base.rstrip("/") + "/api/health"
    print(f"\n==> live_health\nGET {url}")
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            body = r.read().decode("utf-8", "replace")
            j = json.loads(body) if body else {}
            ok = r.status == 200 and bool(j.get("ok") or j.get("agent") or j.get("status") == "ok" or r.status == 200)
            # health 可能无 ok 字段，以 200 + JSON 为准
            ok = r.status == 200
            print(f"[PASS] live_health status={r.status} snip={body[:120]}")
            return {"name": "live_health", "ok": ok, "exit_code": 0 if ok else 1, "body_snip": body[:200]}
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] live_health {type(e).__name__}: {e}")
        return {"name": "live_health", "ok": False, "exit_code": 1, "error": str(e)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Release gates (mod 5)")
    ap.add_argument("--base", default="", help="可选：对 base 做 /api/health（如 http://127.0.0.1:5000）")
    ap.add_argument("--skip-live", action="store_true")
    ap.add_argument("--skip-isolation", action="store_true", help="仅调试用")
    ap.add_argument("--json", dest="json_out", default="")
    args = ap.parse_args()

    py = sys.executable
    results: List[Dict[str, Any]] = []
    results.append(
        _run(
            [py, "scripts/run_agent_eval.py", "--suite", "regression", "--strict"],
            name="eval_regression_strict",
        )
    )
    results.append(
        _run(
            [py, "scripts/run_agent_eval.py", "--suite", "capability", "--strict"],
            name="eval_capability_strict",
        )
    )
    results.append(_run_kb_gold(py))
    results.append(
        _run(
            [
                py,
                "-m",
                "pytest",
                "tests/test_studio_sandbox.py",
                "tests/test_download_authz.py",
                "tests/test_path_redact_ui.py",
                "tests/test_cosight_run_index.py",
                "-q",
            ],
            name="security_sandbox_download_redact",
        )
    )
    # 安全计划二：Agent 执行面威胁 ID（断网/密钥/降级档/路径/剪枝/配额 + 未测哨兵）
    results.append(
        _run(
            [py, "-m", "pytest", "tests/test_agent_security_threats.py", "-q"],
            name="security_agent_runtime",
        )
    )
    # 测试计划二：风险 backlog 补洞（双槽/续作/下载 Unicode/SSE·kb/prune/面试/配额/FTS/用量）
    results.append(
        _run(
            [py, "-m", "pytest", "tests/test_plan2_risk_gaps.py", "-q"],
            name="test_plan2_risk_gaps",
        )
    )
    if not args.skip_isolation:
        results.append(
            _run([py, "scripts/check_session_isolation.py"], name="session_isolation")
        )
    if args.skip_live:
        print("\n(skip live_health: --skip-live)")
    elif args.base:
        results.append(_live_health(args.base))
    else:
        print("\n(skip live_health: 未传 --base；发布现网请加 --base URL)")

    ok = all(r.get("ok") for r in results)
    summary = {
        "ok": ok,
        "results": results,
        "roles": {
            "eval_regression_strict": "研发 / CI",
            "eval_capability_strict": "研发 / CI",
            "kb_gold_eval": "研发 / CI（专栏检索金标）",
            "security_sandbox_download_redact": "研发 / 安全（沙箱断网·下载鉴权·路径脱敏·run 索引）",
            "security_agent_runtime": "研发 / 安全（Agent 威胁表 B 区机读用例）",
            "test_plan2_risk_gaps": "研发 / 测试（测试三次·计划二风险补洞）",
            "session_isolation": "研发 / 安全（Web 租户隔离 10 条）",
            "live_health": "运维",
        },
    }
    if args.json_out:
        out = Path(args.json_out)
        if not out.is_absolute():
            out = ROOT / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", out)

    print("\n" + ("RELEASE GATES PASS" if ok else "RELEASE GATES FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
