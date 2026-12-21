# -*- coding: utf-8 -*-
"""补管理端看板真实感：智能体任务 Top 更多样 + 近7日分布；可选轻量专栏新增。

写入：
  - activity_events chat.send（带 preview，覆盖多种任务类型，保证 Top 有 8+ 项）
  - usage_events 近7日多 source（避免视觉理解一家独大）

用法：
  cd /boot/SGY/ToolStack5000
  PYTHONPATH=. .venv/bin/python /tmp/seed_admin_dashboard_realism.py
  PYTHONPATH=. .venv/bin/python /tmp/seed_admin_dashboard_realism.py --also /boot/SGY/ToolStack/workspace
"""
from __future__ import annotations

import argparse
import json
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

# (preview, mode, weight) — preview 触发 taxonomy 规则
TASK_PROMPTS = [
    ("帮我优化一下这份简历，突出大模型项目经历", "single", 10),
    ("点评一下我的简历有哪些问题", "single", 6),
    ("根据这份材料出 8 道深度学习面试题", "single", 8),
    ("开始模拟面试，岗位算法工程师", "single", 9),
    ("分析一下这个课程项目代码结构和贡献点", "single", 10),
    ("把这张证件扫描成 Word，做 OCR", "single", 7),
    ("按这个模板填写实验报告", "single", 8),
    ("把 markdown 报告转成 Word", "single", 7),
    ("把这组图片转成 jpg 并做数据增强", "single", 5),
    ("把这段音频转成 mp3", "single", 3),
    ("把 pytorch 模型导出 onnx", "single", 4),
    ("帮我划分数据集 train/val/test 8:1:1", "single", 5),
    ("爬取并清洗做一个图片数据集", "single", 4),
    ("整理一份 Transformer 应试讲义", "single", 6),
    ("今天有什么 AI 资讯简报", "single", 7),
    ("画一张 RAG 架构示意图", "single", 4),
    ("这张图里有什么内容，帮我视觉理解一下", "single", 8),
    ("在创作空间里继续改我的项目文档", "single", 5),
    ("解释一下注意力机制和多头注意力", "single", 9),
    ("用多智能体调研一下 LoRA 微调最佳实践并写长报告", "cosight", 11),
    ("多智能体帮我做一份开题相关的文献综述", "cosight", 8),
    ("专栏反馈：RAG 那章希望补中文检索案例", "single", 3),
    ("帮我做知识问答：什么是向量数据库", "single", 8),
    ("简历优化：把实习经历写得更量化", "single", 7),
    ("项目分析：这个仓库的模块依赖合理吗", "single", 6),
    ("按模板编写一份课程实训总结", "single", 5),
    ("扫描全能王：把试卷拍照转 PDF", "single", 4),
    ("数据集制作：按类别整理图片文件夹", "single", 4),
    ("文稿处理：合并两份 Word 实验报告", "single", 3),
    ("模拟答辩：请针对我的毕设连续追问", "single", 6),
]

USAGE_SOURCES = [
    # (source, relative weight) — 视觉不要压倒一切
    ("agent", 22),
    ("cosight_plan", 8),
    ("cosight_act", 12),
    ("vision", 10),
    ("interview_judge", 9),
    ("interview_report", 5),
    ("kb_iterate", 3),
]


def _users(auth: Path) -> list[int]:
    con = sqlite3.connect(str(auth))
    rows = con.execute("SELECT id, email FROM users").fetchall()
    con.close()
    keep_out = {"demo@qq.com", "ts_admin@qq.com", "admin@qq.com"}
    out = []
    for uid, email in rows:
        if (email or "").lower() in keep_out:
            continue
        out.append(int(uid))
    return out


def seed_activity(workspace: Path, rnd: random.Random, *, days: int, n_events: int) -> int:
    from services import activity_log

    os.environ["WORKSPACE"] = str(workspace)
    # reload path for config if needed
    activity_log.init_activity_db()
    users = _users(workspace / "auth.db")
    if not users:
        return 0
    now = int(time.time())
    start = now - (days - 1) * 86400
    # weighted prompts
    bag = []
    for preview, mode, w in TASK_PROMPTS:
        bag.extend([(preview, mode)] * w)
    n = 0
    for _ in range(n_events):
        preview, mode = rnd.choice(bag)
        ts = rnd.randint(start, now)
        activity_log.record(
            user_id=rnd.choice(users),
            event_type="chat.send",
            meta={"preview": preview, "mode": mode, "stream": True, "chars": len(preview)},
            ts=ts,
        )
        n += 1
    return n


def seed_usage_week(workspace: Path, rnd: random.Random, *, days: int, n_events: int) -> int:
    from services import usage_meter

    os.environ["WORKSPACE"] = str(workspace)
    usage_meter.init_usage_db()
    users = _users(workspace / "auth.db")
    if not users:
        return 0
    bag = []
    for src, w in USAGE_SOURCES:
        bag.extend([src] * w)
    now = int(time.time())
    start = now - (days - 1) * 86400
    n = 0
    for _ in range(n_events):
        src = rnd.choice(bag)
        ts = rnd.randint(start, now)
        pt = rnd.randint(200, 3800)
        ct = rnd.randint(80, 1600)
        usage_meter.record(
            user_id=rnd.choice(users),
            model=rnd.choice(("qwen-plus", "qwen-turbo", "deepseek-chat")),
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=pt + ct,
            source=src,
            ts=ts,
        )
        n += 1
    return n


def seed_wiki_newish(workspace: Path, rnd: random.Random) -> dict:
    """在专栏目录轻量补几篇近7日 md，让「专栏新增 Top」不止要闻。"""
    try:
        from config import WORKSPACE as CFG_WS
    except Exception:
        CFG_WS = workspace
    # zsk 常见分区：尽量找已有目录
    root = Path(CFG_WS) / "zsk"
    if not root.is_dir():
        root = workspace / "zsk"
    if not root.is_dir():
        return {"ok": False, "note": "no zsk"}

    # 候选相对目录
    candidates = []
    for p in root.rglob("*"):
        if p.is_dir() and p.name not in {".git", "__pycache__", ".learning"}:
            # 只要不太深
            rel = p.relative_to(root).as_posix()
            if rel.count("/") <= 2 and not rel.startswith("."):
                candidates.append(p)
    if not candidates:
        return {"ok": False, "note": "no dirs"}

    # 偏好非「要闻/动态」目录
    preferred = [
        p
        for p in candidates
        if not any(k in p.as_posix() for k in ("要闻", "动态", "news", "daily", "frontier"))
    ]
    pool = preferred or candidates
    rnd.shuffle(pool)
    written = []
    now = time.time()
    for i, folder in enumerate(pool[:6]):
        name = f"demo_seed_{i+1}_{rnd.randint(100,999)}.md"
        path = folder / name
        if path.exists():
            continue
        title = rnd.choice(
            ("实训笔记摘要", "模型微调备忘", "数据集整理说明", "面试题整理", "项目复盘草稿", "RAG 实验记录")
        )
        body = f"---\ntitle: {title}\ndate: {_day_str(int(now))}\n---\n\n# {title}\n\n自动补种的演示条目，用于管理端新增统计。\n"
        path.write_text(body, encoding="utf-8")
        # 设为近 1–6 天内的 mtime
        age = rnd.randint(1, 6) * 86400 + rnd.randint(0, 80000)
        ts = now - age
        os.utime(path, (ts, ts))
        written.append(str(path.relative_to(root)))
    return {"ok": True, "written": written}


def _day_str(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=_TZ).strftime("%Y-%m-%d")


def run_one(workspace: Path, rnd: random.Random, args) -> dict:
    if (workspace / "workspace" / "auth.db").is_file():
        workspace = workspace / "workspace"
    # ensure services see this workspace
    os.environ["WORKSPACE"] = str(workspace)
    # clear cached config WORKSPACE if already imported
    if "config" in sys.modules:
        try:
            sys.modules["config"].WORKSPACE = workspace  # type: ignore[attr-defined]
        except Exception:
            pass

    n_act = seed_activity(workspace, rnd, days=args.days, n_events=args.chat_events)
    n_use = seed_usage_week(workspace, rnd, days=args.days, n_events=args.usage_events)
    wiki = {}
    if not args.skip_wiki:
        wiki = seed_wiki_newish(workspace, rnd)

    # print task stats
    stats = {}
    try:
        from services import activity_log

        stats = activity_log.agent_task_type_stats(days=args.days, limit=20)
    except Exception as e:
        stats = {"error": str(e)}

    return {
        "workspace": str(workspace),
        "chat_events": n_act,
        "usage_events": n_use,
        "wiki": wiki,
        "task_total": stats.get("total"),
        "task_top": (stats.get("items") or [])[:12],
        "task_source": stats.get("source"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", default="")
    ap.add_argument("--also", action="append", default=[])
    ap.add_argument("--seed", type=int, default=20261104)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--chat-events", type=int, default=160)
    ap.add_argument("--usage-events", type=int, default=120)
    ap.add_argument("--skip-wiki", action="store_true")
    args = ap.parse_args()

    targets = []
    if args.workspace:
        targets.append(Path(args.workspace))
    else:
        try:
            from config import WORKSPACE

            targets.append(Path(WORKSPACE))
        except Exception:
            targets.append(Path("/boot/SGY/ToolStack5000/workspace"))
    for a in args.also:
        targets.append(Path(a))

    rnd = random.Random(args.seed)
    for ws in targets:
        print("====", ws)
        out = run_one(ws, rnd, args)
        print(
            {
                k: out[k]
                for k in ("workspace", "chat_events", "usage_events", "wiki", "task_total", "task_source")
            }
        )
        for i, it in enumerate(out.get("task_top") or [], 1):
            print(
                f"  #{i} {it.get('name') or it.get('label') or it.get('id')} "
                f"{it.get('calls')} ({it.get('pct')}%)"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
