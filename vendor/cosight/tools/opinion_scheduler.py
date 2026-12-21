#!/usr/bin/env python
# coding=utf-8
"""
智城通 · 舆情定时监测调度器

按固定间隔或每日多个时点自动跑舆情 DAG，并（可选）经 PushPlus 推送微信。

用法（在 Co-Sight-master 目录）::

    # 立即跑一轮（适合 Windows 计划任务 / cron）
    python tools/opinion_scheduler.py --once

    # 常驻：每 6 小时一轮
    python tools/opinion_scheduler.py --loop --interval-hours 6

    # 常驻：每天 08:00 / 14:00 / 20:00
    python tools/opinion_scheduler.py --loop --at 08:00,14:00,20:00

环境变量（见 .env_template）::

    OPINION_SCHEDULE_QUERY / OPINION_SCHEDULE_CITY
    OPINION_SCHEDULE_INTERVAL_HOURS / OPINION_SCHEDULE_AT
    OPINION_SCHEDULE_PUSH / OPINION_PUSH_DEDUPE_HOURS
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

# Windows 控制台 UTF-8，避免 ✓ 等字符炸日志
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:
    pass

from app.common.logger_util import logger  # noqa: E402

STATE_DIR = ROOT / "work_space" / "opinion_schedule"
STATE_PATH = STATE_DIR / "state.json"
LOCK_PATH = STATE_DIR / "scheduler.lock"

DEFAULT_QUERY = (
    "监测成都市近24小时事故、突发事件、爆料传言等舆情信号，"
    "评估风险并生成预警简报"
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _default_query() -> str:
    city = (os.getenv("OPINION_SCHEDULE_CITY") or "成都").strip()
    q = (os.getenv("OPINION_SCHEDULE_QUERY") or "").strip()
    if q:
        return q
    if city and city not in DEFAULT_QUERY:
        return (
            f"监测{city}市近24小时事故、突发事件、爆料传言等舆情信号，"
            f"评估风险并生成预警简报"
            if not city.endswith("市")
            else f"监测{city}近24小时事故、突发事件、爆料传言等舆情信号，评估风险并生成预警简报"
        )
    return DEFAULT_QUERY


def _load_state() -> dict:
    try:
        if STATE_PATH.is_file():
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"runs": []}


def _save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    # 只保留最近 50 次运行记录
    runs = state.get("runs") or []
    state["runs"] = runs[-50:]
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _acquire_lock() -> bool:
    """简单文件锁，避免重叠跑两轮监测。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if LOCK_PATH.is_file():
        try:
            age = time.time() - LOCK_PATH.stat().st_mtime
            # 超过 2 小时视为僵尸锁
            if age < 2 * 3600:
                pid = LOCK_PATH.read_text(encoding="utf-8").strip()
                logger.warning("opinion scheduler locked by pid=%s age=%.0fs", pid, age)
                return False
        except Exception:
            pass
    LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    return True


def _release_lock() -> None:
    try:
        LOCK_PATH.unlink(missing_ok=True)
    except Exception:
        pass


def _load_farmer_functions() -> dict:
    """复用 farmer_api 原生 web_search；失败则空字典（Actor 仍可用 MCP）。"""
    try:
        from cosight_server.deep_research.routers.farmer_api import _FARMER_FUNCTIONS

        return dict(_FARMER_FUNCTIONS)
    except Exception as exc:
        logger.warning("scheduler: load _FARMER_FUNCTIONS failed (%s), using empty dict", exc)
        return {}


def run_one(
    query: Optional[str] = None,
    enable_push: Optional[bool] = None,
) -> dict[str, Any]:
    """执行一轮舆情监测。"""
    from farmer_cosight import run_farmer_cosight

    q = (query or _default_query()).strip()
    if enable_push is None:
        enable_push = _env_bool("OPINION_SCHEDULE_PUSH", True)

    if not _acquire_lock():
        return {"ok": False, "error": "another_run_in_progress", "skipped": True}

    started = datetime.now()
    logger.info("=== opinion schedule START %s ===", started.strftime("%Y-%m-%d %H:%M:%S"))
    logger.info("query=%s push=%s", q[:80], enable_push)

    outcome: dict[str, Any] = {}
    try:
        functions = _load_farmer_functions()
        outcome = run_farmer_cosight(
            query=q,
            farmer_functions=functions,
            memory_context="【定时监测】本轮由 opinion_scheduler 自动触发。",
            history_context="",
            enable_push=enable_push,
        )
    except Exception as exc:
        logger.error("opinion schedule failed: %s\n%s", exc, traceback.format_exc())
        outcome = {"ok": False, "error": str(exc), "elapsed_ms": 0}
    finally:
        _release_lock()

    ended = datetime.now()
    record = {
        "started_at": started.isoformat(timespec="seconds"),
        "ended_at": ended.isoformat(timespec="seconds"),
        "ok": bool(outcome.get("ok")),
        "elapsed_ms": outcome.get("elapsed_ms"),
        "workspace": outcome.get("workspace"),
        "plan_id": outcome.get("plan_id"),
        "error": outcome.get("error"),
        "pushplus": outcome.get("pushplus"),
        "query": q[:200],
    }
    state = _load_state()
    state["last_run"] = record
    state.setdefault("runs", []).append(record)
    _save_state(state)

    logger.info(
        "=== opinion schedule END ok=%s elapsed=%sms push=%s ===",
        record["ok"],
        record.get("elapsed_ms"),
        (outcome.get("pushplus") or {}).get("ok")
        if isinstance(outcome.get("pushplus"), dict)
        else None,
    )
    return outcome


def _parse_at_times(raw: str) -> list[tuple[int, int]]:
    times: list[tuple[int, int]] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            hh, mm = part.split(":")
            h, m = int(hh), int(mm)
            if 0 <= h <= 23 and 0 <= m <= 59:
                times.append((h, m))
        except Exception:
            logger.warning("ignore invalid --at time: %s", part)
    return sorted(set(times))


def _next_at_datetime(times: list[tuple[int, int]], now: Optional[datetime] = None) -> datetime:
    now = now or datetime.now()
    candidates: list[datetime] = []
    for h, m in times:
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if t <= now:
            t += timedelta(days=1)
        candidates.append(t)
    return min(candidates)


def loop_interval(hours: float, query: Optional[str], enable_push: Optional[bool]) -> None:
    interval_sec = max(300.0, hours * 3600)  # 最少 5 分钟
    logger.info("opinion scheduler loop: every %.2f hours", hours)
    while True:
        run_one(query=query, enable_push=enable_push)
        logger.info("sleep %.0f seconds until next run…", interval_sec)
        time.sleep(interval_sec)


def loop_at(times: list[tuple[int, int]], query: Optional[str], enable_push: Optional[bool]) -> None:
    logger.info(
        "opinion scheduler loop: daily at %s",
        ", ".join(f"{h:02d}:{m:02d}" for h, m in times),
    )
    while True:
        nxt = _next_at_datetime(times)
        wait = (nxt - datetime.now()).total_seconds()
        logger.info("next run at %s (sleep %.0fs)", nxt.strftime("%Y-%m-%d %H:%M"), max(0, wait))
        if wait > 0:
            time.sleep(wait)
        run_one(query=query, enable_push=enable_push)
        time.sleep(2)  # 避开同一分钟内重复触发


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="智城通舆情定时监测调度器")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="只跑一轮后退出（默认）")
    mode.add_argument("--loop", action="store_true", help="常驻循环")

    p.add_argument("--query", default="", help="监测问句（默认读 OPINION_SCHEDULE_QUERY）")
    p.add_argument(
        "--interval-hours",
        type=float,
        default=None,
        help="循环间隔小时数（默认 OPINION_SCHEDULE_INTERVAL_HOURS 或 6）",
    )
    p.add_argument(
        "--at",
        default="",
        help="每日触发时点，逗号分隔，如 08:00,14:00,20:00（优先于间隔）",
    )
    p.add_argument("--push", dest="push", action="store_true", help="强制开启 PushPlus")
    p.add_argument("--no-push", dest="push", action="store_false", help="强制关闭 PushPlus")
    p.set_defaults(push=None)
    return p


def main() -> int:
    args = build_parser().parse_args()
    query = args.query.strip() or None

    enable_push = args.push
    if enable_push is None:
        enable_push = _env_bool("OPINION_SCHEDULE_PUSH", True)

    # 默认 --once
    if not args.loop:
        outcome = run_one(query=query, enable_push=enable_push)
        print(json.dumps({
            "ok": outcome.get("ok"),
            "elapsed_ms": outcome.get("elapsed_ms"),
            "workspace": outcome.get("workspace"),
            "error": outcome.get("error"),
            "pushplus": outcome.get("pushplus"),
        }, ensure_ascii=False, indent=2))
        return 0 if outcome.get("ok") else 1

    at_raw = (args.at or os.getenv("OPINION_SCHEDULE_AT") or "").strip()
    times = _parse_at_times(at_raw)
    if times:
        loop_at(times, query=query, enable_push=enable_push)
        return 0

    hours = args.interval_hours
    if hours is None:
        hours = float(os.getenv("OPINION_SCHEDULE_INTERVAL_HOURS") or "6")
    loop_interval(hours, query=query, enable_push=enable_push)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        logger.info("opinion scheduler stopped by user")
        _release_lock()
        sys.exit(0)
