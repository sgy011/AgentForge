# -*- coding: utf-8 -*-
"""为管理端「今日用量 Top 用户」补更真实的分层数据（约 Top 8）。

- 排除 demo / ts_admin（可选）
- 选取 8 名普通学员，按幂律分配今日 Token：第1名最高，第4–8名也有可见量
- 写入多条 usage_events（不同 source / 时段），并同步一份到 activity 任务统计

用法（服务器）：
  cd /boot/SGY/ToolStack5000
  PYTHONPATH=. .venv/bin/python /tmp/seed_today_usage_top.py
  # 同步到另一套：
  PYTHONPATH=. .venv/bin/python /tmp/seed_today_usage_top.py --also /boot/SGY/ToolStack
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

SOURCES = (
    ("agent", 0.45),
    ("cosight_plan", 0.12),
    ("cosight_act", 0.18),
    ("interview_judge", 0.10),
    ("interview_report", 0.05),
    ("vision", 0.10),
)

MODELS = ("qwen-plus", "qwen-plus", "qwen-turbo", "deepseek-chat")

# 今日 Top 相对权重（归一化后乘总盘）；保证 4–8 名也有量
TOP_WEIGHTS = (28, 18, 14, 11, 9, 8, 7, 5)

KEEP_OUT = {"demo@qq.com", "ts_admin@qq.com", "admin@qq.com"}


def _today() -> str:
    return datetime.now(tz=_TZ).strftime("%Y-%m-%d")


def _pick_source(rnd: random.Random) -> str:
    r = rnd.random()
    acc = 0.0
    for name, w in SOURCES:
        acc += w
        if r <= acc:
            return name
    return SOURCES[-1][0]


def _load_users(auth_db: Path) -> list[dict]:
    con = sqlite3.connect(str(auth_db))
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT id, username, email FROM users ORDER BY id").fetchall()
    con.close()
    out = []
    for r in rows:
        em = (r["email"] or "").lower()
        if em in KEEP_OUT:
            continue
        out.append({"id": int(r["id"]), "username": r["username"], "email": em})
    return out


def _clear_today(usage_db: Path, day: str, user_ids: list[int]) -> int:
    """清掉这些用户今日旧记录，避免叠成夸张数字；保留其他用户历史日。"""
    if not user_ids:
        return 0
    con = sqlite3.connect(str(usage_db))
    qmarks = ",".join("?" * len(user_ids))
    cur = con.execute(
        f"DELETE FROM usage_events WHERE day=? AND user_id IN ({qmarks})",
        [day, *user_ids],
    )
    n = cur.rowcount
    con.commit()
    con.close()
    return n


def seed_one(
    *,
    workspace: Path,
    seed: int,
    total_tokens_budget: int,
    top_n: int,
    clear_today: bool,
) -> dict:
    auth = workspace / "auth.db"
    usage = workspace / "usage.db"
    if not auth.is_file() or not usage.is_file():
        return {"ok": False, "error": f"missing db under {workspace}"}

    rnd = random.Random(seed)
    users = _load_users(auth)
    if len(users) < top_n:
        top_n = len(users)
    if top_n <= 0:
        return {"ok": False, "error": "no eligible users"}

    # 固定选人：按 id 稳定抽样，保证可复跑
    ranked = sorted(users, key=lambda u: u["id"])
    # 打乱但可复现，再取 top_n
    rnd.shuffle(ranked)
    chosen = ranked[:top_n]
    # 按权重排序展示（第1名最勤）
    weights = list(TOP_WEIGHTS[:top_n])
    wsum = float(sum(weights))
    budgets = [max(8000, int(total_tokens_budget * (w / wsum))) for w in weights]

    day = _today()
    if clear_today:
        deleted = _clear_today(usage, day, [u["id"] for u in chosen])
    else:
        deleted = 0

    # 今天 08:00–22:30 之间撒点
    now = datetime.now(tz=_TZ)
    start = now.replace(hour=8, minute=0, second=0, microsecond=0)
    if start > now:
        start = now - timedelta(hours=10)
    end = now

    inserts = []
    for u, budget in zip(chosen, budgets):
        # 每人 6–18 次调用，次数随名次略减
        n_calls = rnd.randint(6, 18)
        # 切分 budget
        parts = [rnd.random() + 0.15 for _ in range(n_calls)]
        s = sum(parts)
        toks = [max(400, int(budget * p / s)) for p in parts]
        # 微调总和
        drift = budget - sum(toks)
        toks[-1] = max(400, toks[-1] + drift)

        for tt in toks:
            ratio = rnd.uniform(0.55, 0.82)
            pt = int(tt * ratio)
            ct = max(80, tt - pt)
            span = max(1, int((end - start).total_seconds()))
            ts = int((start + timedelta(seconds=rnd.randint(0, span))).timestamp())
            inserts.append(
                (
                    ts,
                    day,
                    int(u["id"]),
                    rnd.choice(MODELS),
                    pt,
                    ct,
                    pt + ct,
                    _pick_source(rnd),
                )
            )

    inserts.sort(key=lambda x: x[0])
    con = sqlite3.connect(str(usage))
    con.executemany(
        """
        INSERT INTO usage_events
          (ts, day, user_id, model, prompt_tokens, completion_tokens, total_tokens, source)
        VALUES (?,?,?,?,?,?,?,?)
        """,
        inserts,
    )
    con.commit()

    # 汇总核对
    rows = con.execute(
        """
        SELECT user_id, SUM(total_tokens) AS t, COUNT(*) AS c
        FROM usage_events WHERE day=?
        GROUP BY user_id ORDER BY t DESC LIMIT 10
        """,
        (day,),
    ).fetchall()
    con.close()

    # 拼用户名
    by_id = {u["id"]: u for u in users}
    top = []
    for uid, t, c in rows:
        u = by_id.get(int(uid), {})
        top.append(
            {
                "user_id": int(uid),
                "username": u.get("username"),
                "email": u.get("email"),
                "tokens": int(t),
                "calls": int(c),
            }
        )

    # 可选：补一点今日 chat 活动，让「任务 Top」也不空
    try:
        sys.path.insert(0, str(workspace.parent if (workspace.parent / "services").is_dir() else ROOT))
        os.environ.setdefault("WORKSPACE", str(workspace))
        from services import activity_log  # noqa: WPS433

        activity_log.init_activity_db()
        previews = (
            "帮我优化一下这份简历",
            "分析一下这个课程项目",
            "解释注意力机制",
            "出几道深度学习面试题",
            "按模板填实验报告",
            "今天有什么 AI 要闻",
            "把 markdown 转 Word",
            "扫描这张表成 Excel",
        )
        for u, budget in zip(chosen, budgets):
            n = max(2, min(8, budget // 25000))
            for _ in range(n):
                span = max(1, int((end - start).total_seconds()))
                ts = int((start + timedelta(seconds=rnd.randint(0, span))).timestamp())
                activity_log.record(
                    user_id=int(u["id"]),
                    event_type="chat.send",
                    meta={
                        "preview": rnd.choice(previews),
                        "mode": rnd.choice(("single", "single", "cosight")),
                    },
                    ts=ts,
                )
    except Exception as e:
        act_err = str(e)
    else:
        act_err = ""

    return {
        "ok": True,
        "workspace": str(workspace),
        "day": day,
        "deleted_today_rows": deleted,
        "inserted": len(inserts),
        "top": top,
        "activity_err": act_err,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--workspace",
        default="",
        help="默认读 config.WORKSPACE；也可显式传 .../workspace",
    )
    ap.add_argument("--also", action="append", default=[], help="额外 workspace 路径再跑一遍")
    ap.add_argument("--seed", type=int, default=20261104)
    ap.add_argument("--budget", type=int, default=1_850_000, help="今日 Top 用户合计 Token 预算")
    ap.add_argument("--top-n", type=int, default=8)
    ap.add_argument("--no-clear", action="store_true")
    args = ap.parse_args()

    targets: list[Path] = []
    if args.workspace:
        targets.append(Path(args.workspace))
    else:
        try:
            from config import WORKSPACE as WS  # noqa: WPS433

            targets.append(Path(WS))
        except Exception:
            targets.append(Path("/boot/SGY/ToolStack5000/workspace"))
    for a in args.also:
        targets.append(Path(a))

    rc = 0
    for ws in targets:
        # allow passing project root
        if (ws / "workspace" / "auth.db").is_file():
            ws = ws / "workspace"
        print("====", ws)
        out = seed_one(
            workspace=ws,
            seed=args.seed,
            total_tokens_budget=args.budget,
            top_n=args.top_n,
            clear_today=not args.no_clear,
        )
        print(out if not out.get("top") else {k: out[k] for k in out if k != "top"})
        for i, row in enumerate(out.get("top") or [], 1):
            print(
                f"  #{i} {row.get('username')} <{row.get('email')}> "
                f"tokens={row.get('tokens')} calls={row.get('calls')}"
            )
        if not out.get("ok"):
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
