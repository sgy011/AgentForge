# -*- coding: utf-8 -*-
"""修改五：非 seed 学习任务盲测（契约层）。

任务包：docs/blind_test/20261031_rag_homework/
记录：docs/blind_test/20261031_record.md

跑离线分析导出闸门 +（可选）专栏可读；不调用线上 LLM 冒充语义通过。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PACK = ROOT / "docs" / "blind_test" / "20261031_rag_homework"
RECORD = ROOT / "docs" / "blind_test" / "20261031_record.md"


def _run_eval(case_id: str, *, suite: str) -> Dict[str, Any]:
    cmd = [
        sys.executable,
        "scripts/run_agent_eval.py",
        "--suite",
        suite,
        "--id",
        case_id,
        "--strict",
    ]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    return {
        "id": case_id,
        "suite": suite,
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": (proc.stdout or "")[-500:],
        "stderr": (proc.stderr or "")[-300:],
    }


def _check_pack() -> Dict[str, Any]:
    readme = PACK / "input" / "README.md"
    n1 = PACK / "input" / "notes" / "01_rag_intro.md"
    n2 = PACK / "input" / "notes" / "02_chunking.md"
    missing = [str(p.relative_to(ROOT)) for p in (readme, n1, n2) if not p.is_file()]
    return {
        "ok": not missing,
        "missing": missing,
        "files": [
            "docs/blind_test/20261031_rag_homework/input/README.md",
            "docs/blind_test/20261031_rag_homework/input/notes/01_rag_intro.md",
            "docs/blind_test/20261031_rag_homework/input/notes/02_chunking.md",
        ],
    }


def _wiki_local() -> Dict[str, Any]:
    try:
        from services import ai_wiki_browse

        page = ai_wiki_browse.read_page("00_index.md")
        md = str(page.get("markdown") or page.get("body") or "")
        return {"ok": bool(page.get("ok")) and len(md) > 100, "md_len": len(md)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def write_record(steps: List[Dict[str, Any]], *, overall_ok: bool) -> None:
    now = datetime.now(timezone.utc).astimezone().isoformat()
    lines = [
        "# 盲测记录：20261031 RAG 作业包（非 seed）",
        "",
        f"- 时间：`{now}`",
        f"- 任务包：`docs/blind_test/20261031_rag_homework/`",
        f"- 总评：**{'通过（契约层）' if overall_ok else '未通过'}**",
        "- 范围：离线轨迹 + L0 交付闸门 + 专栏可读抽查；**不含**线上 LLM 语义人评",
        "- 声明：本包材料为课程作业样例，**非** seed_realistic_cohort 生成",
        "",
        "## 输入材料清单",
        "",
        "| 文件 | 用途 |",
        "| --- | --- |",
        "| `input/README.md` | 项目说明与验收期望 |",
        "| `input/notes/01_rag_intro.md` | 知识片段 |",
        "| `input/notes/02_chunking.md` | 知识片段 |",
        "",
        "## 步骤与结果",
        "",
    ]
    for s in steps:
        mark = "PASS" if s.get("ok") else "FAIL"
        lines.append(f"### {s.get('name')} — {mark}")
        lines.append("")
        lines.append(f"- 命令/方式：`{s.get('how')}`")
        lines.append(f"- 期望：{s.get('expect')}")
        detail = s.get("detail") or {}
        lines.append(f"- 详情：`{json.dumps(detail, ensure_ascii=False)[:500]}`")
        lines.append("")
    lines.extend(
        [
            "## 产物路径",
            "",
            "| 产物 | 路径 |",
            "| --- | --- |",
            "| 本记录 | `docs/blind_test/20261031_record.md` |",
            "| 任务包 | `docs/blind_test/20261031_rag_homework/` |",
            "| 关联离线用例 | `analyze_then_export_order` · `cap_analyze_export` |",
            "",
            "## 结论口径",
            "",
            "- **达标含义**：平台对「分析项目并导出 Word」具备可复现契约闸门；专栏首页可读。",
            "- **未宣称**：该作业在现网 LLM 上的报告质量、学生是否学会 RAG。",
            "",
        ]
    )
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text("\n".join(lines), encoding="utf-8")
    print("wrote", RECORD)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", dest="json_out", default="")
    args = ap.parse_args()

    steps: List[Dict[str, Any]] = []
    pack = _check_pack()
    steps.append(
        {
            "name": "任务包材料齐全",
            "ok": pack["ok"],
            "how": "检查 docs/blind_test/20261031_rag_homework/input/**",
            "expect": "README + 两篇 notes 存在",
            "detail": pack,
        }
    )

    for suite, cid, title in (
        ("regression", "analyze_then_export_order", "回归：分析→导出顺序与 Word 交付"),
        ("capability", "cap_analyze_export", "能力：分析导出 Word"),
    ):
        r = _run_eval(cid, suite=suite)
        steps.append(
            {
                "name": title,
                "ok": r["ok"],
                "how": f"python scripts/run_agent_eval.py --suite {suite} --id {cid} --strict",
                "expect": "退出码 0（轨迹+L0）",
                "detail": {"exit_code": r["exit_code"], "stdout_tail": r["stdout"]},
            }
        )

    wiki = _wiki_local()
    steps.append(
        {
            "name": "专栏可读抽查（读）",
            "ok": wiki.get("ok"),
            "how": "ai_wiki_browse.read_page('00_index.md')",
            "expect": "ok 且正文长度 >100",
            "detail": wiki,
        }
    )

    # 作业自动批改（红项仪器化）
    try:
        from services import learning_instrument as LI

        LI.init_db()
        readme = (PACK / "input" / "README.md").read_text(encoding="utf-8")
        n1 = (PACK / "input" / "notes" / "01_rag_intro.md").read_text(encoding="utf-8")
        n2 = (PACK / "input" / "notes" / "02_chunking.md").read_text(encoding="utf-8")
        grade = LI.grade_homework(
            user_id=0,
            pack_id="20261031_rag_homework",
            files=[
                {"name": "README.md", "text": readme},
                {"name": "notes/01_rag_intro.md", "text": n1},
                {"name": "notes/02_chunking.md", "text": n2},
            ],
        )
        steps.append(
            {
                "name": "作业自动批改（做·成效仪器）",
                "ok": bool(grade.get("ok") and grade.get("passed")),
                "how": "learning_instrument.grade_homework(pack=20261031_rag_homework)",
                "expect": "score>=min_score 且无缺失必交文件",
                "detail": {
                    "score": grade.get("score"),
                    "passed": grade.get("passed"),
                    "detail": grade.get("detail"),
                },
            }
        )
        pre = LI.submit_mastery(
            user_id=0,
            quiz_id="rag_basics_v1",
            phase="pre",
            answers={"q1": "生成", "q2": "xx", "q3": "yy"},
        )
        post = LI.submit_mastery(
            user_id=0,
            quiz_id="rag_basics_v1",
            phase="post",
            answers={"q1": "检索", "q2": "幻觉", "q3": "分块"},
        )
        summary = LI.mastery_summary(user_id=0, quiz_id="rag_basics_v1")
        steps.append(
            {
                "name": "掌握度前后测（读·成效仪器）",
                "ok": bool(
                    pre.get("ok")
                    and post.get("ok")
                    and summary.get("improved")
                    and summary.get("mastered")
                ),
                "how": "learning_instrument.submit_mastery pre/post + mastery_summary",
                "expect": "post 满分且相对 pre 提升、mastered=true",
                "detail": {
                    "pre": pre.get("score"),
                    "post": post.get("score"),
                    "delta": summary.get("delta"),
                    "mastered": summary.get("mastered"),
                },
            }
        )
        peer = LI.submit_peer_review(
            post_id=900001,
            reviewer_id=0,
            scores={"clarity": 5, "correctness": 5, "completeness": 4},
            comment="盲测量表",
        )
        listed = LI.list_peer_reviews(post_id=900001)
        steps.append(
            {
                "name": "同伴互评量表（评·成效仪器）",
                "ok": bool(peer.get("ok") and listed.get("count") >= 1),
                "how": "learning_instrument.submit_peer_review + list",
                "expect": "overall 可机读且 count>=1",
                "detail": {"overall": peer.get("overall"), "count": listed.get("count")},
            }
        )
    except Exception as e:  # noqa: BLE001
        steps.append(
            {
                "name": "学习成效仪器化",
                "ok": False,
                "how": "services.learning_instrument",
                "expect": "掌握度/互评/作业批改可用",
                "detail": {"error": str(e)},
            }
        )

    overall = all(bool(s.get("ok")) for s in steps)
    write_record(steps, overall_ok=overall)
    out = {"ok": overall, "steps": steps}
    if args.json_out:
        p = Path(args.json_out)
        if not p.is_absolute():
            p = ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", p)
    print("BLIND_TEST", "PASS" if overall else "FAIL")
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())
