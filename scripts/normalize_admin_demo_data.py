# -*- coding: utf-8 -*-
"""规范化管理端演示数据：QQ 邮箱 + 用量日期对齐「今天」。

邮箱规则：非管理员账号改为「1/2 开头 + 恰好 10 位数字 + @qq.com」。
日期规则：将 usage_events.day 整体平移，使最近一天 = 今天（Asia/Shanghai），
保留各日相对间隔与 Token 数值不变。

用法：
  cd /boot/SGY/ToolStack   # 或本地仓库根
  PYTHONPATH=. .venv/bin/python scripts/normalize_admin_demo_data.py
  PYTHONPATH=. .venv/bin/python scripts/normalize_admin_demo_data.py --dry-run
"""
from __future__ import annotations

import argparse
import random
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import WORKSPACE  # noqa: E402

_TZ = timezone(timedelta(hours=8))
_QQ_OK = re.compile(r"^[12]\d{9}@qq\.com$")
_KEEP_EMAILS = {
    "ts_admin@qq.com",
    "demo@qq.com",
    "admin@qq.com",
}


def _today() -> str:
    return datetime.now(tz=_TZ).strftime("%Y-%m-%d")


def _parse_day(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=_TZ)


def _rand_qq(rnd: random.Random, used: set[str]) -> str:
    for _ in range(8000):
        qq = rnd.choice(("1", "2")) + "".join(str(rnd.randint(0, 9)) for _ in range(9))
        if qq not in used:
            used.add(qq)
            return qq
    raise RuntimeError("QQ 号段耗尽")


def _auth_db() -> Path:
    return Path(WORKSPACE) / "auth.db"


def _usage_db() -> Path:
    return Path(WORKSPACE) / "usage.db"


def normalize_emails(*, dry_run: bool, seed: int = 20261104) -> dict:
    path = _auth_db()
    if not path.is_file():
        return {"ok": False, "error": f"missing {path}"}
    rnd = random.Random(seed)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT id, email, username FROM users ORDER BY id").fetchall()

    # admin whitelist from env if present
    import os

    for k in ("AGENT_ADMIN_EMAIL", "AGENT_ADMIN_BOOTSTRAP_EMAIL"):
        v = (os.getenv(k) or "").strip().lower()
        if v:
            _KEEP_EMAILS.add(v)

    used: set[str] = set()
    for r in rows:
        em = (r["email"] or "").strip().lower()
        if em.endswith("@qq.com"):
            used.add(em.split("@", 1)[0])

    changed = []
    for r in rows:
        old = (r["email"] or "").strip().lower()
        if not old:
            continue
        if old in _KEEP_EMAILS:
            continue
        # smoke / verify 测试号也改成规范 QQ，避免管理页杂乱
        if _QQ_OK.match(old):
            continue
        qq = _rand_qq(rnd, used)
        new = f"{qq}@qq.com"
        changed.append({"id": r["id"], "username": r["username"], "from": old, "to": new})
        if not dry_run:
            con.execute("UPDATE users SET email=? WHERE id=?", (new, int(r["id"])))

    if not dry_run and changed:
        con.commit()
    con.close()
    return {"ok": True, "changed": len(changed), "samples": changed[:12], "dry_run": dry_run}


def normalize_usage_days(*, dry_run: bool) -> dict:
    path = _usage_db()
    if not path.is_file():
        return {"ok": False, "error": f"missing {path}"}
    con = sqlite3.connect(str(path))
    days = [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT day FROM usage_events WHERE day IS NOT NULL AND day!='' ORDER BY day"
        ).fetchall()
    ]
    if not days:
        con.close()
        return {"ok": True, "shifted": 0, "note": "no usage days"}

    today = _today()
    latest = max(days)
    if latest == today:
        con.close()
        return {"ok": True, "shifted": 0, "latest": latest, "today": today, "note": "already aligned"}

    delta = (_parse_day(today) - _parse_day(latest)).days
    # also fix created_at timestamps by same day delta when present
    mapping = {}
    for d in days:
        nd = (_parse_day(d) + timedelta(days=delta)).strftime("%Y-%m-%d")
        mapping[d] = nd

    # apply in reverse order of day string to reduce unique collisions mid-update
    updates = 0
    if not dry_run:
        # temp suffix pass then final — avoid UNIQUE conflicts if any
        for old, new in sorted(mapping.items(), reverse=True):
            cur = con.execute(
                "UPDATE usage_events SET day=? WHERE day=?",
                (f"__tmp__{new}", old),
            )
            updates += cur.rowcount
        for new in sorted(set(mapping.values())):
            con.execute(
                "UPDATE usage_events SET day=? WHERE day=?",
                (new, f"__tmp__{new}"),
            )
        # shift ts if column exists
        cols = {r[1] for r in con.execute("PRAGMA table_info(usage_events)").fetchall()}
        if "ts" in cols or "created_at" in cols:
            col = "ts" if "ts" in cols else "created_at"
            con.execute(
                f"UPDATE usage_events SET {col} = {col} + ? WHERE {col} IS NOT NULL",
                (int(delta) * 86400,),
            )
        con.commit()
    con.close()
    return {
        "ok": True,
        "shifted_days": delta,
        "rows_touched": updates,
        "old_latest": latest,
        "new_latest": today,
        "span": f"{mapping[min(days)]} → {today}",
        "dry_run": dry_run,
        "sample_map": {k: mapping[k] for k in list(sorted(mapping.keys(), reverse=True))[:5]},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--emails-only", action="store_true")
    ap.add_argument("--days-only", action="store_true")
    ap.add_argument("--seed", type=int, default=20261104)
    args = ap.parse_args()

    print(f"WORKSPACE={WORKSPACE}")
    print(f"today(CN)={_today()} dry_run={args.dry_run}")

    out = {}
    if not args.days_only:
        er = normalize_emails(dry_run=args.dry_run, seed=args.seed)
        out["emails"] = er
        print("emails:", {k: er[k] for k in er if k != "samples"})
        for s in er.get("samples") or []:
            print(f"  #{s['id']} {s['from']} -> {s['to']}")
    if not args.emails_only:
        dr = normalize_usage_days(dry_run=args.dry_run)
        out["days"] = dr
        print("days:", dr)

    return 0 if out.get("emails", {}).get("ok", True) and out.get("days", {}).get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
