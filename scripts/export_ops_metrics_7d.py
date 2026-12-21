# -*- coding: utf-8 -*-
"""导出近 7 天成本–质量–漏斗一页数字（修改四）。

用法::

    python scripts/export_ops_metrics_7d.py
    python scripts/export_ops_metrics_7d.py --out docs/metrics_7d_latest.md
    python scripts/export_ops_metrics_7d.py --json logs/metrics_7d.json

口径见 docs/成本质量指标字典.md。不新建大屏，只读现有 DB/JSONL。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TZ_NAME = "Asia/Shanghai"


def _tz():
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(_TZ_NAME)
    except Exception:
        from datetime import timezone

        return timezone(timedelta(hours=8))


def _day_str(ts: Optional[int] = None) -> str:
    dt = datetime.fromtimestamp(ts or time.time(), tz=_tz())
    return dt.strftime("%Y-%m-%d")


def _start_day(days: int = 7) -> str:
    return (datetime.now(tz=_tz()) - timedelta(days=int(days) - 1)).strftime("%Y-%m-%d")


def _parse_meta(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        o = json.loads(raw)
        return o if isinstance(o, dict) else {}
    except Exception:
        return {}


def _load_seed_user_ids() -> Set[int]:
    """可选名单：workspace/ops/seed_user_ids.json → [1,2,…] 或 {\"ids\":[…]}。"""
    from config import WORKSPACE

    path = Path(WORKSPACE) / "ops" / "seed_user_ids.json"
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    if isinstance(data, list):
        return {int(x) for x in data if str(x).isdigit() or isinstance(x, int)}
    if isinstance(data, dict):
        ids = data.get("ids") or data.get("user_ids") or []
        return {int(x) for x in ids}
    return set()


def _is_seed_activity(meta: Dict[str, Any], resource_id: str = "") -> bool:
    if meta.get("seed") is True:
        return True
    rid = str(resource_id or "")
    return rid.startswith("seed")


def collect(*, days: int = 7) -> Dict[str, Any]:
    from config import WORKSPACE
    from services import activity_log, admin_wiki_entries, kb_iterate, usage_meter
    from services import analysis_history

    days = max(1, min(int(days), 90))
    start = _start_day(days)
    today = _day_str()
    seed_uids = _load_seed_user_ids()

    # —— Token / 调用 ——
    tok_today = usage_meter.sum_tokens(day=today)
    tok_week = usage_meter.sum_tokens(days=days)
    daily = usage_meter.daily_totals(limit=days)
    try:
        active_7d = usage_meter.active_users(days=days)
    except Exception:
        active_7d = None

    # —— 对话 / 漏斗（activity）——
    activity_log.init_activity_db()
    chat_all = chat_seed = chat_nonseed = 0
    chat_fail = 0
    post_create = 0
    shadow_ok = shadow_fail = 0
    tool_ok_sum = tool_fail_sum = 0
    hist_trunc = 0
    compress_n = 0
    with activity_log._conn() as con:  # noqa: SLF001 - 只读聚合
        rows = con.execute(
            """
            SELECT event_type, status, user_id, resource_id, meta
            FROM activity_events
            WHERE day >= ?
            """,
            (start,),
        ).fetchall()
    for et, status, uid, rid, meta_raw in rows:
        meta = _parse_meta(meta_raw)
        et = str(et or "")
        if et == "chat.send":
            chat_all += 1
            if _is_seed_activity(meta, str(rid or "")) or (
                uid is not None and int(uid) in seed_uids
            ):
                chat_seed += 1
            else:
                chat_nonseed += 1
            if str(status or "").lower() in ("fail", "error"):
                chat_fail += 1
        elif et == "community.post.create":
            post_create += 1
        elif et == "agent.eval.shadow":
            st = str(status or "").lower()
            if st == "fail" or meta.get("verify_ok") is False:
                shadow_fail += 1
            else:
                shadow_ok += 1
        elif et == "agent.tool_stats":
            try:
                tool_ok_sum += int(meta.get("tool_ok") or 0)
                tool_fail_sum += int(meta.get("tool_fail") or 0)
            except (TypeError, ValueError):
                pass
        elif et == "chat.history_truncated":
            hist_trunc += 1
        elif et == "agent.context_compress":
            compress_n += 1

    # —— 反馈 ——
    fb = kb_iterate.list_feedback(limit=2000)
    items = list(fb.get("items") or [])
    # 近 7 天：按 ts 过滤
    cutoff = datetime.now(tz=_tz()) - timedelta(days=days)

    def _in_window(row: Dict[str, Any]) -> bool:
        ts = row.get("ts") or ""
        try:
            # isoformat
            s = str(ts).replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_tz())
            return dt.astimezone(_tz()) >= cutoff
        except Exception:
            return True  # 无时戳则计入样本（保守）

    fb_win = [x for x in items if isinstance(x, dict) and _in_window(x)]
    useful = sum(1 for x in fb_win if x.get("useful"))
    useless = sum(1 for x in fb_win if not x.get("useful"))
    # 去 seed：user_id 在名单，或 note/question 带明显种子标记；无名单时仅剔除 meta 不可得 → 保留双口径
    fb_ns = [
        x
        for x in fb_win
        if not (
            (x.get("user_id") is not None and int(x["user_id"]) in seed_uids)
            or str(x.get("note") or "").startswith("[seed]")
            or x.get("seed") is True
        )
    ]
    useful_ns = sum(1 for x in fb_ns if x.get("useful"))
    useless_ns = sum(1 for x in fb_ns if not x.get("useful"))

    # —— 专栏 ——
    try:
        wiki = admin_wiki_entries.overview()
    except Exception as e:
        wiki = {"ok": False, "error": str(e)}

    # —— 做 / 面：分析历史 ——
    reports = analysis_history.list_reports(limit=80)
    since_ts = int(cutoff.timestamp())
    do_n = iv_n = 0
    for r in reports:
        try:
            if int(r.get("created_at") or 0) < since_ts:
                continue
        except Exception:
            continue
        kind = str(r.get("kind") or "")
        if kind == "interview":
            iv_n += 1
        elif kind in ("project", "resume", "resume_review"):
            do_n += 1
        else:
            do_n += 1  # 其他分析也算「做」

    # —— 任务 Top ——
    try:
        tasks = activity_log.agent_task_type_stats(days=days, limit=10)
    except Exception as e:
        tasks = {"ok": False, "error": str(e), "items": []}

    shadow_total = shadow_ok + shadow_fail
    chat_fail_rate = (chat_fail / chat_all) if chat_all else None
    shadow_pass_rate = (shadow_ok / shadow_total) if shadow_total else None
    tool_total = tool_ok_sum + tool_fail_sum
    tool_fail_rate = (tool_fail_sum / tool_total) if tool_total else None
    fb_ratio = (useful / (useful + useless)) if (useful + useless) else None
    fb_ratio_ns = (
        (useful_ns / (useful_ns + useless_ns)) if (useful_ns + useless_ns) else None
    )

    return {
        "ok": True,
        "generated_at": datetime.now(tz=_tz()).isoformat(),
        "window_days": days,
        "day_from": start,
        "day_to": today,
        "seed_user_ids_loaded": len(seed_uids),
        "seed_filter_note": (
            "activity: meta.seed / resource_id^=seed / optional seed_user_ids.json; "
            "usage tokens 无逐条 seed 标记→默认含 seed；feedback 按 user_id 名单或 seed 字段"
        ),
        "cost": {
            "tokens_today": tok_today.get("total_tokens") or 0,
            "calls_today": tok_today.get("calls") or 0,
            "tokens_7d": tok_week.get("total_tokens") or 0,
            "calls_7d": tok_week.get("calls") or 0,
            "active_users_7d": active_7d,
            "includes_seed": True,
        },
        "quality": {
            "chat_send_7d": chat_all,
            "chat_send_7d_seed": chat_seed,
            "chat_send_7d_non_seed": chat_nonseed,
            "chat_fail_7d": chat_fail,
            "chat_fail_rate_7d": chat_fail_rate,
            "eval_shadow_ok_7d": shadow_ok,
            "eval_shadow_fail_7d": shadow_fail,
            "eval_shadow_pass_rate_7d": shadow_pass_rate,
            "tool_ok_7d": tool_ok_sum,
            "tool_fail_7d": tool_fail_sum,
            "tool_fail_rate_7d": tool_fail_rate,
            "history_truncated_7d": hist_trunc,
            "context_compress_7d": compress_n,
            "feedback_useful_7d": useful,
            "feedback_useless_7d": useless,
            "feedback_useful_ratio_7d": fb_ratio,
            "feedback_useful_ratio_7d_non_seed": fb_ratio_ns,
            "feedback_non_seed_n": len(fb_ns),
        },
        "wiki": {
            "total_pages": wiki.get("total_pages"),
            "new_7d": wiki.get("new_7d"),
            "new_today": wiki.get("new_today"),
            "sections": [
                {
                    "id": s.get("id"),
                    "name": s.get("name"),
                    "pages": s.get("pages"),
                    "new_7d": s.get("new_7d"),
                }
                for s in (wiki.get("sections") or [])[:12]
            ],
        },
        "funnel_7d": {
            "ask_chat_send": chat_all,
            "ask_chat_send_non_seed": chat_nonseed,
            "read_wiki_new_pages": wiki.get("new_7d"),
            "do_analysis_reports": do_n,
            "review_community_posts": post_create,
            "interview_reports": iv_n,
            "note": "粗计数：读用专栏新增页近似，非「打开即学会」；评用发帖数非互评质量",
        },
        "agent_tasks_top": (tasks.get("items") or [])[:10],
        "usage_daily": daily,
        "workspace": str(WORKSPACE).replace("\\", "/"),
    }


def render_md(data: Dict[str, Any]) -> str:
    c = data.get("cost") or {}
    q = data.get("quality") or {}
    w = data.get("wiki") or {}
    f = data.get("funnel_7d") or {}

    def pct(x: Any) -> str:
        if x is None:
            return "n/a"
        try:
            return f"{100 * float(x):.1f}%"
        except Exception:
            return "n/a"

    lines = [
        f"# 运营指标一页纸（近 {data.get('window_days')} 天）",
        "",
        f"- 生成时间：`{data.get('generated_at')}`",
        f"- 窗口：`{data.get('day_from')}` → `{data.get('day_to')}`",
        f"- seed 名单加载：`{data.get('seed_user_ids_loaded')}` 个 uid",
        f"- 过滤说明：{data.get('seed_filter_note')}",
        "",
        "## 成本",
        "",
        f"| 指标 | 值 | 含 seed |",
        f"| --- | --- | --- |",
        f"| tokens 今日 | {c.get('tokens_today')} | 是 |",
        f"| calls 今日 | {c.get('calls_today')} | 是 |",
        f"| tokens 近窗 | {c.get('tokens_7d')} | 是 |",
        f"| calls 近窗 | {c.get('calls_7d')} | 是 |",
        f"| 活跃用户 | {c.get('active_users_7d')} | 是 |",
        "",
        "## 质量（对话 / 影子评测 / 反馈）",
        "",
        f"| 指标 | 值 |",
        f"| --- | --- |",
        f"| chat.send 全部 | {q.get('chat_send_7d')} |",
        f"| chat.send seed | {q.get('chat_send_7d_seed')} |",
        f"| chat.send 非 seed | {q.get('chat_send_7d_non_seed')} |",
        f"| chat 失败率 | {pct(q.get('chat_fail_rate_7d'))} |",
        f"| eval_shadow 通过率 | {pct(q.get('eval_shadow_pass_rate_7d'))}（ok={q.get('eval_shadow_ok_7d')} fail={q.get('eval_shadow_fail_7d')}） |",
        f"| 工具失败率 | {pct(q.get('tool_fail_rate_7d'))}（ok={q.get('tool_ok_7d')} fail={q.get('tool_fail_7d')}） |",
        f"| 历史截断次数 | {q.get('history_truncated_7d')} |",
        f"| 上下文压缩触发 | {q.get('context_compress_7d')} |",
        f"| 反馈 useful 比（窗内） | {pct(q.get('feedback_useful_ratio_7d'))}（{q.get('feedback_useful_7d')}/{ (q.get('feedback_useful_7d') or 0) + (q.get('feedback_useless_7d') or 0) }） |",
        f"| 反馈 useful 比（去 seed 尽力） | {pct(q.get('feedback_useful_ratio_7d_non_seed'))}（n={q.get('feedback_non_seed_n')}） |",
        "",
        "## 专栏",
        "",
        f"| 指标 | 值 |",
        f"| --- | --- |",
        f"| 总页数 | {w.get('total_pages')} |",
        f"| 新增近窗 | {w.get('new_7d')} |",
        f"| 新增今日 | {w.get('new_today')} |",
        "",
        "## 五步漏斗粗计数（不得当作学习成效）",
        "",
        f"| 步骤 | 近似指标 | 值 |",
        f"| --- | --- | --- |",
        f"| 问 | chat.send | {f.get('ask_chat_send')}（非 seed {f.get('ask_chat_send_non_seed')}） |",
        f"| 读 | 专栏 new_7d 页 | {f.get('read_wiki_new_pages')} |",
        f"| 做 | 分析报告条数 | {f.get('do_analysis_reports')} |",
        f"| 评 | 社区发帖事件 | {f.get('review_community_posts')} |",
        f"| 面 | 面试报告条数 | {f.get('interview_reports')} |",
        "",
        f"> {f.get('note')}",
        "",
        "## 任务类型 Top（近窗）",
        "",
    ]
    items = data.get("agent_tasks_top") or []
    if not items:
        lines.append("_无数据_")
    else:
        lines.append("| task | name | calls | pct |")
        lines.append("| --- | --- | --- | --- |")
        for it in items:
            lines.append(
                f"| {it.get('id') or it.get('task_id') or ''} "
                f"| {it.get('name') or it.get('label') or ''} "
                f"| {it.get('calls') if it.get('calls') is not None else it.get('count')} "
                f"| {it.get('pct', '')} |"
            )
    lines.append("")
    lines.append("口径字典：`docs/成本质量指标字典.md`")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--out", default="docs/metrics_7d_latest.md")
    ap.add_argument("--json", dest="json_out", default="")
    args = ap.parse_args()

    data = collect(days=args.days)
    md = render_md(data)
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print("wrote", out)

    if args.json_out:
        jp = Path(args.json_out)
        if not jp.is_absolute():
            jp = ROOT / jp
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", jp)

    print(
        "summary",
        {
            "tokens_7d": (data.get("cost") or {}).get("tokens_7d"),
            "chat_non_seed": (data.get("quality") or {}).get("chat_send_7d_non_seed"),
            "wiki_new_7d": (data.get("wiki") or {}).get("new_7d"),
        },
    )
    return 0 if data.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
