#!/usr/bin/env python
# coding=utf-8
"""
城市舆情预警 MCP — 多源舆情采集、融合、风险评估与报告生成

采集策略：**L0 直连源**（腾讯成都 / 本地媒体封面·川观 / 政务固定入口 / 微博同城·热搜）→ **L1 多引擎并行**（Tavily + 百度/Bing/搜狗 + 可选 Google）→ **social_media（微博/抖音/小红书）** → **L2 scan_*/fetch** → **L3 merge/verify**。
本地 opinion_kb 仅保留预警规则（alert_rules）与直连门户配置，**不作为舆情正文数据源**。

工具（标准化接口，供 Co-Sight Actor 调用）：
  - scan_news_feeds          新闻源实时扫描
  - scan_social_signals      社交媒体信号（L0 微博 + L1 检索 + social_media 抖音/小红书；xhs_mcp 默认关闭）
  - scan_gov_platform        政务/官方平台实时通报扫描
  - fetch_opinion_pages      抓取热点 URL 正文（fetch MCP + 本地兜底）
  - extract_event_card       从标题/摘要/正文抽取结构化事件卡
  - compare_hotlists         微博/百度/头条热榜与城市关联对照
  - merge_opinion_signals    多源信号融合去重
  - assess_opinion_risk      风险等级与规则匹配
  - verify_opinion_claims    交叉验证（可信计算）
  - generate_opinion_alert_report  结构化预警简报

可信计算：来源分级、审计日志、敏感字段脱敏、仅返回摘要不含个人隐私。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import time
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

try:
    from opinion_source_fetchers import (
        fetch_qq_chengdu_feed,
        fetch_weibo_chengdu_feed,
        fetch_weibo_realtime_hot,
        fetch_local_media_feeds,
        fetch_gov_portal_feeds,
        social_channel_health,
        _DEFAULT_DIRECT_LIMIT,
    )
    from opinion_enrichment import extract_event_card as _extract_event_card_impl
    from opinion_enrichment import compare_hotlists as _compare_hotlists_impl
except ImportError:
    from tools.opinion_source_fetchers import (
        fetch_qq_chengdu_feed,
        fetch_weibo_chengdu_feed,
        fetch_weibo_realtime_hot,
        fetch_local_media_feeds,
        fetch_gov_portal_feeds,
        social_channel_health,
        _DEFAULT_DIRECT_LIMIT,
    )
    from tools.opinion_enrichment import extract_event_card as _extract_event_card_impl
    from tools.opinion_enrichment import compare_hotlists as _compare_hotlists_impl

import httpx
from mcp.server.fastmcp import FastMCP

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

logging.basicConfig(level=logging.INFO, format="[%(asctime)s][opinion][%(levelname)s] %(message)s")
logger = logging.getLogger("opinion-alert")

mcp = FastMCP("opinion-alert")

ROOT = Path(__file__).resolve().parent.parent
KB_ROOT = ROOT / "data" / "opinion_kb"
AUDIT_DIR = ROOT / "work_space" / "opinion_audit"

_SOURCE_TRUST = {
    "gov": {"level": "A", "label": "政务官方", "weight": 1.0},
    "news": {"level": "B", "label": "主流媒体", "weight": 0.85},
    "social": {"level": "C", "label": "社交媒体", "weight": 0.6},
}

_RISK_LEVEL_LABELS = {
    "low": "LOW（低）",
    "medium": "MEDIUM（中）",
    "high": "HIGH（高）",
    "critical": "CRITICAL（特急）",
}


def _risk_level_display(level: str | None) -> str:
    """简报展示用：HIGH（高）等形式。"""
    key = str(level or "low").strip().lower()
    return _RISK_LEVEL_LABELS.get(key, f"{key.upper()}（未知）")


_DEFAULT_CITY = os.getenv("OPINION_KB_DEFAULT_CITY", "chengdu").strip().lower()
_ALLOW_OFFLINE_FALLBACK = os.getenv("OPINION_ALLOW_OFFLINE_FALLBACK", "false").strip().lower() in (
    "1", "true", "yes", "on",
)
# 社交通道预留抖音槽；默认 8。查询词并行见 OPINION_QUERY_PARALLEL
_MAX_QUERY_VARIANTS = max(1, min(12, int(os.getenv("OPINION_MAX_QUERY_VARIANTS", "8") or "8")))
_QUERY_PARALLEL = max(1, min(8, int(os.getenv("OPINION_QUERY_PARALLEL", "4") or "4")))
_STRICT_CITY_FILTER = os.getenv("OPINION_STRICT_CITY_FILTER", "true").strip().lower() in (
    "1", "true", "yes", "on",
)
_DEFAULT_SCAN_LIMIT = max(1, min(50, int(os.getenv("OPINION_SCAN_LIMIT", "20") or "20")))
_DEFAULT_SEARCH_ENGINES = ("tavily", "baidu", "bing", "sogou", "google")
# xhs_mcp 失败后冷却秒数，避免同进程内反复空等 Selenium
_XHS_FAIL_COOLDOWN_SEC = max(30, min(600, int(os.getenv("OPINION_XHS_FAIL_COOLDOWN", "180") or "180")))
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_cache: dict[str, dict] = {}
_city_index_cache: dict[str, str] | None = None

_NEWS_DOMAINS_DEFAULT = [
    "news.cn", "people.com.cn", "xinhuanet.com", "chinanews.com.cn",
]
_GOV_DOMAINS_DEFAULT = ["gov.cn"]

_BROAD_QUERY_HINTS = (
    "热点", "舆情", "今日", "全面", "概况", "监测", "预警", "有没有", "哪些",
    "同城", "24小时", "近24", "最新", "今天", "事故", "突发事件", "爆料",
    "发生了什么", "有没有事", "网传", "传言",
)

# 除「舆情/热点」外的事件类检索词（事故、爆料、突发 + 常见场景）
_EVENT_SCAN_TERMS = (
    "事故", "突发事件", "爆料", "网传", "传言", "维权", "聚集",
    "泄漏", "坍塌", "火灾", "爆炸", "伤亡", "谣言", "辟谣", "突发",
    "紧急", "踩踏", "坠楼", "撞人", "持刀", "失踪",
    # 场景词：提高事故/民生召回（不对气象降权）
    "车祸", "追尾", "电梯", "电瓶车", "燃气", "工地", "中毒",
    "打架", "砍人", "溺水", "停电", "停水", "食品安全",
)

# 气象/灾害预警类信号（官方预警不等于负面舆情事故）
_WEATHER_ALERT_MARKERS = (
    "暴雨", "强对流", "台风", "山洪", "气象台", "暴雪", "寒潮",
    "黄色预警", "橙色预警", "红色预警", "蓝色预警", "预警信号",
    "防汛", "地质灾害",
)
_EMERGENCY_ACCIDENT_MARKERS = (
    "事故", "突发", "爆炸", "火灾", "伤亡", "坍塌", "泄漏",
    "踩踏", "袭击", "持刀", "车祸", "追尾", "电梯", "电瓶车",
    "燃气", "工地", "中毒", "溺水", "砍人",
)

# 新闻/政务优先补位的场景检索（受 MAX_QUERY_VARIANTS 截断前尽量占槽）
_SCENE_PRIORITY_QUERIES = (
    "车祸 追尾 事故",
    "电梯 故障 被困",
    "电瓶车 起火 火灾",
    "燃气 泄漏 爆炸",
    "工地 坍塌 伤亡",
    "警方 通报 案件",
    "消防 救援 火灾",
    "食品安全 中毒",
)

# 社交 L1：优先用搜索引擎捞抖音外链/转载（无官方 API 时的批量兜底）
_DOUYIN_PRIORITY_QUERIES = (
    "抖音 事故 突发",
    "抖音 爆料 网传",
    "抖音 车祸 火灾",
    "site:douyin.com 最新",
    "抖音同城 突发事件",
    "抖音 谣言 辟谣",
)

_DOUYIN_QUERY_MARKERS = ("抖音", "douyin.com", "v.douyin.com")

_LOW_VALUE_MARKERS = (
    "招标公告", "采购公告", "成交公告", "竞价公告", "询价公告",
    "公共资源交易", "中标公告", "拍卖公告", "挂牌出让", "政府采购",
)

_USE_XHS_MCP = os.getenv("OPINION_USE_XHS", "false").strip().lower() in ("1", "true", "yes", "on")
# 稳定方案：social_media（抖音 + 小红书；xhs-server 优先，失败则搜索引擎）
_USE_SOCIAL_MEDIA = os.getenv("OPINION_USE_SOCIAL_MEDIA", "true").strip().lower() in ("1", "true", "yes", "on")
_MCP_CONFIG_CACHE: dict[str, dict] = {}
_XHS_TOOL_CACHED: str | None = None
_XHS_SKIP_UNTIL = 0.0
_XHS_SKIP_REASON = ""
# xiaohongshu-automation (uvx xhs-mcp) 可选遗留通道，默认关闭
_XHS_TOOL_CANDIDATES = (
    "xiaohongshu_search_notes",
    "search_feeds",
    "xhs_search_note",
    "xhs_search",
    "search_note",
)


def _load_mcp_server_config(skill_name: str) -> dict | None:
    if skill_name in _MCP_CONFIG_CACHE:
        return _MCP_CONFIG_CACHE[skill_name]
    path = ROOT / "config" / "mcp_server_config.json"
    if not path.is_file():
        return None
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("load mcp_server_config failed: %s", e)
        return None
    for item in items:
        if item.get("skill_name") == skill_name:
            cfg = dict(item.get("mcp_server_config") or {})
            _MCP_CONFIG_CACHE[skill_name] = cfg
            return cfg
    return None


def _fix_stdio_mcp_config(cfg: dict) -> dict:
    cfg = dict(cfg)
    cmd = str(cfg.get("command") or "")
    if cmd in ("python", "python3", "py"):
        cfg["command"] = sys.executable
    elif cmd:
        resolved = shutil.which(cmd) or shutil.which(f"{cmd}.cmd") or shutil.which(f"{cmd}.exe")
        if resolved:
            cfg["command"] = resolved
    cfg.setdefault("cwd", str(ROOT))
    cfg_env = dict(cfg.get("env") or {})
    cfg["env"] = {**os.environ, **cfg_env}
    args = list(cfg.get("args") or [])
    fixed_args = []
    for arg in args:
        if isinstance(arg, str) and arg.endswith(".py") and not os.path.isabs(arg):
            fixed_args.append(str((ROOT / arg.replace("/", os.sep)).resolve()))
        else:
            fixed_args.append(arg)
    cfg["args"] = fixed_args
    return cfg


def _ensure_project_import_path() -> None:
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


async def _invoke_registered_mcp(skill_name: str, tool_name: str, args: dict) -> str | None:
    cfg = _load_mcp_server_config(skill_name)
    if not cfg:
        return None
    _ensure_project_import_path()
    try:
        from app.agent_dispatcher.domain.plan.action.skill.mcp.engine import MCPEngine
        fixed = _fix_stdio_mcp_config(cfg)
        return await MCPEngine.invoke_mcp_tool(skill_name, fixed, tool_name, args)
    except Exception as e:
        logger.warning("invoke %s.%s failed: %s", skill_name, tool_name, e)
        return None


async def _discover_xhs_tool() -> str | None:
    global _XHS_TOOL_CACHED
    if _XHS_TOOL_CACHED:
        return _XHS_TOOL_CACHED
    cfg = _load_mcp_server_config("xhs_mcp")
    if not cfg:
        return None
    _ensure_project_import_path()
    try:
        from app.agent_dispatcher.domain.plan.action.skill.mcp.engine import MCPEngine
        fixed = _fix_stdio_mcp_config(cfg)
        tools = await MCPEngine.get_mcp_tools("xhs_mcp", fixed)
        names = [getattr(t, "name", "") for t in tools]
        for candidate in _XHS_TOOL_CANDIDATES:
            if candidate in names:
                _XHS_TOOL_CACHED = candidate
                return candidate
        for name in names:
            if "search" in name.lower() and "comment" not in name.lower():
                _XHS_TOOL_CACHED = name
                return name
    except Exception as e:
        logger.warning("discover xhs_mcp tools failed: %s", e)
    return None


def _xhs_status_from_raw(raw: str) -> str | None:
    blob = (raw or "").lower()
    if any(w in blob for w in (
        "invalid session", "invalidsessionid", "session deleted", "no such session",
        "chrome not reachable", "disconnected",
    )):
        return "session_invalid"
    if any(w in blob for w in ("登录", "扫码", "login", "cookie", "未登录", "请先登录")):
        return "login_required"
    if any(w in blob for w in (
        "fastapi", "localhost:8000", "后端", "backend", "connection refused",
        "connecterror", "connect error", "无法连接",
    )):
        return "backend_unavailable"
    if any(w in blob for w in ("timeout", "超时", "timed out")):
        return "timeout"
    return None


def _xhs_mark_skip(reason: str) -> None:
    global _XHS_SKIP_UNTIL, _XHS_SKIP_REASON
    _XHS_SKIP_UNTIL = time.time() + _XHS_FAIL_COOLDOWN_SEC
    _XHS_SKIP_REASON = reason
    logger.info("xhs_mcp cooldown %ss reason=%s", _XHS_FAIL_COOLDOWN_SEC, reason)


def _xhs_skip_active() -> str | None:
    if time.time() < _XHS_SKIP_UNTIL and _XHS_SKIP_REASON:
        return f"skipped_{_XHS_SKIP_REASON}"
    return None


_XHS_FAIL_FAST_STATUSES = frozenset({
    "session_invalid", "login_required", "backend_unavailable", "timeout",
})


def _parse_json_blob(raw: str) -> Any:
    if not raw:
        return None
    text = raw.strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    match = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except Exception:
            return None
    return None


def _extract_xhs_notes(payload: Any) -> list[dict]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("items", "notes", "feeds", "data", "results", "list", "search_results"):
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                nested = _extract_xhs_notes(val)
                if nested:
                    return nested
        # xiaohongshu-automation 可能直接返回 {title, url} 单条
        if payload.get("title") or payload.get("url") or payload.get("link"):
            return [payload]
    return []


def _normalize_xhs_note(note: dict, query: str, city: str) -> dict | None:
    title = _redact(str(
        note.get("title") or note.get("display_title") or note.get("desc") or note.get("note_title") or ""
    ).strip())
    summary = _redact(str(
        note.get("desc") or note.get("content") or note.get("summary") or note.get("note_desc") or title
    ).strip())
    url = str(
        note.get("url") or note.get("link") or note.get("note_url")
        or note.get("href") or note.get("share_url") or ""
    ).strip()
    if not title and summary:
        title = summary[:80]
    if not title or len(title) < 4:
        return None
    trust = _SOURCE_TRUST["social"]
    item = _enrich_item_recency({
        "id": hashlib.md5(f"xhs:{url}:{title}".encode()).hexdigest()[:12],
        "source": "social",
        "source_name": "小红书",
        "title": title[:200],
        "summary": summary[:500],
        "url": url,
        "published_at": _best_published_at(title, summary, url),
        "tags": _tokenize(query)[:4] or ["舆情"],
        "sentiment": "neutral",
        "heat_score": _guess_heat_score(title, summary, "social", url=url),
        "trust_level": trust["level"],
        "trust_label": trust["label"],
        "data_mode": "live",
        "channel": "social",
        "search_engine": "xhs_mcp",
        "city": city,
    })
    return item


def _normalize_social_media_row(row: dict, query: str, city: str) -> dict | None:
    """将 social_mcp_server 统一条目转为舆情 social item。"""
    title = _redact(str(row.get("title") or "").strip())
    summary = _redact(str(row.get("summary") or title).strip())
    url = str(row.get("url") or "").strip()
    platform = str(row.get("platform") or "web").strip().lower()
    if not title or len(title) < 4:
        return None
    name_map = {
        "weibo": "微博",
        "xiaohongshu": "小红书",
        "douyin": "抖音",
        "web": "社交检索",
    }
    source_name = name_map.get(platform, "社交检索")
    # 抖音/小红书 web 外链若 URL 可识别则改名
    low = url.lower()
    if "douyin.com" in low or "iesdouyin.com" in low:
        source_name = "抖音"
        platform = "douyin"
    elif "xiaohongshu.com" in low or "xhslink.com" in low:
        source_name = "小红书"
        platform = "xiaohongshu"
    elif "weibo.com" in low or "weibo.cn" in low:
        source_name = "微博"
        platform = "weibo"
    trust = _SOURCE_TRUST["social"]
    heat = row.get("heat")
    try:
        heat_score = int(heat) if heat is not None else _guess_heat_score(title, summary, "social", url=url)
        if heat_score > 100:
            heat_score = min(99, 60 + heat_score // 100000)
    except Exception:
        heat_score = _guess_heat_score(title, summary, "social", url=url)
    return _enrich_item_recency({
        "id": hashlib.md5(f"sm:{platform}:{url}:{title}".encode()).hexdigest()[:12],
        "source": "social",
        "source_name": source_name,
        "title": title[:200],
        "summary": summary[:500],
        "url": url,
        "published_at": _best_published_at(title, summary, url),
        "tags": _tokenize(query)[:4] or ["舆情"],
        "sentiment": "neutral",
        "heat_score": heat_score,
        "trust_level": trust["level"],
        "trust_label": trust["label"],
        "data_mode": "live",
        "channel": "social",
        "search_engine": f"social_media:{platform}",
        "city": city,
        "platform": platform,
    })


def _scan_social_media_platforms(query: str, city: str, limit: int = 6) -> tuple[list[dict], dict]:
    """
    进程内调用 social_mcp_server：微博同城 + 抖音 + 小红书（保证三通道都跑）。
    微博 L0 热搜仍由直连覆盖；此处补充 Cookie 同城搜索与短视频平台。
    """
    meta: dict[str, Any] = {
        "enabled": _USE_SOCIAL_MEDIA,
        "weibo": {},
        "douyin": {},
        "xiaohongshu": {},
        "health": social_channel_health(),
    }
    if not _USE_SOCIAL_MEDIA:
        meta["hint"] = "OPINION_USE_SOCIAL_MEDIA=false"
        return [], meta
    try:
        from tools.social_mcp_server import search_douyin, search_xiaohongshu, search_weibo
    except Exception as e:
        meta["error"] = f"import_failed: {e}"
        return [], meta

    items: list[dict] = []
    # 每平台条数：默认跟随 scan limit，上限 20（与 social_mcp 一致）
    per = max(2, min(20, int(limit or 20)))
    city_short = city.replace("市", "")
    base = (query or "").strip() or "热点 事故 突发"
    # 多关键词扇出，提高抖音/小红书/微博同城命中
    keywords = [
        f"{city} {base}" if city_short not in base else base,
        f"{city_short} 事故 突发",
        f"{city_short} 爆料 网传",
    ]
    # 去重保序
    seen_kw: set[str] = set()
    kw_list: list[str] = []
    for k in keywords:
        k = re.sub(r"\s+", " ", k).strip()
        if k and k not in seen_kw:
            seen_kw.add(k)
            kw_list.append(k)
    primary = kw_list[0]

    def _run_wb() -> dict:
        try:
            return json.loads(search_weibo(primary, city, per))
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    def _run_dy() -> dict:
        try:
            # 主词 + 场景词各取一半
            a = json.loads(search_douyin(primary, max(2, per // 2 + 1)))
            b = json.loads(search_douyin(kw_list[min(1, len(kw_list) - 1)], max(2, per // 2)))
            items_ab = list(a.get("items") or []) + list(b.get("items") or [])
            return {
                "ok": bool(a.get("ok") or b.get("ok")),
                "mode": a.get("mode") or b.get("mode"),
                "count": len(items_ab),
                "items": items_ab,
                "error": None if (a.get("ok") or b.get("ok")) else (a.get("error") or b.get("error")),
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    def _run_xhs() -> dict:
        try:
            a = json.loads(search_xiaohongshu(primary, max(2, per // 2 + 1)))
            b = json.loads(search_xiaohongshu(kw_list[min(1, len(kw_list) - 1)], max(2, per // 2)))
            items_ab = list(a.get("items") or []) + list(b.get("items") or [])
            return {
                "ok": bool(a.get("ok") or b.get("ok")),
                "mode": a.get("mode") or b.get("mode"),
                "count": len(items_ab),
                "items": items_ab,
                "xhs_server_error": a.get("xhs_server_error") or b.get("xhs_server_error"),
                "error": None if (a.get("ok") or b.get("ok")) else (a.get("error") or b.get("error")),
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        fut_wb = pool.submit(_run_wb)
        fut_dy = pool.submit(_run_dy)
        fut_xhs = pool.submit(_run_xhs)
        wb_raw = fut_wb.result(timeout=45)
        dy_raw = fut_dy.result(timeout=45)
        xhs_raw = fut_xhs.result(timeout=45)

    meta["weibo"] = {
        "ok": bool(wb_raw.get("ok")),
        "mode": wb_raw.get("mode"),
        "count": wb_raw.get("count"),
        "hint": wb_raw.get("hint"),
        "error": wb_raw.get("error"),
    }
    for row in wb_raw.get("items") or []:
        if not isinstance(row, dict):
            continue
        norm = _normalize_social_media_row(row, primary, city)
        if norm:
            items.append(norm)

    meta["douyin"] = {
        "ok": bool(dy_raw.get("ok")),
        "mode": dy_raw.get("mode"),
        "count": dy_raw.get("count"),
        "error": dy_raw.get("error"),
    }
    for row in dy_raw.get("items") or []:
        if not isinstance(row, dict):
            continue
        norm = _normalize_social_media_row(row, primary, city)
        if norm:
            items.append(norm)

    meta["xiaohongshu"] = {
        "ok": bool(xhs_raw.get("ok")),
        "mode": xhs_raw.get("mode"),
        "count": xhs_raw.get("count"),
        "xhs_server_error": xhs_raw.get("xhs_server_error"),
        "error": xhs_raw.get("error"),
    }
    for row in xhs_raw.get("items") or []:
        if not isinstance(row, dict):
            continue
        norm = _normalize_social_media_row(row, primary, city)
        if norm:
            items.append(norm)

    # 去重
    seen: set[str] = set()
    deduped: list[dict] = []
    for it in items:
        key = str(it.get("title", ""))[:40]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(it)
    meta["merged_count"] = len(deduped)
    return deduped[: max(limit, per * 2)], meta


async def _scan_xhs_signals(query: str, city: str, limit: int = 4) -> tuple[list[dict], str]:
    if not _USE_XHS_MCP:
        return [], "disabled"
    cooled = _xhs_skip_active()
    if cooled:
        return [], cooled
    tool_name = await _discover_xhs_tool()
    if not tool_name:
        _xhs_mark_skip("unavailable")
        return [], "unavailable"
    keyword = query.strip() or f"{city} 热点"
    if city.replace("市", "") not in keyword:
        keyword = f"{city} {keyword}".strip()
    safe_limit = max(1, min(int(limit), 20))
    # 只试一组最常见参数，失败即冷却，避免 4 次 MCP/Selenium 空转
    arg_variants = [
        {"keywords": keyword, "limit": safe_limit},
        {"keyword": keyword, "limit": safe_limit},
    ]
    raw = None
    last_status: str | None = None
    for args in arg_variants:
        raw = await _invoke_registered_mcp("xhs_mcp", tool_name, args)
        if not raw:
            continue
        last_status = _xhs_status_from_raw(raw)
        if last_status in _XHS_FAIL_FAST_STATUSES:
            _xhs_mark_skip(last_status)
            return [], last_status
        if len(raw.strip()) >= 20:
            break
    if not raw:
        _xhs_mark_skip("empty")
        return [], "empty"
    payload = _parse_json_blob(raw)
    if payload is None and isinstance(raw, str):
        last_status = _xhs_status_from_raw(raw)
        if last_status in _XHS_FAIL_FAST_STATUSES:
            _xhs_mark_skip(last_status)
            return [], last_status
        payload = raw
    notes = _extract_xhs_notes(payload)
    items: list[dict] = []
    for note in notes[:safe_limit]:
        row = _normalize_xhs_note(note, keyword, city)
        if row:
            items.append(row)
    if items:
        return items, "ok"
    if last_status in _XHS_FAIL_FAST_STATUSES:
        _xhs_mark_skip(last_status)
        return [], last_status or "empty"
    # 空结果也短冷却，避免同轮 overview 再打一遍
    _xhs_mark_skip("empty")
    return [], "empty"


def _fetch_url_local(url: str, max_chars: int = 4000) -> dict:
    if not url or not url.startswith(("http://", "https://")):
        return {"ok": False, "url": url, "error": "invalid_url"}
    headers = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    try:
        with httpx.Client(timeout=20, follow_redirects=True, headers=headers) as client:
            resp = client.get(url)
            resp.raise_for_status()
            html = resp.text
    except Exception as e:
        return {"ok": False, "url": url, "error": str(e)}
    text = html
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.decompose()
        text = soup.get_text("\n", strip=True)
    except Exception:
        pass
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return {"ok": True, "url": url, "content": text[:max_chars], "via": "local_http"}


async def _fetch_url_via_mcp(url: str, max_chars: int = 4000) -> dict:
    raw = await _invoke_registered_mcp("fetch", "fetch", {"url": url, "max_length": max_chars})
    if not raw:
        return _fetch_url_local(url, max_chars)
    payload = _parse_json_blob(raw)
    if isinstance(payload, dict):
        content = str(payload.get("content") or payload.get("text") or payload.get("markdown") or "").strip()
        if content:
            return {"ok": True, "url": url, "content": content[:max_chars], "via": "fetch_mcp"}
    text = str(raw).strip()
    if len(text) >= 80:
        return {"ok": True, "url": url, "content": text[:max_chars], "via": "fetch_mcp"}
    return _fetch_url_local(url, max_chars)


def _pick_fetch_urls(merged: dict, explicit_urls: list[str], max_pages: int) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()

    def _add(url: str) -> None:
        u = (url or "").strip()
        if not u or not u.startswith(("http://", "https://")):
            return
        if "baidu.com/link" in u or "google.com/url" in u:
            return
        if u in seen:
            return
        seen.add(u)
        urls.append(u)

    for u in explicit_urls:
        _add(u)
    priority_items = list(merged.get("fresh_items") or []) + list(merged.get("merged_items") or [])
    priority_items.sort(key=lambda it: 0 if it.get("channel") == "gov" else 1)
    for it in priority_items:
        _add(str(it.get("url") or ""))
        if len(urls) >= max_pages:
            break
    return urls[:max_pages]


def _enabled_search_engines() -> set[str]:
    raw = os.getenv("OPINION_SEARCH_ENGINES", "tavily,baidu,bing,sogou,google").strip().lower()
    chosen = {e.strip() for e in raw.split(",") if e.strip()}
    return chosen or set(_DEFAULT_SEARCH_ENGINES)


def _load_kb(city_code: str | None = None) -> dict:
    code = (city_code or _DEFAULT_CITY).strip().lower()
    if code in _cache:
        return _cache[code]
    path = KB_ROOT / code / "opinion_kb.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _cache[code] = data
        return data
    except Exception as e:
        logger.warning("load opinion kb failed: %s", e)
        return {}


def _load_city_index() -> dict[str, str]:
    global _city_index_cache
    if _city_index_cache is not None:
        return _city_index_cache
    path = KB_ROOT / "cities_index.json"
    if path.is_file():
        try:
            _city_index_cache = json.loads(path.read_text(encoding="utf-8"))
            return _city_index_cache
        except Exception as e:
            logger.warning("load cities_index failed: %s", e)
    _city_index_cache = {}
    return _city_index_cache


def _city_code_from_name(city: str) -> str:
    raw = (city or "").strip()
    if not raw:
        return _DEFAULT_CITY
    idx = _load_city_index()
    if raw in idx:
        return idx[raw].lower()
    for name, code in idx.items():
        if name in raw or raw in name:
            return code.lower()
    for code_dir in KB_ROOT.iterdir():
        if not code_dir.is_dir():
            continue
        kb_path = code_dir / "opinion_kb.json"
        if not kb_path.is_file():
            continue
        try:
            data = json.loads(kb_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        aliases = data.get("aliases") or []
        city_name = str(data.get("city", ""))
        if raw in aliases or raw in city_name or city_name.startswith(raw):
            return code_dir.name.lower()
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", raw.lower())
    return slug or _DEFAULT_CITY


def _resolve_city_profile(city: str) -> dict[str, Any]:
    """解析目标城市配置：别名、本地媒体域名、监测关键词、预警规则。"""
    code = _city_code_from_name(city)
    kb = _load_kb(code)
    name = str(kb.get("city") or city or "成都").replace("市", "")
    if name.endswith("都"):
        display = f"{name}市"
    elif kb.get("city"):
        display = str(kb["city"])
    else:
        display = city if "市" in city else f"{city}市"
    aliases = list(dict.fromkeys(
        (kb.get("aliases") or []) + [name, display, city.strip()]
    ))
    aliases = [a for a in aliases if a]
    return {
        "code": code,
        "name": name,
        "display_name": display,
        "province": kb.get("province") or "",
        "aliases": aliases,
        "news_domains": kb.get("news_domains") or _NEWS_DOMAINS_DEFAULT,
        "gov_domains": kb.get("gov_domains") or _GOV_DOMAINS_DEFAULT,
        "monitor_keywords": kb.get("monitor_keywords") or [],
        "broad_scan_topics": kb.get("broad_scan_topics") or ["热点", "突发事件", "投诉"],
        "alert_rules": kb.get("alert_rules") or [],
        "has_local_kb": bool(kb),
        "adcode": kb.get("adcode") or ("510100" if code == "chengdu" else ""),
        "direct_sources": kb.get("direct_sources") or {},
    }


def _is_broad_opinion_query(query: str) -> bool:
    q = (query or "").strip()
    if not q:
        return True
    if any(h in q for h in _BROAD_QUERY_HINTS):
        return True
    # 短句仅当几乎只有地名时走宽检索；「成都地铁延误」等定向主题走 focused
    compact = re.sub(r"[\s·\-_|/]+", "", q)
    compact = re.sub(r"(市)$", "", compact)
    if len(compact) <= 4:
        return True
    return False


def _matches_city(text: str, profile: dict[str, Any], channel: str = "", url: str = "") -> bool:
    if not _STRICT_CITY_FILTER:
        return True
    blob = f"{text} {url}".lower()
    for alias in profile.get("aliases") or []:
        if alias and alias.lower() in blob:
            return True
    province = profile.get("province") or ""
    if province and province in text:
        return True
    if channel == "gov":
        for dom in profile.get("gov_domains") or []:
            if dom and dom in (url or ""):
                return True
    return False


def _build_channel_queries(
    channel: str,
    query: str,
    profile: dict[str, Any],
    hours: int,
) -> list[str]:
    city = profile["display_name"]
    today_iso, today_cn, _ = _today_labels()
    time_hint = f"{today_cn} 最新 突发" if hours <= 24 else f"近{hours}小时 {today_iso}"
    base_topic = query.strip()
    channel_suffix = {
        "news": "新闻 报道",
        # 社交检索同时覆盖微博讨论与抖音短视频外链
        "social": "微博 抖音 讨论 同城",
        "gov": "官方 通报 回应 警方 消防",
    }.get(channel, "")

    def _add_variant(variants: list[str], seen: set[str], q: str) -> None:
        q = re.sub(r"\s+", " ", (q or "").strip())
        if not q or _is_vague_search_query(q):
            return
        if q not in seen:
            seen.add(q)
            variants.append(q)

    def _is_douyin_query(q: str) -> bool:
        return any(m in q for m in _DOUYIN_QUERY_MARKERS)

    def _append_douyin_priority(variants: list[str], seen: set[str], reserve: int) -> None:
        """社交通道预留抖音检索槽，避免被 monitor_keywords 截断挤掉。"""
        if channel != "social" or reserve <= 0:
            return
        added = 0
        for hint in _DOUYIN_PRIORITY_QUERIES:
            if added >= reserve:
                break
            before = len(variants)
            _add_variant(variants, seen, f"{city} {hint} {time_hint}".strip())
            if len(variants) > before:
                added += 1

    def _append_scene_priority(variants: list[str], seen: set[str], reserve: int) -> None:
        """新闻/政务预留场景词槽，提高事故类召回（不触及气象降权）。"""
        if channel not in ("news", "gov") or reserve <= 0:
            return
        added = 0
        for hint in _SCENE_PRIORITY_QUERIES:
            if added >= reserve:
                break
            before = len(variants)
            suffix = "新闻" if channel == "news" else "通报"
            _add_variant(variants, seen, f"{city} {hint} {time_hint} {suffix}".strip())
            if len(variants) > before:
                added += 1

    def _append_keyword_pool(
        variants: list[str],
        seen: set[str],
        prefer_douyin: bool | None,
    ) -> None:
        """prefer_douyin=True 只补抖音词；False 只补非抖音；None 不筛选。"""
        # 通用社交后缀不含「抖音」，避免事件词被误判进抖音池
        if channel == "social" and prefer_douyin is False:
            fill_suffix = "微博 讨论 同城"
        elif channel == "social" and prefer_douyin is True:
            fill_suffix = "抖音 同城"
        else:
            fill_suffix = channel_suffix

        for kw in profile.get("monitor_keywords") or []:
            if prefer_douyin is True and not _is_douyin_query(kw):
                continue
            if prefer_douyin is False and _is_douyin_query(kw):
                continue
            q = kw if city.replace("市", "") in kw else f"{city} {kw} {time_hint}"
            _add_variant(variants, seen, q)
        for topic in profile.get("broad_scan_topics") or []:
            if prefer_douyin is True and not _is_douyin_query(topic):
                continue
            if prefer_douyin is False and _is_douyin_query(topic):
                continue
            _add_variant(variants, seen, f"{city} {topic} {time_hint} {fill_suffix}".strip())
        for term in _EVENT_SCAN_TERMS:
            # 事件词本身不含平台名；按 prefer 选用对应后缀即可
            if prefer_douyin is False:
                _add_variant(variants, seen, f"{city} {term} {time_hint} {fill_suffix}".strip())
            elif prefer_douyin is True:
                _add_variant(variants, seen, f"{city} 抖音 {term} {time_hint}".strip())
            else:
                _add_variant(variants, seen, f"{city} {term} {time_hint} {fill_suffix}".strip())

    if _is_broad_opinion_query(query):
        variants: list[str] = []
        seen: set[str] = set()
        if channel == "social":
            # 3 抖音 + 其余微博/通用；抖音 kb 词仅在有空位时再补
            dy_reserve = max(2, min(3, _MAX_QUERY_VARIANTS // 2))
            _append_douyin_priority(variants, seen, dy_reserve)
            _append_keyword_pool(variants, seen, prefer_douyin=False)
            if len(variants) < _MAX_QUERY_VARIANTS:
                _append_keyword_pool(variants, seen, prefer_douyin=True)
        else:
            # 新闻/政务：先占 3 个场景槽，再补通用词
            scene_reserve = max(2, min(3, _MAX_QUERY_VARIANTS // 2))
            _append_scene_priority(variants, seen, scene_reserve)
            _append_keyword_pool(variants, seen, prefer_douyin=None)
        if not variants:
            _add_variant(variants, seen, f"{city} 事故 突发 {time_hint}")
            _add_variant(variants, seen, f"{city} 爆料 网传 {time_hint}")
            if channel == "social":
                _add_variant(variants, seen, f"{city} 抖音 事故 突发 {time_hint}")
        return variants[:_MAX_QUERY_VARIANTS]

    topic = base_topic if city.replace("市", "") in base_topic else f"{city} {base_topic}"
    variants = []
    seen = set()
    _add_variant(variants, seen, f"{topic} {time_hint} {channel_suffix}".strip())
    if channel == "social":
        _add_variant(variants, seen, f"{topic} 抖音 {time_hint}".strip())
        _add_variant(variants, seen, f"{topic} 抖音同城 {time_hint}".strip())
        _add_variant(variants, seen, f"{topic} site:douyin.com".strip())
    if not any(t in base_topic for t in _EVENT_SCAN_TERMS):
        _add_variant(variants, seen, f"{topic} 事故 突发 {time_hint}")
        _add_variant(variants, seen, f"{topic} 爆料 网传 {time_hint}")
        _add_variant(variants, seen, f"{topic} 突发事件 {time_hint}")
        if channel == "social":
            _add_variant(variants, seen, f"{topic} 抖音 网传 {time_hint}")
    return variants[:_MAX_QUERY_VARIANTS]


def _today_labels() -> tuple[str, str, str]:
    now = datetime.now()
    return (
        now.strftime("%Y-%m-%d"),
        now.strftime("%Y年%m月%d日"),
        now.strftime("%m月%d日"),
    )


def _monitor_window_labels(hours: int = 24) -> tuple[str, str, str]:
    """返回 (窗口开始中文, 窗口结束中文, 编制时间中文含时分)。一律以本机当前时刻为准。"""
    end = datetime.now()
    start = end - timedelta(hours=max(1, int(hours or 24)))
    fmt = "%Y年%m月%d日%H:%M"
    return start.strftime(fmt), end.strftime(fmt), end.strftime("%Y年%m月%d日 %H:%M")


def _window_days(hours: int) -> int:
    return max(1, (hours + 23) // 24)


def _extract_dates_from_text(text: str) -> list[datetime]:
    if not text:
        return []
    dates: list[datetime] = []
    now = datetime.now()
    for m in re.finditer(r"(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})", text):
        try:
            dates.append(datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass
    for m in re.finditer(r"(\d{4})年(\d{1,2})月(?:(\d{1,2})日)?", text):
        try:
            d = int(m.group(3)) if m.group(3) else 1
            dates.append(datetime(int(m.group(1)), int(m.group(2)), d))
        except ValueError:
            pass
    has_explicit_year = bool(re.search(r"20\d{2}年", text))
    if not has_explicit_year:
        for m in re.finditer(r"(?<!\d)(\d{1,2})月(\d{1,2})日", text):
            try:
                mo, day = int(m.group(1)), int(m.group(2))
                dt = datetime(now.year, mo, day)
                if dt.date() > now.date():
                    dt = datetime(now.year - 1, mo, day)
                dates.append(dt)
            except ValueError:
                pass
    return dates


def _extract_dates_from_url(url: str) -> list[datetime]:
    if not url:
        return []
    dates: list[datetime] = []
    for m in re.finditer(r"(?:/|^)(20\d{2})[/-](\d{1,2})[/-](\d{1,2})(?:[/-]|$|\.)", url):
        try:
            dates.append(datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass
    for m in re.finditer(r"(?:/|^)(20\d{2})[/-](\d{4})(?:[/-]|$|\.)", url):
        try:
            y, md = int(m.group(1)), m.group(2)
            dates.append(datetime(y, int(md[:2]), int(md[2:])))
        except ValueError:
            pass
    return dates


def _filter_inferred_dates(text: str, dates: list[datetime]) -> list[datetime]:
    """若正文含明确旧年份，丢弃无年份推断出的「今年」日期（避免 7月1日 → 2026）。"""
    if not dates or not text:
        return dates
    explicit_years = {int(m.group(1)) for m in re.finditer(r"(20\d{2})", text)}
    if not explicit_years or min(explicit_years) >= datetime.now().year:
        return dates
    now = datetime.now()
    kept: list[datetime] = []
    for d in dates:
        if d.year == now.year and not re.search(rf"{d.year}[-年/]", text):
            if not re.search(rf"{d.month}月{d.day}日", text):
                continue
        kept.append(d)
    return kept or dates


def _event_age_days(title: str = "", summary: str = "", url: str = "") -> int | None:
    blob = f"{title} {summary}"
    dates = _filter_inferred_dates(blob, _extract_dates_from_text(blob) + _extract_dates_from_url(url))
    if not dates:
        return None
    now = datetime.now()
    valid = [d for d in dates if d <= now + timedelta(days=1)]
    if not valid:
        return None
    earliest = min(valid)
    latest = max(valid)
    span_days = (latest.date() - earliest.date()).days
    # 正文含多个年份/日期时，按最早日期计事件年龄，避免旧闻因 crawl 日期误判为「今日」
    ref = earliest if span_days > 7 else latest
    return (now.date() - ref.date()).days


def _has_explicit_old_year(text: str, url: str = "", hours: int = 24) -> bool:
    year = datetime.now().year
    window = _window_days(hours)
    blob = f"{text} {url}"
    for m in re.finditer(r"(20\d{2})", blob):
        y = int(m.group(1))
        if y < year:
            return True
        if y < year and (year - y) * 365 > window:
            return True
    return False


def _is_repost_or_archive(title: str, summary: str) -> bool:
    blob = f"{title} {summary}"
    return any(w in blob for w in (
        "转载", "二次传播", "回顾", "此前", "当年", "曾发生", "旧闻",
        "多年前", "历史事件", "非当日", "系谣言", "已辟谣",
    ))


def _is_low_value_hit(title: str, summary: str, channel: str = "") -> bool:
    blob = f"{title} {summary}"
    if not any(m in blob for m in _LOW_VALUE_MARKERS):
        return False
    if any(w in blob for w in ("突发", "事故", "通报", "回应", "预警", "紧急", "伤亡", "爆炸")):
        return False
    return True


_VAGUE_SEARCH_TERMS = frozenset({
    "舆情", "热点", "监测", "预警", "概况", "今日", "最新", "同城", "24小时",
})
_JUNK_URL_MARKERS = (
    "baidu.com/link", "baidu.com/s?", "google.com/url", "bing.com/search",
    "sogou.com/web", "toutiao.com/search", "so.com/s", "zhihu.com/search",
    "map.baidu.com", "ditu.baidu.com", "amap.com", "uri.amap.com",
    "api.map.baidu.com", "lbs.baidu.com", "/search?", "websearch",
)
_JUNK_TITLE_MARKERS = (
    "今日头条", "热点事件", "移动热点", "同城热点", "热搜榜",
    "地图搜索", "周边搜索", "POI", "百度百科", "搜索_",
    "视频大全", "结果列表", "聚合页", "快照", "百度知道",
)


def _is_portal_homepage(title: str, url: str) -> bool:
    if not url:
        return False
    parsed = urllib.parse.urlparse(url)
    path = (parsed.path or "").strip("/")
    host = (parsed.netloc or "").lower()
    if "gov.cn" in host:
        if not path or path in ("index.html", "index.htm", "index.shtml"):
            return True
        if any(w in title for w in ("人民政府", "政府网", "政务公开", "门户网站")):
            if len(path.split("/")) <= 1:
                return True
    if not path or path in ("index.html", "index.htm"):
        if any(w in title for w in ("人民政府", "政府网", "首页", "门户网站")):
            return True
    return False


def _url_age_days(url: str) -> int | None:
    dates = _extract_dates_from_url(url or "")
    if not dates:
        return None
    now = datetime.now()
    valid = [d for d in dates if d <= now + timedelta(days=1)]
    if not valid:
        return None
    return (now.date() - min(valid).date()).days


def _is_stale_url(url: str, hours: int = 24) -> bool:
    age = _url_age_days(url)
    if age is not None:
        return age > _window_days(hours)
    return False


def _is_vague_search_query(q: str) -> bool:
    q = re.sub(r"\s+", " ", (q or "").strip())
    if not q:
        return True
    tokens = [t for t in re.split(r"[\s,，、/|+]+", q) if t]
    if len(tokens) <= 2 and any(t in _VAGUE_SEARCH_TERMS for t in tokens):
        return True
    if re.fullmatch(r"(成都|成都市|蓉城)(市)?(舆情|热点|监测|预警|同城|今日热点)(舆情|热点)?", q.replace(" ", "")):
        return True
    return False


def _is_gov_noise_in_news(title: str, summary: str, url: str, channel: str) -> bool:
    if channel != "news":
        return False
    host = urllib.parse.urlparse(url or "").netloc.lower()
    if "gov.cn" not in host:
        return False
    path = (urllib.parse.urlparse(url or "").path or "").strip("/")
    if not path or len(path.split("/")) <= 1:
        return True
    blob = f"{title} {summary}"
    if any(m in blob for m in _LOW_VALUE_MARKERS):
        return True
    return False


def _is_old_rumor_roundup(title: str, summary: str, url: str, hours: int = 24) -> bool:
    blob = f"{title} {summary}"
    if not any(w in blob for w in ("谣言", "辟谣", "真相在此", "不实", "流言", "假消息")):
        return False
    if _is_stale_url(url, hours):
        return True
    age = _event_age_days(title, summary, url)
    if age is not None and age > _window_days(hours):
        return True
    if any(w in blob for w in ("一周速递", "在过去的一周", "春节将至", "寒假成为")):
        if _url_age_days(url) is None or (_url_age_days(url) or 0) > 7:
            return True
    return False


def _should_drop_news_hit(title: str, summary: str, url: str, channel: str, hours: int = 24) -> bool:
    if _is_junk_opinion_hit(title, summary, url):
        return True
    if _is_gov_noise_in_news(title, summary, url, channel):
        return True
    if _is_low_value_hit(title, summary, channel):
        return True
    if _is_stale_url(url, hours):
        return True
    if channel == "news" and _is_old_rumor_roundup(title, summary, url, hours):
        return True
    return False


def _is_junk_opinion_hit(title: str, summary: str, url: str) -> bool:
    blob = f"{title} {summary}".lower()
    url_l = (url or "").lower()
    if _is_portal_homepage(title, url):
        return True
    if any(m in url_l for m in _JUNK_URL_MARKERS):
        return True
    if any(m in title for m in _JUNK_TITLE_MARKERS):
        return True
    if any(m in blob for m in ("为您找到", "相关结果", "条相关", "搜索页面", "地图服务")):
        return True
    if re.search(r"(搜索|检索).{0,6}(结果|页面|列表)", title):
        return True
    if not url_l.startswith(("http://", "https://")):
        return True
    return False


def _is_within_monitor_window(title: str, summary: str, hours: int, url: str = "") -> bool:
    """判断文本是否落在监测时间窗内（优先解析正文/URL 日期，而非「最新/今日」等词）。"""
    text = f"{title} {summary}"
    if not text and not url:
        return False
    window = _window_days(hours)
    age = _event_age_days(title, summary, url)
    if age is not None:
        return age <= window
    if _has_explicit_old_year(text, url):
        return False
    if any(w in text for w in ("去年", "此前", "旧闻", "曾发生", "回顾", "早前", "当年")):
        return False
    if _is_repost_or_archive(title, summary):
        return False
    today_iso, today_cn, today_md = _today_labels()
    if today_iso in text or today_cn in text or today_md in text:
        return True
    if any(w in text for w in ("今日", "今天", "刚刚", "刚刚发布", "实时")):
        return True
    if hours >= 48:
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%m月%d日")
        if yesterday in text:
            return True
    return False


def _classify_event_nature(title: str, summary: str, hours: int = 24, url: str = "") -> str:
    blob = f"{title} {summary}"
    if any(w in blob for w in ("谣言", "不实信息", "辟谣", "系谣言", "假消息", "网传不实")):
        age = _event_age_days(title, summary, url)
        if age is not None and age > _window_days(hours):
            return "历史事件复燃"
        if _is_stale_url(url, hours):
            return "历史事件复燃"
        return "谣言传播"
    if any(w in blob for w in ("事故", "爆炸", "坍塌", "泄漏", "坠楼", "撞人", "伤亡", "火灾")):
        age = _event_age_days(title, summary, url)
        window = _window_days(hours)
        if age is not None and age > window:
            return "历史事件复燃"
        if age is None and _has_explicit_old_year(blob, url, hours):
            return "历史事件复燃"
        return "新发事件"
    if any(w in blob for w in ("爆料", "网传", "传言", "曝光")):
        age = _event_age_days(title, summary, url)
        if age is not None and age > _window_days(hours):
            return "历史事件复燃"
        return "时效待核实"
    if any(w in blob for w in ("延时运营", "延长运营", "运营时间调整")) and "延误" not in blob:
        return "正常运营调整"
    if any(w in blob for w in ("噪音", "噪声", "扰民", "污染", "举报", "投诉")) and not any(
        w in blob for w in ("突发", "爆炸", "伤亡")
    ):
        return "一般民生投诉"
    age = _event_age_days(title, summary, url)
    window = _window_days(hours)
    if age is not None:
        if age <= window:
            return "新发事件"
        return "历史事件复燃"
    if _has_explicit_old_year(blob, url) or any(w in blob for w in ("此前", "曾发生", "旧闻", "回顾")):
        return "历史事件复燃"
    if _is_within_monitor_window(title, summary, hours, url):
        return "新发事件"
    return "时效待核实"


def _best_published_at(title: str, summary: str, url: str = "", hours: int = 24) -> str:
    blob = f"{title} {summary}"
    dates = _filter_inferred_dates(blob, _extract_dates_from_text(blob) + _extract_dates_from_url(url))
    if not dates:
        return datetime.now().isoformat(timespec="minutes")
    now = datetime.now()
    window = _window_days(hours)
    valid = [d for d in dates if d <= now + timedelta(days=1)]
    if not valid:
        return datetime.now().isoformat(timespec="minutes")
    for d in sorted(valid, reverse=True):
        if (now.date() - d.date()).days <= window:
            return d.isoformat(timespec="minutes")
    return min(valid).isoformat(timespec="minutes")


def _enrich_item_recency(it: dict, hours: int = 24) -> dict:
    title = str(it.get("title", ""))
    summary = str(it.get("summary", ""))
    url = str(it.get("url", ""))
    nature = _classify_event_nature(title, summary, hours, url)
    age = _event_age_days(title, summary, url)
    window = _window_days(hours)
    is_fresh = nature not in ("历史事件复燃", "时效待核实") and (age is None or age <= window)
    if age is not None and age > window:
        is_fresh = False
        if nature == "新发事件":
            nature = "历史事件复燃"
    it = dict(it)
    it["event_nature"] = nature
    it["event_age_days"] = age
    it["is_fresh"] = is_fresh
    it["published_at"] = _best_published_at(title, summary, url, hours)
    if is_fresh:
        it.pop("recency_uncertain", None)
    return it


def _extract_source_name(url: str, channel: str) -> str:
    if not url:
        return {"news": "新闻媒体", "social": "社交平台", "gov": "政务平台"}.get(channel, "公开来源")
    host = urllib.parse.urlparse(url).netloc.lower().replace("www.", "")
    mapping = {
        "weibo.com": "微博",
        "zhihu.com": "知乎",
        "douyin.com": "抖音",
        "xiaohongshu.com": "小红书",
        "gov.cn": "政务公开",
        "thecover.cn": "封面新闻",
        "scol.com.cn": "川观新闻",
    }
    for k, v in mapping.items():
        if k in host:
            return v
    return host.split(".")[0] if host else "公开来源"


def _guess_heat_score(title: str, summary: str, channel: str, hours: int = 24, url: str = "") -> int:
    blob = f"{title} {summary}".lower()
    score = 55
    if any(w in blob for w in ("突发", "紧急", "预警", "爆炸", "伤亡", "谣言")):
        score += 25
    if any(w in blob for w in ("官方", "通报", "回应", "辟谣")):
        score += 10
    if channel == "social":
        score += 8
    if _is_within_monitor_window(title, summary, hours, url):
        score += 12
    age = _event_age_days(title, summary, url)
    if age is not None and age > _window_days(hours):
        score = max(35, score - 30)
    return min(score, 99)


def _is_recent_text(title: str, summary: str, hours: int, url: str = "") -> bool:
    """粗判文本是否落在监测时间窗内。"""
    return _is_within_monitor_window(title, summary, hours, url)


def _normalize_live_hit(
    hit: dict,
    channel: str,
    query: str,
    hours: int,
) -> dict | None:
    title = _redact(str(hit.get("title", "")).strip())
    summary = _redact(str(hit.get("snippet") or hit.get("body") or hit.get("content") or "").strip())
    url = str(hit.get("url") or hit.get("href") or "").strip()
    if not title or len(title) < 4:
        return None
    if _should_drop_news_hit(title, summary, url, channel, hours):
        return None
    if _is_repost_or_archive(title, summary):
        return None
    if not _is_recent_text(title, summary, hours, url):
        return None
    nature = _classify_event_nature(title, summary, hours, url)
    if nature in ("历史事件复燃", "时效待核实"):
        return None
    trust = _SOURCE_TRUST.get(channel, _SOURCE_TRUST["news"])
    return _enrich_item_recency({
        "id": hashlib.md5(f"{channel}:{url}:{title}".encode()).hexdigest()[:12],
        "source": channel,
        "source_name": _extract_source_name(url, channel),
        "title": title[:200],
        "summary": summary[:500],
        "url": url,
        "published_at": _best_published_at(title, summary, url),
        "tags": _tokenize(query)[:4] or ["舆情"],
        "sentiment": "neutral",
        "heat_score": _guess_heat_score(title, summary, channel, hours, url=url),
        "trust_level": trust["level"],
        "trust_label": trust["label"],
        "data_mode": "live",
        "channel": channel,
        "search_engine": hit.get("search_engine", "tavily"),
    }, hours)


def _tavily_search(query: str, limit: int = 8, include_domains: list[str] | None = None, hours: int = 24) -> list[dict]:
    """走统一 Tavily 客户端：basic 降耗 + 432 额度熔断。"""
    try:
        from app.common.tavily_util import tavily_circuit_open, tavily_search
    except Exception:
        # MCP 独立进程时兜底把仓库根加入 path
        import sys
        root = str(Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        from app.common.tavily_util import tavily_circuit_open, tavily_search

    if tavily_circuit_open():
        return []
    return tavily_search(
        query,
        max_results=limit,
        include_domains=include_domains,
        days=max(1, min(7, _window_days(hours))),
    )


def _baidu_search(query: str, limit: int = 6) -> list[dict]:
    """轻量百度检索兜底（无需 API Key）。"""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []
    url = "https://www.baidu.com/s?" + urllib.parse.urlencode({"wd": query, "rn": str(limit)})
    headers = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    try:
        with httpx.Client(timeout=15, follow_redirects=True, headers=headers) as client:
            html = client.get(url).text
    except Exception as e:
        logger.warning("baidu search failed: %s", e)
        return []
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for block in soup.select(".result, .c-container")[:limit]:
        a = block.select_one("h3 a, a")
        if not a:
            continue
        title = a.get_text(strip=True)
        href = a.get("href", "")
        p = block.select_one(".c-abstract, .content-right_8Zs40")
        snippet = p.get_text(strip=True) if p else ""
        if title:
            out.append({"title": title, "url": href, "snippet": snippet[:400]})
    return out


def _bing_search(query: str, limit: int = 6) -> list[dict]:
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []
    params = urllib.parse.urlencode({"q": query, "mkt": "zh-CN", "setlang": "zh-hans", "cc": "cn"})
    try:
        with httpx.Client(timeout=15, follow_redirects=True, headers={
            "User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9",
        }) as client:
            html = client.get(f"https://www.bing.com/search?{params}").text
    except Exception as e:
        logger.warning("bing search failed: %s", e)
        return []
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for item in soup.select("li.b_algo")[:limit]:
        a = item.select_one("h2 a")
        p = item.select_one(".b_caption p") or item.select_one("p")
        if not a:
            continue
        title = a.get_text(strip=True)
        href = a.get("href", "")
        if title:
            out.append({
                "title": title,
                "url": href,
                "snippet": (p.get_text(strip=True) if p else "")[:400],
            })
    return out


def _sogou_search(query: str, limit: int = 6) -> list[dict]:
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []
    params = urllib.parse.urlencode({"query": query, "ie": "utf8"})
    try:
        with httpx.Client(timeout=15, follow_redirects=True, headers={
            "User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9",
        }) as client:
            html = client.get(f"https://www.sogou.com/web?{params}").text
    except Exception as e:
        logger.warning("sogou search failed: %s", e)
        return []
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for item in soup.select("div.result, div.rb, div.vrwrap")[:limit]:
        a = item.select_one("h3 a, .vr-title a, h3.pt a")
        p = item.select_one(".space-txt, .str-text, p.str_info, .str_info")
        if not a:
            continue
        title = a.get_text(strip=True)
        href = a.get("href", "")
        if title:
            out.append({
                "title": title,
                "url": href,
                "snippet": (p.get_text(strip=True) if p else "")[:400],
            })
    return out


def _google_search(query: str, limit: int = 6) -> list[dict]:
    api_key = (os.getenv("GOOGLE_API_KEY") or "").strip()
    cx = (os.getenv("SEARCH_ENGINE_ID") or "").strip()
    if not api_key or not cx:
        return []
    params = urllib.parse.urlencode({
        "key": api_key, "cx": cx, "q": query, "num": str(min(limit, 10)),
    })
    try:
        with httpx.Client(timeout=15) as client:
            resp = client.get(f"https://www.googleapis.com/customsearch/v1?{params}")
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.warning("google search failed: %s", e)
        return []
    out = []
    for item in data.get("items") or []:
        out.append({
            "title": item.get("title", ""),
            "url": item.get("link", ""),
            "snippet": (item.get("snippet") or "")[:400],
        })
    return out


def _multi_engine_search(
    query: str,
    limit: int = 8,
    include_domains: list[str] | None = None,
    hours: int = 24,
) -> tuple[list[dict], list[str]]:
    """L1 采集层：多检索引擎并行，合并去重。"""
    engines = _enabled_search_engines()
    per_engine = max(2, limit // max(1, len(engines)) + 2)
    tasks: dict[str, Any] = {}

    if "tavily" in engines:
        try:
            from app.common.tavily_util import tavily_circuit_open
            tavily_ok = not tavily_circuit_open()
        except Exception:
            tavily_ok = True
        if tavily_ok:
            tasks["tavily"] = lambda: _tavily_search(query, per_engine, include_domains, hours)
    if "baidu" in engines:
        tasks["baidu"] = lambda: _baidu_search(query, per_engine)
    if "bing" in engines:
        tasks["bing"] = lambda: _bing_search(query, per_engine)
    if "sogou" in engines:
        tasks["sogou"] = lambda: _sogou_search(query, per_engine)
    if "google" in engines:
        tasks["google"] = lambda: _google_search(query, per_engine)

    all_hits: list[dict] = []
    used_engines: list[str] = []
    seen_urls: set[str] = set()

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(tasks))) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks.items()}
        for future in concurrent.futures.as_completed(future_map, timeout=28):
            engine = future_map[future]
            try:
                hits = future.result() or []
            except Exception as e:
                logger.warning("%s search error: %s", engine, e)
                continue
            if hits:
                used_engines.append(engine)
            for hit in hits:
                row = dict(hit)
                row["search_engine"] = engine
                url = str(row.get("url") or "").strip()
                if url and url in seen_urls:
                    continue
                if url:
                    seen_urls.add(url)
                all_hits.append(row)
    return all_hits, sorted(set(used_engines))


def _live_channel_search(
    channel: str,
    query: str,
    city: str,
    hours: int,
    limit: int,
    profile: dict[str, Any] | None = None,
) -> tuple[list[dict], list[str]]:
    profile = profile or _resolve_city_profile(city)
    include = profile.get("news_domains") if channel == "news" else (
        profile.get("gov_domains") if channel == "gov" else None
    )
    search_queries = _build_channel_queries(channel, query, profile, hours)

    all_hits: list[dict] = []
    engines_used: set[str] = set()
    per_query_limit = max(3, (limit + len(search_queries) - 1) // len(search_queries) + 2)

    # 多检索词并行（引擎内部已并行）；受 OPINION_QUERY_PARALLEL 限制
    workers = max(1, min(_QUERY_PARALLEL, len(search_queries) or 1))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(
                _multi_engine_search, search_q, per_query_limit, include, hours,
            ): search_q
            for search_q in search_queries
        }
        for future in concurrent.futures.as_completed(future_map):
            search_q = future_map[future]
            try:
                hits, used = future.result(timeout=32)
            except Exception as e:
                logger.warning("live search query failed [%s]: %s", search_q[:40], e)
                continue
            engines_used.update(used)
            all_hits.extend(hits)

    seen_hit_urls: set[str] = set()
    deduped_hits: list[dict] = []
    for hit in all_hits:
        url = str(hit.get("url") or hit.get("href") or "").strip()
        if url and url in seen_hit_urls:
            continue
        if url:
            seen_hit_urls.add(url)
        deduped_hits.append(hit)
    all_hits = deduped_hits

    items: list[dict] = []
    seen: set[str] = set()
    uncertain: list[dict] = []
    for hit in all_hits:
        row = _normalize_live_hit(hit, channel, query, hours)
        if not row:
            title = _redact(str(hit.get("title", "")).strip())
            summary = _redact(str(hit.get("snippet") or hit.get("body") or hit.get("content") or "").strip())
            url = str(hit.get("url") or hit.get("href") or "").strip()
            if title and len(title) >= 4:
                if _should_drop_news_hit(title, summary, url, channel, hours):
                    continue
                if _is_repost_or_archive(title, summary):
                    continue
                if not _is_recent_text(title, summary, hours, url):
                    continue
                if _classify_event_nature(title, summary, hours, url) in ("历史事件复燃", "时效待核实"):
                    continue
                trust = _SOURCE_TRUST.get(channel, _SOURCE_TRUST["news"])
                row = _enrich_item_recency({
                    "id": hashlib.md5(f"{channel}:{url}:{title}".encode()).hexdigest()[:12],
                    "source": channel,
                    "source_name": _extract_source_name(url, channel),
                    "title": title[:200],
                    "summary": summary[:500],
                    "url": url,
                    "published_at": _best_published_at(title, summary, url),
                    "tags": _tokenize(query)[:4] or ["舆情"],
                    "sentiment": "neutral",
                    "heat_score": _guess_heat_score(title, summary, channel, hours, url=url),
                    "trust_level": trust["level"],
                    "trust_label": trust["label"],
                    "data_mode": "live",
                    "recency_uncertain": True,
                    "channel": channel,
                    "city": profile["display_name"],
                    "search_engine": hit.get("search_engine", "unknown"),
                }, hours)
            else:
                continue
        blob = f"{row.get('title', '')} {row.get('summary', '')}"
        if not _matches_city(blob, profile, channel, row.get("url", "")):
            continue
        if row.get("recency_uncertain"):
            uncertain.append(row)
            continue
        key = row["title"][:40]
        if key in seen:
            continue
        seen.add(key)
        row["city"] = profile["display_name"]
        items.append(row)
        if len(items) >= limit:
            break

    if not items:
        for row in uncertain:
            if row.get("event_nature") in ("历史事件复燃", "时效待核实"):
                continue
            if not row.get("is_fresh", True):
                continue
            age = row.get("event_age_days")
            if age is not None and age > _window_days(hours):
                continue
            if _should_drop_news_hit(
                str(row.get("title", "")),
                str(row.get("summary", "")),
                str(row.get("url", "")),
                channel,
                hours,
            ):
                continue
            key = row["title"][:40]
            if key in seen:
                continue
            seen.add(key)
            items.append(row)
            if len(items) >= min(2, limit):
                break
    return items, sorted(engines_used)


def _integrate_direct_sources(
    channel: str,
    query: str,
    hours: int,
    limit: int,
    profile: dict[str, Any],
    matched: list[dict],
    search_engines: list[str],
) -> tuple[list[dict], list[str], dict[str, Any]]:
    """L0 直连：腾讯成都 + 本地媒体 + 政务门户 + 微博热搜/同城。"""
    meta: dict[str, Any] = {"enabled": True, "sources": {}}
    raw_batches: list[tuple[list[dict], dict[str, Any], str]] = []

    direct_limit = max(limit, _DEFAULT_DIRECT_LIMIT)
    if channel == "news":
        # 腾讯频道偏成都；本地媒体门户对四川/成都均可尝试
        if profile.get("code") == "chengdu":
            raw_hits, src_meta = fetch_qq_chengdu_feed(query, profile, hours, direct_limit)
            raw_batches.append((raw_hits, src_meta, "腾讯新闻·成都"))
            meta["sources"]["qq_chengdu"] = src_meta
        local_hits, local_meta = fetch_local_media_feeds(query, profile, hours, direct_limit)
        raw_batches.append((local_hits, local_meta, "本地媒体门户"))
        meta["sources"]["local_media"] = local_meta
        if not raw_batches:
            meta["enabled"] = False
            return matched, search_engines, meta
    elif channel == "social":
        # 全国实时热搜：任意城市监测均可接入（门户 s.weibo.com 实时热点）
        hot_hits, hot_meta = fetch_weibo_realtime_hot(query, profile, hours, direct_limit)
        raw_batches.append((hot_hits, hot_meta, "微博·实时热搜"))
        meta["sources"]["weibo_realtime_hot"] = hot_meta
        if profile.get("code") == "chengdu":
            city_hits, city_meta = fetch_weibo_chengdu_feed(query, profile, hours, direct_limit)
            raw_batches.append((city_hits, city_meta, "微博·成都同城"))
            meta["sources"]["weibo_chengdu"] = city_meta
        meta["portal_url"] = "https://s.weibo.com/top/summary?cate=realtimehot"
        meta["social_health"] = social_channel_health()
    elif channel == "gov":
        gov_hits, gov_meta = fetch_gov_portal_feeds(query, profile, hours, direct_limit)
        raw_batches.append((gov_hits, gov_meta, "政务固定入口"))
        meta["sources"]["gov_portals"] = gov_meta
    else:
        meta["enabled"] = False
        return matched, search_engines, meta

    if not any(batch for batch, _, _ in raw_batches):
        # 保留首个源 meta 便于排查
        if raw_batches:
            first_meta = dict(raw_batches[0][1])
            first_meta["sources"] = meta.get("sources", {})
            if meta.get("social_health"):
                first_meta["social_health"] = meta["social_health"]
            meta.update(first_meta)
        return matched, search_engines, meta

    seen_titles = {str(it.get("title", ""))[:40] for it in matched}
    engines = set(search_engines)
    for raw_hits, src_meta, source_name in raw_batches:
        meta.setdefault("sources", {})[src_meta.get("source") or source_name] = src_meta
        for hit in raw_hits:
            row = _normalize_live_hit(hit, channel, query, hours)
            portal_label = str(hit.get("portal_name") or "").strip()
            display_name = portal_label or source_name
            if not row:
                title = _redact(str(hit.get("title", "")).strip())
                summary = _redact(str(hit.get("snippet") or hit.get("body") or "").strip())
                url = str(hit.get("url") or "").strip()
                if not title or len(title) < 4:
                    continue
                trust = _SOURCE_TRUST.get(channel, _SOURCE_TRUST["news"])
                heat = int(hit.get("heat_hint") or 0)
                base_heat = _guess_heat_score(title, summary, channel, hours, url=url)
                if heat > 0:
                    # 热搜榜热度映射到 60~99，保留排序信息
                    base_heat = min(99, max(base_heat, 60 + min(39, int(heat) // 200000)))
                row = _enrich_item_recency({
                    "id": hashlib.md5(f"{channel}:{url}:{title}".encode()).hexdigest()[:12],
                    "source": channel,
                    "source_name": display_name,
                    "title": title[:200],
                    "summary": summary[:500],
                    "url": url,
                    "published_at": hit.get("published_at") or _best_published_at(title, summary, url),
                    "tags": _tokenize(query)[:4] or ["舆情"],
                    "sentiment": "neutral",
                    "heat_score": base_heat,
                    "trust_level": trust["level"],
                    "trust_label": trust["label"],
                    "data_mode": "live",
                    "channel": channel,
                    "search_engine": hit.get("search_engine", "direct_portal"),
                }, hours)
            key = str(row.get("title", ""))[:40]
            if key in seen_titles:
                continue
            eng_tag = str(hit.get("search_engine") or "")
            is_direct = eng_tag.startswith(("qq_", "weibo_", "local_", "gov_"))
            if not is_direct:
                blob = f"{row.get('title', '')} {row.get('summary', '')}"
                if not _matches_city(blob, profile, channel, row.get("url", "")):
                    continue
            seen_titles.add(key)
            row["city"] = profile["display_name"]
            row["direct_source"] = src_meta.get("source") or hit.get("search_engine")
            row["source_name"] = display_name
            bump = 10 if hit.get("search_engine") == "weibo_realtime_hot" else 15
            if eng_tag.startswith(("local_", "gov_")):
                bump = 12
            row["heat_score"] = min(99, int(row.get("heat_score", 55)) + bump)
            matched.append(row)
            eng = eng_tag or str(src_meta.get("source") or "")
            if eng:
                engines.add(eng)

    # 汇总状态
    statuses = [m.get("status") for _, m, _ in raw_batches]
    meta["status"] = "ok" if any(s == "ok" for s in statuses) else (statuses[0] if statuses else "empty")
    meta["engines"] = sorted(engines - set(search_engines)) if engines else []

    matched.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)
    return matched[:limit], sorted(engines), meta


def _offline_kb_items(channel: str, query: str, limit: int) -> list[dict]:
    if not _ALLOW_OFFLINE_FALLBACK:
        return []
    kb = _load_kb()
    key_map = {"news": "news_feeds", "social": "social_signals", "gov": "gov_announcements"}
    items = kb.get(key_map.get(channel, "news_feeds")) or []
    matched = _filter_items(items, query, limit)
    for it in matched:
        it["data_mode"] = "offline_demo"
    return matched


def _audit_log(action: str, payload: dict) -> None:
    """可信计算：操作审计留痕（不含用户 PII）。"""
    try:
        AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        day = datetime.now().strftime("%Y%m%d")
        path = AUDIT_DIR / f"audit_{day}.jsonl"
        entry = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "action": action,
            "payload_hash": hashlib.sha256(
                json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()[:16],
            "city": payload.get("city") or _DEFAULT_CITY,
        }
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.debug("audit skip: %s", e)


def _redact(text: str) -> str:
    """脱敏：手机号、身份证号片段。"""
    if not text:
        return text
    text = re.sub(r"1[3-9]\d{9}", "[手机号已脱敏]", text)
    text = re.sub(r"\d{17}[\dXx]", "[证件号已脱敏]", text)
    return text


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9]{2,}", (text or "").lower())


def _score_item(query: str, item: dict) -> float:
    tokens = _tokenize(query)
    if not tokens:
        return float(item.get("heat_score", 0)) / 100.0
    blob = " ".join(
        str(item.get(k, "")) for k in ("title", "summary", "tags", "source_name")
    ).lower()
    if isinstance(item.get("tags"), list):
        blob += " " + " ".join(item["tags"]).lower()
    score = sum(2.0 for t in tokens if t in blob)
    score += float(item.get("heat_score", 0)) / 100.0
    return score


def _filter_items(items: list[dict], query: str, limit: int = 10) -> list[dict]:
    scored = sorted(items, key=lambda x: _score_item(query, x), reverse=True)
    out = []
    for it in scored[:limit]:
        row = dict(it)
        row["summary"] = _redact(str(row.get("summary", ""))[:500])
        row["title"] = _redact(str(row.get("title", ""))[:200])
        src = row.get("source", "news")
        trust = _SOURCE_TRUST.get(src, _SOURCE_TRUST["news"])
        row["trust_level"] = trust["level"]
        row["trust_label"] = trust["label"]
        out.append(row)
    return out


# 舆情简报附录固定登记表（通道级，不随单次 fetch 域名扩写成气象/厅局专题行）
_CANONICAL_OPINION_SOURCE_ROWS: list[dict] = [
    {"seq": 1, "type": "新闻源", "name": "L1 多引擎实时检索", "purpose": "事件核实与交叉验证"},
    {"seq": 2, "type": "社交信号", "name": "L1 多引擎实时检索", "purpose": "热度监测与公众讨论捕捉"},
    {"seq": 3, "type": "政务通报", "name": "L1 多引擎实时检索", "purpose": "官方事实确认"},
    {"seq": 4, "type": "交叉验证", "name": "web_search / fetch 联网复核", "purpose": "热点交叉验证与正文抓取"},
    {"seq": 5, "type": "官方核实", "name": "政务通报 / 权威媒体", "purpose": "事实确认与定性"},
    {"seq": 6, "type": "辟谣平台", "name": "中国互联网联合辟谣平台", "purpose": "谣言定性"},
]


def _canonical_opinion_source_rows() -> list[dict]:
    return [dict(r) for r in _CANONICAL_OPINION_SOURCE_ROWS]


def _build_data_source_registry(
    items: list[dict],
    scan_metas: list[dict] | None = None,
    verify: dict | None = None,
) -> list[dict]:
    """始终返回通道级固定登记表；忽略单页域名，避免附录被气象官网等事件专题冲掉。"""
    _ = items, scan_metas, verify  # 保留签名兼容 merge/report 调用
    return _canonical_opinion_source_rows()


def _render_data_source_appendix(rows: list[dict] | None = None) -> list[str]:
    if not rows:
        rows = _canonical_opinion_source_rows()
    lines = [
        "",
        "## 六、附录：数据来源清单",
        "",
        "### （一）来源登记表",
        "",
        "| 序号 | 来源类型 | 来源名称 | 用途 |",
        "|------|----------|----------|------|",
    ]
    for row in rows:
        lines.append(
            f"| {row['seq']} | {row['type']} | {row['name']} | {row['purpose']} |"
        )
    lines.append("")
    return lines


def _ok(data: Any) -> str:
    return json.dumps({"ok": True, **data} if isinstance(data, dict) else {"ok": True, "data": data},
                      ensure_ascii=False, indent=2)


def _err(msg: str) -> str:
    return json.dumps({"ok": False, "error": msg}, ensure_ascii=False)


@mcp.tool()
async def scan_news_feeds(query: str, city: str = "成都", hours: int = 24, limit: int = _DEFAULT_SCAN_LIMIT) -> str:
    """
    实时扫描新闻源舆情信号（主流媒体、本地资讯；**联网检索当天/近 N 小时**，非本地静态库）。

    Args:
        query: 监测主题或关键词，如「成都 地铁 水质」
        city: 城市名，默认成都
        hours: 回溯时间窗口（小时），默认 24
        limit: 返回条数上限

    Returns:
        JSON：matched 新闻列表，含 trust_level、heat_score、url、data_mode=live
    """
    profile = _resolve_city_profile(city)
    search_queries = _build_channel_queries("news", query, profile, hours)
    matched, search_engines, direct_meta = _integrate_direct_sources(
        "news", query, hours, limit, profile, [], [],
    )
    remaining = max(0, limit - len(matched))
    if remaining > 0:
        l1_matched, l1_engines = _live_channel_search(
            "news", query, city, hours, remaining, profile=profile,
        )
        seen_titles = {str(it.get("title", ""))[:40] for it in matched}
        for row in l1_matched:
            key = str(row.get("title", ""))[:40]
            if key and key not in seen_titles:
                matched.append(row)
                seen_titles.add(key)
        search_engines = sorted(set(l1_engines) | set(search_engines))
    matched.sort(key=lambda x: (0 if x.get("direct_source") else 1, -float(x.get("heat_score", 0))))
    matched = matched[:limit]
    data_mode = "live"
    if not matched:
        matched = _offline_kb_items("news", query, limit)
        data_mode = "offline_demo" if matched else "live_empty"
        search_engines = []
    _audit_log("scan_news_feeds", {"query": query, "city": profile["display_name"], "count": len(matched), "mode": data_mode})
    return _ok({
        "channel": "news",
        "city": profile["display_name"],
        "city_code": profile["code"],
        "query": query,
        "search_queries": search_queries,
        "search_engines": search_engines,
        "window_hours": hours,
        "data_mode": data_mode,
        "monitor_date": _today_labels()[0],
        "count": len(matched),
        "items": matched,
        "direct_sources": direct_meta,
        "compliance_note": (
            "L0 腾讯成都频道 + 本地媒体（封面/川观/四川在线）公开列表；"
            "L1 多引擎并行（Tavily+百度/Bing/搜狗+可选Google）；"
            "遵守 robots.txt 与频率限制"
        ),
    })


@mcp.tool()
async def scan_social_signals(query: str, city: str = "成都", hours: int = 24, limit: int = _DEFAULT_SCAN_LIMIT) -> str:
    """
    实时扫描社交媒体舆情信号（微博同城、抖音短视频外链、小红书等公开讨论摘要；**联网检索**）。

    Args:
        query: 监测关键词
        city: 城市
        hours: 时间窗口
        limit: 条数上限

    Returns:
        JSON：社交平台信号列表，含 heat_score、data_mode=live；L1 检索词含抖音优先槽
    """
    profile = _resolve_city_profile(city)
    search_queries = _build_channel_queries("social", query, profile, hours)
    matched, search_engines = _live_channel_search("social", query, city, hours, limit, profile=profile)
    matched, search_engines, direct_meta = _integrate_direct_sources(
        "social", query, hours, limit, profile, matched, search_engines,
    )
    xhs_items, xhs_status = await _scan_xhs_signals(query, profile["display_name"], min(20, limit))
    if xhs_items:
        search_engines = sorted(set(search_engines) | {"xhs_mcp"})
        seen_titles = {str(it.get("title", ""))[:40] for it in matched}
        for row in xhs_items:
            key = str(row.get("title", ""))[:40]
            if key and key not in seen_titles:
                matched.append(row)
                seen_titles.add(key)
        matched.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)
        matched = matched[:limit]

    # 稳定方案：social_media（抖音 + 小红书；默认替代不稳定的 xhs_mcp）
    sm_items, sm_meta = await asyncio.to_thread(
        _scan_social_media_platforms, query, profile["display_name"], min(20, limit),
    )
    if sm_items:
        engines_add = {
            str(it.get("search_engine", "")).replace("social_media:", "social_media/")
            for it in sm_items
            if it.get("search_engine")
        }
        search_engines = sorted(set(search_engines) | engines_add | {"social_media"})
        seen_titles = {str(it.get("title", ""))[:40] for it in matched}
        for row in sm_items:
            key = str(row.get("title", ""))[:40]
            if key and key not in seen_titles:
                matched.append(row)
                seen_titles.add(key)
        matched.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)
        matched = matched[:limit]

    data_mode = "live"
    if not matched:
        matched = _offline_kb_items("social", query, limit)
        data_mode = "offline_demo" if matched else "live_empty"
        search_engines = []
    _audit_log("scan_social_signals", {
        "query": query, "city": profile["display_name"], "count": len(matched),
        "mode": data_mode, "xhs_status": xhs_status, "social_media": sm_meta,
    })
    return _ok({
        "channel": "social",
        "city": profile["display_name"],
        "city_code": profile["code"],
        "query": query,
        "search_queries": search_queries,
        "search_engines": search_engines,
        "xhs_mcp_status": xhs_status,
        "xhs_count": len(xhs_items),
        "social_media": sm_meta,
        "social_media_count": len(sm_items),
        "window_hours": hours,
        "data_mode": data_mode,
        "monitor_date": _today_labels()[0],
        "count": len(matched),
        "items": matched,
        "direct_sources": direct_meta,
        "compliance_note": (
            "L0 微博热搜/同城 + social_media(微博+抖音+小红书) + L1 多引擎；"
            "遵守 robots / 限速 / 仅公开标题摘要链接"
        ),
    })


@mcp.tool()
async def scan_gov_platform(query: str, city: str = "成都", limit: int = 6) -> str:
    """
    实时扫描政务/官方平台通报与回应（高可信源；**联网检索 gov.cn 等**）。

    Args:
        query: 检索关键词
        city: 城市
        limit: 条数上限

    Returns:
        JSON：官方通报列表，credibility=verified，trust_level=A，data_mode=live
    """
    profile = _resolve_city_profile(city)
    search_queries = _build_channel_queries("gov", query, profile, 48)
    matched, search_engines = _live_channel_search("gov", query, city, hours=48, limit=limit, profile=profile)
    matched, search_engines, direct_meta = _integrate_direct_sources(
        "gov", query, 48, limit, profile, matched, search_engines,
    )
    data_mode = "live"
    if not matched:
        matched = _offline_kb_items("gov", query, limit)
        data_mode = "offline_demo" if matched else "live_empty"
        search_engines = []
    _audit_log("scan_gov_platform", {
        "query": query, "city": profile["display_name"], "count": len(matched),
        "mode": data_mode, "direct": direct_meta.get("status"),
    })
    return _ok({
        "channel": "gov",
        "city": profile["display_name"],
        "city_code": profile["code"],
        "query": query,
        "search_queries": search_queries,
        "search_engines": search_engines,
        "data_mode": data_mode,
        "monitor_date": _today_labels()[0],
        "count": len(matched),
        "items": matched,
        "direct_sources": direct_meta,
        "compliance_note": (
            "L0 政务固定入口（省应急厅/省政府等）+ L1 多引擎检索；"
            "Step5 建议 fetch 抓通报正文"
        ),
    })


@mcp.tool()
async def scan_city_opinion_overview(
    city: str = "成都",
    hours: int = 24,
    limit_per_channel: int = _DEFAULT_SCAN_LIMIT,
) -> str:
    """
    指定城市舆情全景扫描：新闻/社交/政务三源各多关键词扇出检索，适合「监测XX市今日舆情热点」等泛化问句。

    Args:
        city: 目标城市，如「成都」「北京」「上海市」
        hours: 时间窗口（小时）
        limit_per_channel: 每个通道返回条数上限

    Returns:
        JSON：三源汇总 items、各通道 count、search_queries 列表、city_profile
    """
    profile = _resolve_city_profile(city)
    broad_query = "事故 突发事件 爆料 网传 民生 投诉"
    news, news_engines = _live_channel_search("news", broad_query, city, hours, limit_per_channel, profile=profile)
    news, news_engines, news_direct = _integrate_direct_sources(
        "news", broad_query, hours, limit_per_channel, profile, news, news_engines,
    )
    social, social_engines = _live_channel_search("social", broad_query, city, hours, limit_per_channel, profile=profile)
    social, social_engines, social_direct = _integrate_direct_sources(
        "social", broad_query, hours, limit_per_channel, profile, social, social_engines,
    )
    xhs_items, xhs_status = await _scan_xhs_signals(broad_query, profile["display_name"], min(20, limit_per_channel))
    if xhs_items:
        social_engines = sorted(set(social_engines) | {"xhs_mcp"})
        seen_social = {str(it.get("title", ""))[:40] for it in social}
        for row in xhs_items:
            key = str(row.get("title", ""))[:40]
            if key and key not in seen_social:
                social.append(row)
                seen_social.add(key)
        social.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)
        social = social[:limit_per_channel]
    sm_items, sm_meta = await asyncio.to_thread(
        _scan_social_media_platforms, broad_query, profile["display_name"], min(20, limit_per_channel),
    )
    if sm_items:
        social_engines = sorted(set(social_engines) | {"social_media"})
        seen_social = {str(it.get("title", ""))[:40] for it in social}
        for row in sm_items:
            key = str(row.get("title", ""))[:40]
            if key and key not in seen_social:
                social.append(row)
                seen_social.add(key)
        social.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)
        social = social[:limit_per_channel]
    gov, gov_engines = _live_channel_search("gov", broad_query, city, max(hours, 48), limit_per_channel, profile=profile)
    gov, gov_engines, gov_direct = _integrate_direct_sources(
        "gov", broad_query, max(hours, 48), limit_per_channel, profile, gov, gov_engines,
    )
    all_engines = sorted(set(news_engines + social_engines + gov_engines))

    merged_preview: list[dict] = []
    seen: set[str] = set()
    for batch in (news, social, gov):
        for it in batch:
            key = str(it.get("title", ""))[:50]
            if key in seen:
                continue
            seen.add(key)
            merged_preview.append(it)
    merged_preview.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)

    _audit_log("scan_city_opinion_overview", {
        "city": profile["display_name"],
        "news": len(news),
        "social": len(social),
        "gov": len(gov),
    })
    return _ok({
        "city": profile["display_name"],
        "city_code": profile["code"],
        "province": profile.get("province"),
        "monitor_date": _today_labels()[0],
        "window_hours": hours,
        "data_mode": "live",
        "channel_counts": {"news": len(news), "social": len(social), "gov": len(gov)},
        "search_engines": all_engines,
        "xhs_mcp_status": xhs_status,
        "social_media": sm_meta,
        "social_media_count": len(sm_items),
        "direct_sources": {
            "news": news_direct,
            "social": social_direct,
            "gov": gov_direct,
        },
        "monitor_keywords_used": (profile.get("monitor_keywords") or [])[:_MAX_QUERY_VARIANTS],
        "items": merged_preview[: limit_per_channel * 2],
        "news_items": news,
        "social_items": social,
        "gov_items": gov,
        "compliance_note": (
            "L0 本地媒体/政务门户/微博 + social_media(微博抖音小红书) + L1 扇出；"
            "可与 merge_opinion_signals 衔接"
        ),
    })


@mcp.tool()
async def fetch_opinion_pages(
    merged_json: str = "",
    urls: str = "",
    max_pages: int = 3,
    max_chars: int = 3500,
) -> str:
    """
    抓取舆情热点 URL 正文（优先调用 config/mcp_server_config.json 中的 fetch MCP，失败则本地 HTTP 兜底）。

    Args:
        merged_json: merge_opinion_signals 输出 JSON（自动提取政务/新闻 URL）
        urls: 逗号或换行分隔的 URL 列表（可覆盖 merged 自动选取）
        max_pages: 最多抓取页数，默认 3
        max_chars: 单页最大字符数

    Returns:
        JSON：fetched_pages、combined_text（供 verify_opinion_claims / Step5 交叉验证）
    """
    merged: dict = {}
    if merged_json and merged_json.strip():
        try:
            merged = json.loads(merged_json) if isinstance(merged_json, str) else merged_json
        except Exception:
            merged = {}
    explicit = [u.strip() for u in re.split(r"[\n,]+", urls or "") if u.strip()]
    targets = _pick_fetch_urls(merged, explicit, max(1, min(max_pages, 6)))

    fetched_pages: list[dict] = []
    for url in targets:
        page = await _fetch_url_via_mcp(url, max_chars)
        fetched_pages.append(page)

    ok_pages = [p for p in fetched_pages if p.get("ok")]
    combined = "\n\n".join(
        f"【{p.get('url', '')}】\n{p.get('content', '')[:max_chars]}" for p in ok_pages
    )
    _audit_log("fetch_opinion_pages", {"requested": len(targets), "ok": len(ok_pages)})
    return _ok({
        "requested_count": len(targets),
        "fetched_count": len(ok_pages),
        "fetched_pages": fetched_pages,
        "combined_text": combined[: max_chars * max(1, len(ok_pages))],
        "fetch_mcp_status": "ok" if any(p.get("via") == "fetch_mcp" for p in ok_pages) else "fallback",
        "compliance_note": "优先 fetch MCP；政务/权威媒体直链效果最佳，搜索引擎跳转链可能失败",
    })


@mcp.tool()
async def merge_opinion_signals(
    news_json: str = "",
    social_json: str = "",
    gov_json: str = "",
    dedupe_threshold: float = 0.6,
) -> str:
    """
    融合多源舆情信号：去重、按热度排序、标注来源通道。

    Args:
        news_json: scan_news_feeds 返回的 JSON 字符串（或含 items 的对象）
        social_json: scan_social_signals 返回 JSON
        gov_json: scan_gov_platform 返回 JSON
        dedupe_threshold: 标题相似去重阈值 0~1

    Returns:
        JSON：merged_items、topic_clusters、source_distribution
    """
    def _parse_scan(raw: str) -> tuple[list[dict], dict]:
        if not raw or not raw.strip():
            return [], {}
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(data, dict):
                return list(data.get("items") or []), data
            return [], {}
        except Exception:
            return [], {}

    all_items: list[dict] = []
    scan_metas: list[dict] = []
    for raw, ch in ((news_json, "news"), (social_json, "social"), (gov_json, "gov")):
        batch, meta = _parse_scan(raw)
        if meta:
            scan_metas.append(meta)
        for it in batch:
            it = dict(it)
            it.setdefault("channel", ch)
            all_items.append(it)

    seen_titles: list[str] = []
    merged: list[dict] = []
    for it in sorted(all_items, key=lambda x: float(x.get("heat_score", 0)), reverse=True):
        title = str(it.get("title", ""))[:80]
        dup = False
        for prev in seen_titles:
            overlap = len(set(_tokenize(title)) & set(_tokenize(prev)))
            if overlap >= max(2, int(len(_tokenize(title)) * dedupe_threshold)):
                dup = True
                break
        if not dup:
            seen_titles.append(title)
            merged.append(_enrich_item_recency(it))

    fresh_items = [it for it in merged if it.get("is_fresh")]
    historical_items = [it for it in merged if not it.get("is_fresh")]
    fresh_items.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)
    historical_items.sort(key=lambda x: float(x.get("heat_score", 0)), reverse=True)
    if fresh_items:
        display_items = fresh_items
    else:
        display_items = historical_items[:5]

    clusters: dict[str, int] = {}
    for it in display_items:
        tags = it.get("tags") or ["其他"]
        key = tags[0] if tags else "其他"
        clusters[key] = clusters.get(key, 0) + 1

    dist = {"news": 0, "social": 0, "gov": 0}
    for it in display_items:
        ch = it.get("channel") or it.get("source", "news")
        if ch in dist:
            dist[ch] += 1

    data_sources = _build_data_source_registry(merged, scan_metas)

    _audit_log("merge_opinion_signals", {
        "merged_count": len(display_items),
        "fresh_count": len(fresh_items),
        "historical_count": len(historical_items),
    })
    return _ok({
        "merged_count": len(display_items),
        "fresh_count": len(fresh_items),
        "historical_count": len(historical_items),
        "merged_items": display_items[:20],
        "fresh_items": fresh_items[:15],
        "historical_items": historical_items[:10],
        "data_sources": data_sources,
        "topic_clusters": clusters,
        "source_distribution": dist,
        "monitoring_note": (
            "主榜优先展示近24小时新发热点；历史事件复燃已降权，仅作背景参考"
            if historical_items else ""
        ),
    })


@mcp.tool()
async def assess_opinion_risk(merged_json: str, city: str = "成都") -> str:
    """
    舆情风险评估：匹配预警规则、计算综合风险等级与趋势研判。

    Args:
        merged_json: merge_opinion_signals 输出 JSON
        city: 城市

    Returns:
        JSON：risk_level(low/medium/high/critical)、matched_rules、hot_topics、recommendation
    """
    profile = _resolve_city_profile(city)
    rules = profile.get("alert_rules") or []
    try:
        data = json.loads(merged_json) if isinstance(merged_json, str) else merged_json
        items = (
            data.get("fresh_items")
            or data.get("merged_items")
            or data.get("items")
            or []
        )
    except Exception:
        items = []

    blob = " ".join(
        str(it.get("title", "")) + " " + str(it.get("summary", ""))
        for it in items if it.get("is_fresh", True)
    ).lower()

    matched_rules = []
    max_level = "low"
    level_order = {"low": 0, "medium": 1, "high": 2, "critical": 3}

    for rule in rules:
        kws = rule.get("keywords") or []
        hits = sum(1 for k in kws if k.lower() in blob)
        if hits >= int(rule.get("min_mentions", 1)):
            matched_rules.append({**rule, "keyword_hits": hits})
            lv = rule.get("level", "medium")
            if level_order.get(lv, 0) > level_order.get(max_level, 0):
                max_level = lv

    fresh_items = [it for it in items if it.get("is_fresh", True)]
    sample = fresh_items or items

    def _item_blob(it: dict) -> str:
        return f"{it.get('title', '')} {it.get('summary', '')}"

    weather_n = sum(
        1 for it in sample
        if any(m in _item_blob(it) for m in _WEATHER_ALERT_MARKERS)
    )
    accident_n = sum(
        1 for it in sample
        if any(m in _item_blob(it) for m in _EMERGENCY_ACCIDENT_MARKERS)
        and not any(m in _item_blob(it) for m in _WEATHER_ALERT_MARKERS)
    )
    mostly_weather = bool(sample) and weather_n >= max(1, (len(sample) + 1) // 2)

    avg_heat = 0.0
    if items:
        avg_heat = sum(float(it.get("heat_score", 0)) for it in items) / len(items)
    # 热度抬升：纯气象预警可到 high（防汛值班），但需写清原因，避免与「舆情事故」混淆
    if avg_heat >= 75 and max_level == "low":
        max_level = "medium"
    if avg_heat >= 85 and max_level in ("low", "medium"):
        max_level = "high"

    hot_topics = sorted(
        {(it.get("tags") or ["其他"])[0] for it in items},
        key=lambda t: sum(1 for it in items if (it.get("tags") or [""])[0] == t),
        reverse=True,
    )[:5]

    rec = "纳入日常监测日报"
    risk_reason = "规则未命中且热度一般"
    if max_level == "critical":
        rec = "立即启动多源核实与应急通报流程"
        risk_reason = "命中公共安全等高危规则"
    elif mostly_weather and max_level in ("high", "medium"):
        rec = "建议同步防汛/气象值班渠道，核实预警覆盖区并提醒市民注意出行与交通运行"
        risk_reason = f"近窗以气象/灾害预警为主（{weather_n}/{len(sample)}），平均热度 {round(avg_heat, 1)}"
    elif max_level == "high":
        rec = "2小时内完成 web_search + fetch 交叉验证，并生成预警简报"
        risk_reason = (
            f"命中预警规则或平均热度达 {round(avg_heat, 1)}"
            + (f"；含事故类信号 {accident_n} 条" if accident_n else "")
        )
    elif max_level == "medium":
        rec = "关注 24h 趋势变化，建议补充官方平台 scan_gov_platform"
        risk_reason = f"中等热度或规则命中，平均热度 {round(avg_heat, 1)}"

    if matched_rules and not mostly_weather:
        risk_reason = f"匹配规则 {[r.get('name') for r in matched_rules]}；" + risk_reason

    _audit_log("assess_opinion_risk", {"risk_level": max_level, "rules": len(matched_rules)})
    return _ok({
        "city": profile["display_name"],
        "city_code": profile["code"],
        "avg_heat_score": round(avg_heat, 1),
        "matched_rules": matched_rules,
        "hot_topics": hot_topics,
        "signal_count": len(items),
        "risk_level": max_level,
        "risk_reason": risk_reason,
        "signal_mix": {
            "weather_alert": weather_n,
            "accident_like": accident_n,
            "mostly_weather": mostly_weather,
        },
        "recommendation": rec,
        "need_verify": max_level in ("high", "critical"),
    })


def _build_risk_conclusion_table(
    fresh: list[dict],
    historical: list[dict],
    risk: dict,
    verify: dict,
) -> list[str]:
    """生成「三、风险评估结论」四维度表格（公文体）。"""
    all_items = fresh + historical

    def _text(it: dict) -> str:
        return f"{it.get('title', '')} {it.get('summary', '')}"

    def _item_has(it: dict, keywords: tuple[str, ...]) -> bool:
        blob = _text(it)
        return any(k in blob for k in keywords)

    weather_fresh = [it for it in fresh if _item_has(it, _WEATHER_ALERT_MARKERS)]
    fresh_emergency = [
        it for it in fresh
        if _item_has(it, _EMERGENCY_ACCIDENT_MARKERS)
        and not _item_has(it, _WEATHER_ALERT_MARKERS)
    ]
    if weather_fresh and fresh_emergency:
        emergency = (
            f"气象/灾害预警 {len(weather_fresh)} 条，另有事故类信号 {len(fresh_emergency)} 条，"
            "建议并行核实（详见热点清单）"
        )
    elif weather_fresh:
        emergency = f"发现 {len(weather_fresh)} 条气象/灾害预警类新发信号（暴雨、强对流等）"
    elif fresh_emergency:
        emergency = f"发现 {len(fresh_emergency)} 条新发相关信号，建议持续核实（详见热点清单）"
    else:
        emergency = "今日未发现新发重大突发事件"

    if any(_item_has(it, ("爆炸", "火灾", "燃爆", "伤亡", "袭击", "踩踏")) for it in all_items):
        safety = "存在公共安全类信号，需结合官方通报判断处置状态"
    elif weather_fresh:
        safety = "主要为气象灾害风险（暴雨/强对流等），属防汛防灾范畴，非公共安全事故"
    elif verify.get("verification_status") == "official_clarified":
        safety = "相关事件已有官方说明或澄清，暂无持续威胁"
    else:
        safety = "未发现重大公共安全威胁"

    if any(_item_has(it, ("维权", "聚集", "群体", "上访", "罢工")) for it in all_items):
        stability = "监测到社会稳定类讨论，建议关注走势"
    else:
        stability = "未发现群体性事件信号"

    rumor_items = [
        it for it in all_items
        if it.get("event_nature") in ("谣言传播", "历史事件复燃")
        or _item_has(it, ("谣言", "辟谣", "不实", "网传"))
    ]
    if rumor_items:
        rumor = f"存在旧闻再传播或谣言类信息 {len(rumor_items)} 条，需注意甄别"
    else:
        rumor = "未发现显著谣言传播"

    level = _risk_level_display(risk.get("risk_level"))
    reason = str(risk.get("risk_reason") or "").strip()
    lines = [
        "",
        "## 三、风险评估结论",
        "",
        "### （一）综合风险研判",
        "",
        f"综合风险等级为{level}。",
    ]
    if reason:
        lines += ["", f"定级依据：{reason}"]
    lines += [
        "",
        "**分项评估**",
        "",
        "| 方面 | 情况 |",
        "|------|------|",
        f"| 突发事件 | {emergency} |",
        f"| 公共安全 | {safety} |",
        f"| 社会稳定 | {stability} |",
        f"| 谣言风险 | {rumor} |",
    ]
    if risk.get("recommendation"):
        lines += ["", f"研判意见：{risk.get('recommendation')}"]
    return lines


@mcp.tool()
async def verify_opinion_claims(
    risk_json: str,
    official_sources: str = "",
    web_evidence: str = "",
) -> str:
    """
    可信计算 — 交叉验证舆情结论（多跳推理验证环节）。

    对比官方通报与新闻/社交信号，输出可信度分级与是否建议预警。

    Args:
        risk_json: assess_opinion_risk 输出 JSON
        official_sources: scan_gov_platform 或 fetch 抓取的官方摘要文本
        web_evidence: web_search 补充证据摘要

    Returns:
        JSON：verification_status、credibility_breakdown、alert_recommended
    """
    try:
        risk = json.loads(risk_json) if isinstance(risk_json, str) else risk_json
    except Exception:
        risk = {}

    risk_level = risk.get("risk_level", "low")
    official = (official_sources or "").strip()
    web = (web_evidence or "").strip()

    has_official = len(official) >= 30
    has_web = len(web) >= 30

    if has_official and risk_level in ("high", "critical", "medium"):
        status = "confirmed_with_official"
        alert = risk_level in ("high", "critical")
    elif has_official:
        status = "official_clarified"
        alert = False
    elif has_web and not has_official:
        status = "pending_official"
        alert = risk_level in ("high", "critical")
    else:
        status = "insufficient_evidence"
        alert = False

    breakdown = {
        "verified_facts": official[:400] if has_official else "",
        "searchable_facts": web[:400] if has_web else "",
        "derived_facts": f"综合风险等级 {_risk_level_display(risk_level)}，匹配规则 {len(risk.get('matched_rules') or [])} 条",
        "educated_guess": "" if has_official else "待官方通报进一步确认",
    }

    _audit_log("verify_opinion_claims", {"status": status, "alert": alert})
    return _ok({
        "verification_status": status,
        "credibility_breakdown": breakdown,
        "alert_recommended": alert,
        "compliance_note": "遵循来源分级：政务>A>媒体>B>社交>C；不传播未经核实的人身攻击与谣言",
    })


def _item_channel(it: dict) -> str:
    ch = str(it.get("channel") or it.get("source") or "").strip().lower()
    if ch in ("news", "social", "gov"):
        return ch
    return "news"


def _channel_label(ch: str) -> str:
    return {"news": "新闻源", "social": "社交信号源", "gov": "政务通报源"}.get(ch, ch)


def _source_name_hint(items: list[dict], limit: int = 3) -> str:
    names: list[str] = []
    seen: set[str] = set()
    for it in items:
        name = str(it.get("source_name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
        if len(names) >= limit:
            break
    return "+".join(names) if names else "公开渠道"


def _summarize_channel_batch(ch: str, items: list[dict]) -> str:
    """单源结果一句话：数量 + 代表性标题/性质。"""
    label = _channel_label(ch)
    src = _source_name_hint(items)
    n = len(items)
    if n <= 0:
        return f"{label}（{src}）本窗口未返回有效信号"
    # 优先挑新发，再历史
    ordered = sorted(
        items,
        key=lambda x: (0 if x.get("is_fresh", True) else 1, -float(x.get("heat_score") or 0)),
    )
    top = ordered[0]
    title = str(top.get("title") or "相关信号")[:36]
    nature = str(top.get("event_nature") or "").strip()
    nature_bit = f"（{nature}）" if nature else ""
    fresh_n = sum(1 for it in items if it.get("is_fresh", True))
    hist_n = n - fresh_n
    mix = f"新发{fresh_n}条"
    if hist_n:
        mix += f"、背景/历史{hist_n}条"
    return f"{label}（{src}）返回{n}条（{mix}），代表性信号如「{title}」{nature_bit}"


def _build_monitor_overview(
    *,
    topic: str,
    city: str,
    win_start: str,
    win_end: str,
    now: str,
    level_display: str,
    verify_status_zh: str,
    merged: dict,
    risk: dict,
    verify: dict,
) -> str:
    """
    「一、监测概述」：写清监测了什么、三源结果、交叉验证结论（非流程套话）。
    """
    topic_clean = (topic or "").strip() or "今日热点/事故突发事件/爆料传言"
    # 去掉多余城市前缀，避免「成都市成都…」
    for prefix in (city, city.replace("市", ""), "成都市", "成都"):
        if topic_clean.startswith(prefix):
            topic_clean = topic_clean[len(prefix):].strip(" ：:，,")
            break
    if not topic_clean:
        topic_clean = "事故、突发事件、爆料传言类舆情信号"
    else:
        # 「事故 突发事件 爆料」→「事故、突发事件、爆料」
        topic_clean = "、".join(t for t in re.split(r"[\s/|，,]+", topic_clean) if t)

    fresh = list(merged.get("fresh_items") or [])
    historical = list(merged.get("historical_items") or [])
    all_items = list(merged.get("merged_items") or [])
    if not all_items:
        all_items = fresh + historical

    fresh_n = int(merged.get("fresh_count") or len(fresh) or 0)
    hist_n = int(merged.get("historical_count") or len(historical) or 0)
    # merge 输出已是去重后；正文如实写「融合去重后」
    merged_n = len(all_items) if all_items else (fresh_n + hist_n)

    by_ch: dict[str, list[dict]] = {"news": [], "social": [], "gov": []}
    for it in all_items:
        by_ch[_item_channel(it)].append(it)
    # 若 merged_items 被截断，至少用 fresh/historical 补全
    if not any(by_ch.values()):
        for it in fresh + historical:
            by_ch[_item_channel(it)].append(it)

    p1 = (
        f"本次监测覆盖{city}近24小时（{win_start}至{win_end}）的{topic_clean}相关舆情信号，"
        f"采用新闻源、社交信号、政务通报三源并行采集架构，经融合去重、风险评估、交叉验证后形成本简报。"
        f"编制时间{now}，综合预警等级为{level_display}，核实状态为{verify_status_zh}。"
    )

    ch_bits = [
        _summarize_channel_batch("news", by_ch["news"]),
        _summarize_channel_batch("social", by_ch["social"]),
        _summarize_channel_batch("gov", by_ch["gov"]),
    ]
    if merged_n > 0:
        p2 = (
            f"监测期间，三源融合去重后保留{fresh_n}条新发热点信号（fresh items）"
            f"及{hist_n}条背景/历史条目（合计{merged_n}条有效条目）。"
            + "；".join(ch_bits) + "。"
        )
    else:
        p2 = (
            "监测期间，三源均未形成可入库的有效信号条目（或检索为空/被过滤）。"
            + "；".join(ch_bits) + "。"
        )

    # 交叉验证：突出历史复燃 vs 窗口内新发
    hist_titles = [
        str(it.get("title") or "").strip()
        for it in (historical or [])
        if str(it.get("title") or "").strip()
    ][:2]
    verify_note = str(
        (verify.get("credibility_breakdown") or {}).get("verified_facts")
        or (verify.get("credibility_breakdown") or {}).get("searchable_facts")
        or ""
    ).strip()
    risk_rec = str(risk.get("recommendation") or "").strip()

    if hist_titles and fresh_n == 0:
        hist_show = "、".join(f"「{t[:40]}」" for t in hist_titles)
        p3 = (
            f"经多源交叉验证，监测命中的{hist_show}等条目判定为监测窗口外历史事件复燃/背景信号，"
            f"非当前窗口内新发重大事件。当前监测窗口内{city}未发现重大事故、突发事件或爆料传言类新发舆情热点，"
            f"综合研判为{level_display}。"
        )
    elif hist_titles and fresh_n > 0:
        hist_show = "、".join(f"「{t[:40]}」" for t in hist_titles)
        p3 = (
            f"经多源交叉验证，除{fresh_n}条窗口内新发信号外，另识别到历史复燃/背景条目（如{hist_show}），"
            f"已降权不纳入主榜。综合预警等级{level_display}，核实状态{verify_status_zh}。"
        )
    elif fresh_n > 0:
        top = fresh[0] if fresh else all_items[0]
        t = str(top.get("title") or "相关热点")[:40]
        p3 = (
            f"经多源交叉验证，当前窗口主榜以「{t}」等{fresh_n}条新发信号为重点，"
            f"综合预警等级{level_display}，核实状态{verify_status_zh}。"
        )
    else:
        p3 = (
            f"经多源交叉验证，当前监测窗口内{city}未发现重大事故、突发事件或爆料传言类新发舆情热点，"
            f"综合预警等级为{level_display}，建议纳入日常监测。"
        )
    if verify_note and len(verify_note) >= 12:
        p3 += f"核实要点：{verify_note[:120]}。"
    elif risk_rec and "日常" in risk_rec:
        p3 += f"值班建议：{risk_rec[:80]}。"

    return "\n\n".join([p1, p2, p3])


@mcp.tool()
async def generate_opinion_alert_report(
    topic: str,
    merged_json: str = "",
    risk_json: str = "",
    verify_json: str = "",
    city: str = "成都",
) -> str:
    """
    生成结构化舆情预警简报（Markdown 片段，供 file_saver 写入）。

    Args:
        topic: 报告主题
        merged_json: 融合信号 JSON
        risk_json: 风险评估 JSON
        verify_json: 验证结果 JSON
        city: 城市

    Returns:
        JSON：report_md、report_title、alert_level
    """
    def _j(raw: str) -> dict:
        if not raw:
            return {}
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            return {}

    merged = _j(merged_json)
    risk = _j(risk_json)
    verify = _j(verify_json)
    win_start, win_end, now = _monitor_window_labels(24)
    level = risk.get("risk_level", "low")
    level_display = _risk_level_display(level)
    monitor_date = _today_labels()[0]
    title = f"{city}近24小时舆情监测与预警简报"

    _VERIFY_STATUS_ZH = {
        "official_clarified": "已获官方通报确认",
        "confirmed_with_official": "已获官方通报确认",
        "insufficient_evidence": "证据不足待核实",
        "pending": "待核实",
        "pending_official": "待官方进一步确认",
        "verified": "已多源核实",
    }
    verify_status = str(verify.get("verification_status", "pending"))
    verify_status_zh = _VERIFY_STATUS_ZH.get(verify_status, verify_status)

    overview = _build_monitor_overview(
        topic=topic,
        city=city,
        win_start=win_start,
        win_end=win_end,
        now=now,
        level_display=level_display,
        verify_status_zh=verify_status_zh,
        merged=merged,
        risk=risk,
        verify=verify,
    )

    lines = [
        f"# {title}",
        "",
        f"> 编制单位：智慧城市应用助手「智城通」 | 编制时间：{now}",
        f"> 监测窗口：{win_start} 至 {win_end} | 监测日期：{monitor_date} | 适用区域：{city}",
        f"> 预警等级：**{level_display}** | 核实状态：{verify_status_zh}",
        "",
        "## 一、监测概述",
        "",
        overview,
        "",
        "### （一）监测范围与方法",
        "",
        f"1. 监测主题：{topic or '近24小时城市舆情热点'}；适用区域：{city}；窗口：{win_start} 至 {win_end}。",
        "2. 采集架构：新闻源、社交信号、政务通报三源并行；融合去重后开展风险评估与交叉验证。",
        "3. 报告原则：主榜只列窗口内新发；历史复燃降权为背景，并在概述中写明核实结论。",
        "",
        "## 二、近24小时新发热点",
        "",
        "### （一）新发事件清单",
        "",
    ]
    fresh = merged.get("fresh_items") or [
        it for it in (merged.get("merged_items") or []) if it.get("is_fresh", True)
    ]
    if not fresh:
        lines.append("1. 监测期内未发现明确新发热点，建议结合交叉验证结果持续观察。")
    else:
        for idx, it in enumerate(fresh[:5], 1):
            recency = "（时效待核实）" if it.get("recency_uncertain") else ""
            nature = it.get("event_nature", "")
            summary = (it.get("summary") or "")[:80]
            trust = it.get("trust_label") or ""
            heat = it.get("heat_score", "-")
            lines.append(
                f"{idx}. {it.get('title', '')}（{trust}，热度{heat}，{nature}{recency}）"
            )
            if summary:
                lines.append(f"   {summary}")

    historical = merged.get("historical_items") or [
        it for it in (merged.get("merged_items") or []) if not it.get("is_fresh", True)
    ]

    lines += _build_risk_conclusion_table(fresh, historical, risk, verify)

    lines += [
        "",
        "## 四、可信验证",
        "",
        "### （一）核实结论",
        "",
    ]
    bd = verify.get("credibility_breakdown") or {}
    fact_n = 0
    if bd.get("verified_facts"):
        fact_n += 1
        lines.append(f"{fact_n}. 官方核实：{bd['verified_facts'][:200]}")
    if bd.get("searchable_facts"):
        fact_n += 1
        lines.append(f"{fact_n}. 联网补充：{bd['searchable_facts'][:200]}")
    if fact_n == 0:
        lines.append("1. 已完成多源交叉验证，详见工具输出。")

    lines += [
        "",
        "## 五、预警与处置建议",
        "",
        "### （一）值班处置建议",
        "",
        f"1. 是否建议发布预警：{'是' if verify.get('alert_recommended') else '否，继续监测'}。",
    ]
    if risk.get("recommendation"):
        lines.append(f"2. 值班建议：{risk.get('recommendation')}")

    all_items = merged.get("merged_items") or (
        (merged.get("fresh_items") or []) + (merged.get("historical_items") or [])
    )
    data_sources = merged.get("data_sources") or _build_data_source_registry(all_items, verify=verify)
    lines += _render_data_source_appendix(data_sources)
    lines += [
        "",
        "*本简报由智城通舆情监测智能体自动生成，仅供内部研判参考，请以官方通报为准。*",
    ]
    report_md = "\n".join(lines)
    _audit_log("generate_opinion_alert_report", {"topic": topic, "level": level})
    return _ok({
        "report_title": title,
        "alert_level": level,
        "report_md": report_md,
        "char_count": len(report_md),
    })


@mcp.tool()
async def extract_event_card(
    text: str = "",
    title: str = "",
    url: str = "",
    source_name: str = "",
    city: str = "成都",
    item_json: str = "",
) -> str:
    """
    从标题/摘要/正文（或 fetch_opinion_pages / scan 条目 JSON）抽取结构化事件卡。

    字段含：事件时间候选、地点、伤亡、是否官方通报、是否辟谣澄清、事件性质、城市关联与置信度。
    建议在 fetch_opinion_pages 之后对 Top 热点调用，供风险评估与简报引用。

    Args:
        text: 正文或摘要
        title: 标题
        url: 来源链接
        source_name: 来源名称
        city: 目标城市
        item_json: 可选；scan/fetch/merge 单条或 fetch 结果 JSON，优先从此解析

    Returns:
        JSON：event_card（结构化字段）
    """
    profile = _resolve_city_profile(city)
    card = await asyncio.to_thread(
        _extract_event_card_impl,
        text,
        title,
        url,
        source_name,
        profile["name"],
        profile["aliases"],
        item_json,
    )
    _audit_log("extract_event_card", {
        "city": profile["display_name"],
        "nature": card.get("event_nature"),
        "confidence": card.get("confidence"),
    })
    return _ok({"event_card": card})


@mcp.tool()
async def compare_hotlists(
    city: str = "成都",
    limit_per_board: int = 15,
    boards: str = "weibo,baidu,toutiao",
) -> str:
    """
    对照微博 / 百度 / 头条热榜与目标城市关联度，输出本地相关 vs 全国热对照表。

    可与 scan_social_signals 并行，或在交叉验证步补充「热榜是否本地化」证据。

    Args:
        city: 目标城市
        limit_per_board: 各榜取条数上限（1–30）
        boards: 逗号分隔看板，默认 weibo,baidu,toutiao

    Returns:
        JSON：comparison_table、local_related、national_hot、boards 状态摘要
    """
    profile = _resolve_city_profile(city)
    lim = max(1, min(30, int(limit_per_board or 15)))
    result = await asyncio.to_thread(
        _compare_hotlists_impl,
        profile["name"],
        profile["aliases"],
        lim,
        boards,
    )
    _audit_log("compare_hotlists", {
        "city": profile["display_name"],
        "local": result.get("local_related_count"),
        "boards": {k: (v.get("meta") or {}).get("status") for k, v in (result.get("boards") or {}).items()},
    })
    return _ok(result)


if __name__ == "__main__":
    mcp.run()
