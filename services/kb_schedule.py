# -*- coding: utf-8 -*-
"""知识监测定时调度：

- 每周一 00:00：GitHub 项目 + 论文 + 研究博客入库（动态前沿 / 项目跟踪）
- 每天 01:00：刷新「今日 AI 发展动态」缓存（并可增量写入 04_industry）

时区默认 Asia/Shanghai，可用环境变量 AI_KB_TZ 覆盖。
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

# 论文 / 博客 / GitHub —— 周一零点
WEEKLY_KINDS = ("papers", "blogs", "github")
# 行业短讯 —— 随每日动态
DAILY_NEWS_SOURCE_IDS = ("ai_news_daily",)

# 启动补跑：距离上次成功执行超过该间隔就立刻补一次（刚部署/长停机后不用等下周）
_CATCHUP_AFTER = {"weekly": timedelta(days=7), "daily_news": timedelta(hours=20)}
# 连续失败时同一次补跑的最小重试间隔
_MIN_RETRY_GAP = timedelta(minutes=10)
_ROOT = Path(__file__).resolve().parents[1]


def _cache_dir() -> Path:
    try:
        from config import WORKSPACE

        root = Path(WORKSPACE) / ".cache"
    except Exception:
        root = _ROOT / "workspace" / ".cache"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return root


def _state_path() -> Path:
    return _cache_dir() / "kb_schedule_state.json"


def _load_state() -> Dict[str, Any]:
    path = _state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(patch: Dict[str, Any]) -> None:
    state = _load_state()
    state.update(patch)
    try:
        _state_path().write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("schedule state save failed: %s", e)


def last_run_at(kind: str) -> Optional[datetime]:
    """上次执行时间（含失败尝试，避免连环重试）。"""
    row = (_load_state().get(kind) or {}) if isinstance(_load_state().get(kind), dict) else {}
    raw = (row.get("at") or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=_tz())


def _record_run(kind: str, report: Dict[str, Any]) -> None:
    _save_state(
        {
            kind: {
                "at": _now().isoformat(timespec="seconds"),
                "ok": bool(report.get("ok")),
                "ingested": report.get("ingested"),
                "date": (report.get("cache") or {}).get("date")
                or report.get("date")
                or "",
                "errors": [str(x) for x in (report.get("errors") or [])[:3]],
            }
        }
    )


def needs_catch_up(kind: str) -> bool:
    """是否需要启动补跑（AI_KB_CATCHUP=0 可关）。"""
    if not _env_on("AI_KB_CATCHUP", "1"):
        return False
    last = last_run_at(kind)
    if last is None:
        return True
    gap = _CATCHUP_AFTER.get(kind, timedelta(days=7))
    return (_now() - last) >= gap


@contextmanager
def _single_flight(kind: str) -> Iterator[bool]:
    """跨进程互斥：uvicorn 多 worker 下同一任务只跑一次。"""
    path = _cache_dir() / f"kb_schedule_{kind}.lock"
    fh = None
    locked = False
    try:
        fh = open(path, "a+")
        try:
            import fcntl  # POSIX

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except ImportError:
            try:
                import msvcrt  # Windows

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                locked = False
        except OSError:
            locked = False
    except Exception:
        locked = True  # 打不开锁文件时不阻塞业务

    try:
        yield locked
    finally:
        if fh is not None:
            if locked:
                try:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    try:
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except Exception:
                        pass
            try:
                fh.close()
            except Exception:
                pass


def _tz() -> ZoneInfo:
    name = (os.environ.get("AI_KB_TZ") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("Asia/Shanghai")


def _now() -> datetime:
    return datetime.now(_tz())


def _env_on(name: str, default: str = "1") -> bool:
    return (os.environ.get(name) or default).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
        "enabled",
    )


def schedule_enabled() -> bool:
    """默认开启定时；AI_KB_SCHEDULE=0 可关。旧开关 AI_KB_MONITOR=1 也视为开启。"""
    if _env_on("AI_KB_SCHEDULE", "1"):
        return True
    return _env_on("AI_KB_MONITOR", "0")


def _parse_hour_minute(raw: str, default_h: int, default_m: int = 0) -> tuple[int, int]:
    raw = (raw or "").strip()
    if not raw:
        return default_h, default_m
    if ":" in raw:
        a, _, b = raw.partition(":")
        try:
            return max(0, min(23, int(a))), max(0, min(59, int(b or 0)))
        except ValueError:
            return default_h, default_m
    try:
        return max(0, min(23, int(raw))), default_m
    except ValueError:
        return default_h, default_m


def weekly_slot() -> tuple[int, int, int]:
    """返回 (weekday, hour, minute)；weekday: Mon=0 … Sun=6。"""
    # AI_KB_WEEKLY=mon:00:00
    raw = (os.environ.get("AI_KB_WEEKLY") or "mon:00:00").strip().lower()
    day_map = {
        "mon": 0,
        "tue": 1,
        "wed": 2,
        "thu": 3,
        "fri": 4,
        "sat": 5,
        "sun": 6,
        "0": 0,
        "1": 1,
        "2": 2,
        "3": 3,
        "4": 4,
        "5": 5,
        "6": 6,
    }
    if ":" in raw and raw.split(":")[0] in day_map:
        day_s, rest = raw.split(":", 1)
        h, m = _parse_hour_minute(rest, 0, 0)
        return day_map[day_s], h, m
    # 仅时间 → 默认周一
    h, m = _parse_hour_minute(raw, 0, 0)
    return 0, h, m


def daily_news_slot() -> tuple[int, int]:
    """每天几点刷新今日动态；默认 01:00。"""
    return _parse_hour_minute(os.environ.get("AI_NEWS_DAILY_AT") or "1:00", 1, 0)


def seconds_until_weekly() -> float:
    wd, hour, minute = weekly_slot()
    now = _now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    days_ahead = (wd - now.weekday()) % 7
    target = target + timedelta(days=days_ahead)
    if target <= now:
        target = target + timedelta(days=7)
    return max(1.0, (target - now).total_seconds())


def seconds_until_daily_news() -> float:
    hour, minute = daily_news_slot()
    now = _now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target = target + timedelta(days=1)
    return max(1.0, (target - now).total_seconds())


def _is_transient_error(msg: str) -> bool:
    """限流 / 超时 / 连接抖动属瞬时错误：记录但不判定整轮失败（避免告警疲劳）。"""
    s = (msg or "").lower()
    return any(
        k in s
        for k in ("429", "too many requests", "timeout", "timed out", "connection reset", "502", "503", "504")
    )


def _source_ids_for_kinds(kinds: tuple[str, ...]) -> List[str]:
    from services.ai_kb_monitor import AI_KB_SOURCES

    wanted = set(kinds)
    return [s["id"] for s in AI_KB_SOURCES if s.get("kind") in wanted]


def run_weekly_kb_update(*, limit_per_source: Optional[int] = None) -> Dict[str, Any]:
    """周一零点（或启动补跑）：项目跟踪 GitHub×30 + 动态前沿（论文×15 + 文章×15）。"""
    with _single_flight("weekly") as got:
        if not got:
            logger.info("weekly kb monitor 已有进程在执行，跳过重复触发")
            return {"ok": True, "skipped_duplicate": True, "ingested": 0, "errors": []}
        report = _run_weekly_kb_update_impl(limit_per_source=limit_per_source)
    _record_run("weekly", report)
    return report


def _run_weekly_kb_update_impl(*, limit_per_source: Optional[int] = None) -> Dict[str, Any]:
    from services.ai_kb_monitor import run_ai_kb_monitor

    def _env_int(name: str, default: int) -> int:
        try:
            return int(os.environ.get(name) or str(default))
        except ValueError:
            return default

    # 项目跟踪每周 30；动态前沿合计 30（论文 15 + 文章 15），均可由环境变量覆盖
    gh_n = max(1, min(_env_int("AI_KB_WEEKLY_GITHUB", 30), 80))
    paper_n = max(1, min(_env_int("AI_KB_WEEKLY_PAPERS", 15), 80))
    article_n = max(1, min(_env_int("AI_KB_WEEKLY_ARTICLES", 15), 80))
    if limit_per_source is not None:
        # 兼容旧调用：统一上限时仍按三类各自取 min
        lim = max(1, min(int(limit_per_source), 80))
        gh_n = min(gh_n, lim)
        paper_n = min(paper_n, lim)
        article_n = min(article_n, lim)

    report: Dict[str, Any] = {
        "ok": True,
        "schedule": "weekly_mon",
        "kinds": list(WEEKLY_KINDS),
        "github_limit": gh_n,
        "papers_limit": paper_n,
        "articles_limit": article_n,
        "github": {},
        "papers": {},
        "articles": {},
        "ingested": 0,
        "errors": [],
    }

    # 1) 上周活跃、stars 高的代表性项目（项目跟踪）
    try:
        gh = run_ai_kb_monitor(
            limit_per_source=gh_n,
            source_ids=["github_ai_md"],
            ignore_daily_quota=True,
            max_ingest=gh_n,
            github_window_days=7,
            github_sort="stars",
        )
        report["github"] = {
            "ok": bool(gh.get("ok")),
            "ingested": gh.get("ingested"),
            "skipped": gh.get("skipped"),
            "errors": gh.get("errors") or [],
        }
        report["ingested"] += int(gh.get("ingested") or 0)
        if gh.get("errors"):
            report["errors"].extend([str(x) for x in gh["errors"][:5]])
    except Exception as e:
        report["ok"] = False
        report["errors"].append(f"github: {e}")
        logger.exception("weekly github ingest failed")

    # 2) 上周代表性论文（动态前沿）
    paper_ids = _source_ids_for_kinds(("papers",))
    try:
        pa = run_ai_kb_monitor(
            limit_per_source=max(6, paper_n),
            source_ids=paper_ids,
            ignore_daily_quota=True,
            max_ingest=paper_n,
            pick_top_across_sources=True,
            prefer_recent_days=7,
        )
        report["papers"] = {
            "ok": bool(pa.get("ok")),
            "ingested": pa.get("ingested"),
            "skipped": pa.get("skipped"),
            "errors": pa.get("errors") or [],
            "sources": pa.get("sources") or [],
        }
        report["ingested"] += int(pa.get("ingested") or 0)
        if pa.get("errors"):
            report["errors"].extend([str(x) for x in pa["errors"][:5]])
    except Exception as e:
        report["ok"] = False
        report["errors"].append(f"papers: {e}")
        logger.exception("weekly papers ingest failed")

    # 3) 上周代表性文章（研究博客 / 中文专栏，动态前沿）
    blog_ids = _source_ids_for_kinds(("blogs",))
    try:
        bl = run_ai_kb_monitor(
            limit_per_source=max(6, article_n),
            source_ids=blog_ids,
            ignore_daily_quota=True,
            max_ingest=article_n,
            pick_top_across_sources=True,
            prefer_recent_days=7,
        )
        report["articles"] = {
            "ok": bool(bl.get("ok")),
            "ingested": bl.get("ingested"),
            "skipped": bl.get("skipped"),
            "errors": bl.get("errors") or [],
            "sources": bl.get("sources") or [],
        }
        report["ingested"] += int(bl.get("ingested") or 0)
        if bl.get("errors"):
            report["errors"].extend([str(x) for x in bl["errors"][:5]])
    except Exception as e:
        report["ok"] = False
        report["errors"].append(f"articles: {e}")
        logger.exception("weekly articles ingest failed")

    if report["errors"]:
        hard = [e for e in report["errors"] if not _is_transient_error(e)]
        report["ok"] = not hard
        report["soft_errors"] = [e for e in report["errors"] if _is_transient_error(e)]
    logger.info(
        "weekly kb monitor done github=%s papers=%s articles=%s total=%s",
        report.get("github", {}).get("ingested"),
        report.get("papers", {}).get("ingested"),
        report.get("articles", {}).get("ingested"),
        report["ingested"],
    )
    return report


def run_daily_news_refresh(*, limit: Optional[int] = None) -> Dict[str, Any]:
    """每天 01:00（或启动补跑）：刷新今日 AI 动态缓存，并尝试写入行业动态层。"""
    with _single_flight("daily_news") as got:
        if not got:
            logger.info("daily news 刷新已有进程在执行，跳过重复触发")
            return {"ok": True, "skipped_duplicate": True, "errors": []}
        report = _run_daily_news_refresh_impl(limit=limit)
    _record_run("daily_news", report)
    return report


def _run_daily_news_refresh_impl(*, limit: Optional[int] = None) -> Dict[str, Any]:
    try:
        lim = int(limit if limit is not None else (os.environ.get("AI_NEWS_DAILY_LIMIT") or "30"))
    except ValueError:
        lim = 30
    lim = max(1, min(lim, 60))
    out: Dict[str, Any] = {
        "ok": True,
        "schedule": "daily_news",
        "limit": lim,
        "cache": {},
        "ingest": {},
        "errors": [],
    }
    try:
        from tools import ai_news_daily

        data = ai_news_daily.fetch_latest(limit=lim)
        out["cache"] = {
            "ok": bool(data.get("ok")),
            "date": data.get("date"),
            "count": data.get("count"),
            "error": data.get("error") or "",
        }
        if not data.get("ok"):
            out["ok"] = False
            out["errors"].append(data.get("error") or "fetch_latest failed")
    except Exception as e:
        out["ok"] = False
        out["errors"].append(f"cache: {e}")
        logger.exception("daily news cache refresh failed")

    # 同步少量条目进 04_industry，便于「动态/检索」侧复用
    try:
        from services.ai_kb_monitor import run_ai_kb_monitor

        ingest = run_ai_kb_monitor(
            limit_per_source=min(lim, 8),
            source_ids=list(DAILY_NEWS_SOURCE_IDS),
        )
        out["ingest"] = {
            "ok": bool(ingest.get("ok")),
            "ingested": ingest.get("ingested"),
            "skipped": ingest.get("skipped"),
            "errors": ingest.get("errors") or [],
        }
        if ingest.get("errors"):
            out["errors"].extend([str(x) for x in ingest["errors"][:5]])
    except Exception as e:
        out["errors"].append(f"ingest: {e}")
        logger.exception("daily news ingest failed")

    return out


def _age_hours(at_iso: str) -> Optional[float]:
    raw = (at_iso or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_tz())
    return max(0.0, (_now() - dt).total_seconds() / 3600.0)


def _source_share_from_articles(articles: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for art in articles or []:
        src = str((art or {}).get("source") or "").strip() or "unknown"
        counts[src] = counts.get(src, 0) + 1
    total = sum(counts.values()) or 1
    share = [
        {"source": k, "count": v, "ratio": round(v / total, 4)}
        for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {"total": sum(counts.values()), "by_source": share}


def news_freshness_health(*, stale_hours: Optional[float] = None) -> Dict[str, Any]:
    """要闻/日更可观测：断更告警、失败痕迹、当日源占比。

    供 /api/kb/schedule 与运维探针使用；不依赖前端文案。
    """
    try:
        threshold = float(
            stale_hours
            if stale_hours is not None
            else (os.environ.get("AI_NEWS_STALE_HOURS") or "20")
        )
    except ValueError:
        threshold = 20.0
    threshold = max(1.0, min(threshold, 168.0))

    state = _load_state()
    daily = state.get("daily_news") if isinstance(state.get("daily_news"), dict) else {}
    weekly = state.get("weekly") if isinstance(state.get("weekly"), dict) else {}
    age_h = _age_hours(str(daily.get("at") or ""))
    alerts: List[str] = []
    if age_h is None:
        alerts.append("daily_news_never_run")
    elif age_h >= threshold:
        alerts.append("daily_news_stale")
    if daily.get("ok") is False:
        alerts.append("daily_news_last_failed")
    if daily.get("errors"):
        alerts.append("daily_news_has_errors")
    if needs_catch_up("daily_news"):
        alerts.append("daily_news_needs_catch_up")
    if needs_catch_up("weekly"):
        alerts.append("weekly_needs_catch_up")
    if weekly.get("ok") is False:
        alerts.append("weekly_last_failed")

    source_share: Dict[str, Any] = {"total": 0, "by_source": []}
    cache_date = ""
    try:
        from tools import ai_news_daily

        cache_dir = ai_news_daily._cache_dir()
        files = sorted(cache_dir.glob("????-??-??.js"))
        if files:
            latest = files[-1].stem
            text = files[-1].read_text(encoding="utf-8", errors="ignore")
            day = (
                ai_news_daily._extract_json_object(text, f"NEWS_DATA['{latest}']")
                or ai_news_daily._extract_json_object(text, "NEWS_DATA")
            )
            if isinstance(day, dict):
                cache_date = str(day.get("date") or latest or "")
                raw_items = day.get("items") or []
                arts = []
                for it in raw_items:
                    if not isinstance(it, dict):
                        continue
                    arts.append(
                        {
                            "source": (it.get("source") or "ai-news-daily").strip(),
                        }
                    )
                source_share = _source_share_from_articles(arts)
                top = (source_share.get("by_source") or [{}])[0]
                if (
                    int(source_share.get("total") or 0) >= 5
                    and float(top.get("ratio") or 0) >= 0.7
                ):
                    alerts.append("source_monopoly")
        else:
            alerts.append("source_share_unavailable")
    except Exception as e:  # noqa: BLE001
        logger.debug("news source share skipped: %s", e)
        alerts.append("source_share_unavailable")

    try:
        from tools.ai_news_today import today_cn

        today = today_cn()
    except Exception:
        today = _now().strftime("%Y-%m-%d")
    if cache_date and cache_date != today:
        alerts.append("cache_not_today")

    status = "ok"
    if any(
        a in alerts
        for a in (
            "daily_news_never_run",
            "daily_news_stale",
            "daily_news_last_failed",
            "daily_news_needs_catch_up",
        )
    ):
        status = "stale"
    elif alerts:
        status = "warn"

    return {
        "status": status,
        "stale_hours_threshold": threshold,
        "age_hours": None if age_h is None else round(age_h, 2),
        "today": today,
        "cache_date": cache_date,
        "last_run": {
            "at": daily.get("at") or "",
            "ok": daily.get("ok"),
            "date": daily.get("date") or "",
            "errors": daily.get("errors") or [],
            "ingested": daily.get("ingested"),
        },
        "source_share": source_share,
        "alerts": alerts,
        "needs_catch_up": {
            "daily_news": needs_catch_up("daily_news"),
            "weekly": needs_catch_up("weekly"),
        },
    }


def describe_schedule() -> Dict[str, Any]:
    wd, wh, wm = weekly_slot()
    dh, dm = daily_news_slot()
    days = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    state = _load_state()

    def _last(kind: str) -> Dict[str, Any]:
        row = state.get(kind) if isinstance(state.get(kind), dict) else {}
        return {
            "at": row.get("at") or "",
            "ok": row.get("ok"),
            "ingested": row.get("ingested"),
            "date": row.get("date") or "",
            "errors": row.get("errors") or [],
        }

    health = news_freshness_health()
    return {
        "enabled": schedule_enabled(),
        "tz": str(_tz()),
        "catch_up": _env_on("AI_KB_CATCHUP", "1"),
        "weekly": {
            "when": f"{days[wd]} {wh:02d}:{wm:02d}",
            "weekday": wd,
            "hour": wh,
            "minute": wm,
            "kinds": list(WEEKLY_KINDS),
            "github_per_week": int(os.environ.get("AI_KB_WEEKLY_GITHUB") or "30"),
            "papers_per_week": int(os.environ.get("AI_KB_WEEKLY_PAPERS") or "15"),
            "articles_per_week": int(os.environ.get("AI_KB_WEEKLY_ARTICLES") or "15"),
            "seconds_until": int(seconds_until_weekly()) if schedule_enabled() else None,
            "last_run": _last("weekly"),
            "needs_catch_up": needs_catch_up("weekly"),
        },
        "daily_news": {
            "when": f"每天 {dh:02d}:{dm:02d}",
            "hour": dh,
            "minute": dm,
            "seconds_until": int(seconds_until_daily_news()) if schedule_enabled() else None,
            "last_run": _last("daily_news"),
            "needs_catch_up": needs_catch_up("daily_news"),
            "freshness": health,
        },
        "freshness": health,
    }
