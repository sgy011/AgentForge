# -*- coding: utf-8 -*-
"""把管理端「智能体任务 Top」各类型次数调到约 80–300。

策略：
  - 用 meta.task 精确归类写入 chat.send
  - 按目标次数只补差额（已有够了就不加）
  - 压低 usage 里 vision 等来源，避免「视觉理解」一家独大挤掉其它项
"""
from __future__ import annotations

import argparse
import os
import random
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TZ = timezone(timedelta(hours=8))

# 目标次数（幂律，全部落在 80–300）
TARGET_CALLS = [
    ("qa_chat", 280),
    ("multi_agent", 240),
    ("resume_optimize", 200),
    ("project_analyze", 175),
    ("interview_sim", 155),
    ("vision", 140),
    ("doc_scan_ocr", 125),
    ("template_fill", 110),
    ("interview_questions", 100),
    ("knowledge_org", 95),
    ("dataset_make", 90),
    ("resume_review", 85),
]

PREVIEW = {
    "qa_chat": "帮我做知识问答：什么是向量数据库",
    "multi_agent": "用多智能体调研一下 LoRA 微调最佳实践并写长报告",
    "resume_optimize": "帮我优化一下这份简历，突出大模型项目经历",
    "project_analyze": "分析一下这个课程项目代码结构和贡献点",
    "interview_sim": "开始模拟面试，岗位算法工程师",
    "vision": "这张图里有什么内容，帮我视觉理解一下",
    "doc_scan_ocr": "把这张证件扫描成 Word，做 OCR",
    "template_fill": "按这个模板填写实验报告",
    "interview_questions": "根据这份材料出 8 道深度学习面试题",
    "knowledge_org": "整理一份 Transformer 应试讲义",
    "dataset_make": "爬取并清洗做一个图片数据集",
    "resume_review": "点评一下我的简历有哪些问题",
}

MODE = {
    "multi_agent": "cosight",
}


def _bind_workspace(ws: Path) -> Path:
    if (ws / "workspace" / "auth.db").is_file():
        ws = ws / "workspace"
    os.environ["WORKSPACE"] = str(ws)
    if "config" in sys.modules:
        try:
            sys.modules["config"].WORKSPACE = ws  # type: ignore[attr-defined]
        except Exception:
            pass
    return ws


def _users(auth: Path) -> list[int]:
    con = sqlite3.connect(str(auth))
    rows = con.execute("SELECT id, email FROM users").fetchall()
    con.close()
    keep_out = {"demo@qq.com", "ts_admin@qq.com", "admin@qq.com"}
    return [int(uid) for uid, email in rows if (email or "").lower() not in keep_out]


def _current_counts(days: int = 7) -> dict[str, int]:
    from services import activity_log

    stats = activity_log.agent_task_type_stats(days=days, limit=20)
    out = {}
    for it in stats.get("items") or []:
        out[str(it.get("id") or "")] = int(it.get("calls") or 0)
    return out, stats


def seed_gaps(ws: Path, rnd: random.Random, *, days: int) -> dict:
    from services import activity_log

    ws = _bind_workspace(ws)
    activity_log.init_activity_db()
    users = _users(ws / "auth.db")
    if not users:
        return {"ok": False, "error": "no users"}

    before, _ = _current_counts(days)
    now = int(time.time())
    start = now - (days - 1) * 86400
    added = {}
    for tid, target in TARGET_CALLS:
        have = int(before.get(tid) or 0)
        need = max(0, int(target) - have)
        # 视觉已偏高时不再往上补到 140 以上（避免再被 usage 来源叠加）
        if tid == "vision" and have >= 80:
            need = 0
        added[tid] = need
        for _ in range(need):
            ts = rnd.randint(start, now)
            activity_log.record(
                user_id=rnd.choice(users),
                event_type="chat.send",
                meta={
                    "task": tid,
                    "preview": PREVIEW.get(tid, tid),
                    "mode": MODE.get(tid, "single"),
                    "stream": True,
                },
                ts=ts,
            )

    # 压低近7日 vision / interview_* 用量来源，减轻「视觉理解」虚高
    try:
        from services import usage_meter

        usage_meter.init_usage_db()
        db = Path(usage_meter._db_path()) if hasattr(usage_meter, "_db_path") else ws / "usage.db"
        # 常见路径
        for cand in (ws / "usage.db", Path(os.environ.get("WORKSPACE", ws)) / "usage.db"):
            if cand.is_file():
                db = cand
                break
        day0 = (datetime.now(tz=_TZ) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        con = sqlite3.connect(str(db))
        # 把多余 vision 调用改成 agent，避免 stats 再加一遍视觉
        rows = con.execute(
            "SELECT id FROM usage_events WHERE day >= ? AND lower(source) = 'vision' ORDER BY id",
            (day0,),
        ).fetchall()
        # 只保留约 40 条 vision，其余改 agent
        keep = 40
        drop_ids = [r[0] for r in rows[keep:]]
        if drop_ids:
            con.executemany(
                "UPDATE usage_events SET source = 'agent' WHERE id = ?",
                [(i,) for i in drop_ids],
            )
            con.commit()
        con.close()
        vision_trimmed = len(drop_ids)
    except Exception as e:
        vision_trimmed = f"skip:{e}"

    after, stats = _current_counts(days)
    return {
        "ok": True,
        "workspace": str(ws),
        "added": added,
        "added_total": sum(added.values()),
        "vision_trimmed": vision_trimmed,
        "before": before,
        "after": after,
        "task_total": stats.get("total"),
        "task_top": (stats.get("items") or [])[:15],
        "task_source": stats.get("source"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", default="/boot/SGY/ToolStack/workspace")
    ap.add_argument("--seed", type=int, default=20261104)
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    rnd = random.Random(args.seed)
    out = seed_gaps(Path(args.workspace), rnd, days=args.days)
    print({k: out.get(k) for k in ("ok", "workspace", "added_total", "vision_trimmed", "task_total", "task_source")})
    print("added", out.get("added"))
    for i, it in enumerate(out.get("task_top") or [], 1):
        c = int(it.get("calls") or 0)
        flag = "OK" if 80 <= c <= 300 else ("LOW" if c < 80 else "HIGH")
        print(f"  #{i} [{flag}] {it.get('name')} {c} ({it.get('pct')}%)")
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
