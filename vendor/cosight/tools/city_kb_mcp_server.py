#!/usr/bin/env python
# coding=utf-8
"""
成都市本地政务知识库 MCP — Word 语料 + ModelScope RAG

语料：data/city_kb/<city>/docs/成都市政务知识库.docx（合并单文档）
元数据：data/city_kb/<city>/meta.json（热线、政务中心、医院）
索引：data/city_kb/<city>/rag_index/

工具：
  - search_local_gov_kb
  - get_service_guide
  - list_service_topics
  - list_gov_service_centers
  - list_hospitals
"""
from __future__ import annotations

import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except Exception:
    pass

logging.basicConfig(level=logging.INFO, format="[%(asctime)s][city-kb][%(levelname)s] %(message)s")
logger = logging.getLogger("city-kb")

mcp = FastMCP("city-kb")

KB_ROOT = ROOT / "data" / "city_kb"

_CITY_ALIASES = {
    "成都": "chengdu",
    "成都市": "chengdu",
    "chengdu": "chengdu",
    "cd": "chengdu",
}

_DEFAULT_CITY = os.getenv("CITY_KB_DEFAULT_CITY", "chengdu").strip().lower()
# 在线 RAG 总超时（含 embedding）；超时后自动关键词回退，避免 Actor 挂死
_RAG_SEARCH_TIMEOUT = float(os.getenv("CITY_KB_RAG_TIMEOUT", "25") or "25")

_meta_cache: dict[str, dict] = {}
_articles_cache: dict[str, list[dict]] = {}
_rag_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="city-kb-rag")


def _resolve_city_code(city: str | None) -> str:
    raw = (city or _DEFAULT_CITY).strip().lower()
    return _CITY_ALIASES.get(raw, raw)


def _load_meta(city_code: str) -> dict:
    if city_code in _meta_cache:
        return _meta_cache[city_code]
    path = KB_ROOT / city_code / "meta.json"
    data: dict[str, Any] = {
        "city": city_code,
        "city_code": city_code,
        "hotline": "12345",
        "service_centers": [],
        "hospitals": [],
    }
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception as e:
            logger.warning("load meta failed %s: %s", path, e)
    _meta_cache[city_code] = data
    return data


def _load_articles(city_code: str, force: bool = False) -> list[dict]:
    if not force and city_code in _articles_cache:
        return _articles_cache[city_code]
    from tools.city_kb_word import load_docs_as_articles
    articles = load_docs_as_articles(city_code)
    _articles_cache[city_code] = articles
    return articles


def _has_kb(city_code: str) -> bool:
    docs = KB_ROOT / city_code / "docs"
    if docs.is_dir() and any(docs.glob("*.docx")):
        return True
    return False


def _article_result(art: dict, score: float) -> dict:
    return {
        "score": round(float(score), 4),
        "id": art.get("id"),
        "topic": art.get("topic"),
        "category": art.get("category"),
        "summary": art.get("summary"),
        "tags": art.get("tags"),
        "channels": art.get("channels"),
        "materials": art.get("materials"),
        "steps": art.get("steps"),
        "notes": art.get("notes"),
        "sources": art.get("sources"),
    }


def _format_guide(article: dict) -> dict:
    return {
        "id": article.get("id"),
        "topic": article.get("topic"),
        "category": article.get("category"),
        "summary": article.get("summary"),
        "materials": article.get("materials"),
        "channels": article.get("channels"),
        "steps": article.get("steps"),
        "notes": article.get("notes"),
        "sources": article.get("sources"),
        "content": article.get("content"),
    }


def _results_from_ranked(city_code: str, ranked: list[tuple[str, float]]) -> list[dict]:
    by_id = {str(a.get("id")): a for a in _load_articles(city_code)}
    out: list[dict] = []
    for aid, score in ranked:
        art = by_id.get(aid)
        if art:
            out.append(_article_result(art, score))
    return out


def _search_rag(city_code: str, query: str, limit: int = 5) -> list[dict]:
    from tools.kb_rag import search_article_ids

    ranked = search_article_ids(city_code, query, top_k=max(1, min(int(limit), 10)))
    return _results_from_ranked(city_code, ranked)


def _search_keyword(city_code: str, query: str, limit: int = 5) -> list[dict]:
    from tools.kb_rag import keyword_search_article_ids

    ranked = keyword_search_article_ids(
        _load_articles(city_code), query, top_k=max(1, min(int(limit), 10))
    )
    return _results_from_ranked(city_code, ranked)


def _guess_topic_id(query: str, articles: list[dict]) -> str | None:
    """查询含明确主题词时，映射到 article id，便于关键词也未命中时回退 get_service_guide。"""
    q = (query or "").strip()
    aliases = (
        (("居住证",), "residence_permit"),
        (("户口", "迁移", "落户"), "hukou_migration"),
        (("身份证",), "id_card_replace"),
        (("营业执照", "企业开办"), "business_license"),
        (("社保", "养老保险"), "social_security"),
        (("医保",), "medical_insurance"),
        (("公积金",), "housing_fund"),
    )
    ids = {str(a.get("id")) for a in articles}
    for keys, tid in aliases:
        if tid in ids and all(k in q for k in keys[:1]) and any(k in q for k in keys):
            return tid
    # 宽松：仅第一个关键词命中
    for keys, tid in aliases:
        if tid in ids and keys[0] in q:
            return tid
    return None


def search_local_gov_kb_sync(query: str, city: str = "成都", limit: int = 5) -> str:
    """同步检索（供 MCP 与智城通进程内原生工具共用，避免 stdio MCP 卡死）。"""
    code = _resolve_city_code(city)
    if not _has_kb(code):
        return json.dumps({
            "ok": False,
            "error": f"未找到城市知识库: {city}（code={code}）",
            "hint": f"请将办事指南 Word 放入 data/city_kb/{code}/docs/ 后执行 python tools/build_city_kb_rag.py --city {code}",
        }, ensure_ascii=False)

    meta = _load_meta(code)
    lim = max(1, min(int(limit), 10))
    mode = "rag"
    fallback_note = ""
    results: list[dict] = []

    try:
        fut = _rag_pool.submit(_search_rag, code, query, lim)
        results = fut.result(timeout=_RAG_SEARCH_TIMEOUT)
    except FuturesTimeout:
        logger.warning("RAG search timeout after %.1fs, fallback keyword", _RAG_SEARCH_TIMEOUT)
        mode = "keyword_fallback"
        fallback_note = f"RAG 超时（>{_RAG_SEARCH_TIMEOUT:.0f}s），已改用关键词检索。"
        try:
            fut.cancel()
        except Exception:
            pass
        results = _search_keyword(code, query, lim)
    except Exception as e:
        logger.warning("RAG search failed: %s; fallback keyword", e)
        mode = "keyword_fallback"
        fallback_note = f"RAG 失败（{e}），已改用关键词检索。"
        results = _search_keyword(code, query, lim)

    if not results and mode == "rag":
        kw = _search_keyword(code, query, lim)
        if kw:
            results = kw
            mode = "keyword_fallback"
            fallback_note = "RAG 无命中，已改用关键词检索。"

    if not results:
        tid = _guess_topic_id(query, _load_articles(code))
        if tid:
            art = next((a for a in _load_articles(code) if str(a.get("id")) == tid), None)
            if art:
                results = [_article_result(art, 0.5)]
                mode = "topic_fallback"
                fallback_note = (fallback_note + " " if fallback_note else "") + f"已按主题 {tid} 返回指南。"

    if not results:
        return json.dumps({
            "ok": False,
            "error": "本地库未命中（RAG/关键词均无结果）",
            "retrieval_mode": mode,
            "hint": "可改用 get_service_guide 或 list_service_topics；必要时 web_search 补充。",
            "fallback_note": fallback_note or None,
        }, ensure_ascii=False)

    note = "语料来自 Word（RAG）；具体时限与金额以官方最新公布为准，必要时 fetch 政务网页核实。"
    if fallback_note:
        note = fallback_note + " " + note

    return json.dumps({
        "ok": True,
        "city": meta.get("city", city),
        "city_code": code,
        "query": query,
        "retrieval_mode": mode,
        "result_count": len(results),
        "hotline": meta.get("hotline", "12345"),
        "online_portal": meta.get("online_portal"),
        "updated_at": meta.get("updated_at"),
        "results": results,
        "note": note,
    }, ensure_ascii=False, indent=2)


@mcp.tool()
async def search_local_gov_kb(query: str, city: str = "成都", limit: int = 5) -> str:
    """RAG 检索本地政务知识库（成都 Word 语料），返回办事主题、材料、渠道等结构化摘要。

    政务咨询、证件办理、医保社保、公积金等场景优先调用本工具；
    若无命中再使用 web_search / fetch 补充最新网页。
    RAG 超时或失败时自动关键词回退，保证尽快返回。

    Args:
        query: 市民问题或关键词，如「居住证办理」「医保报销」
        city: 城市名，默认成都（当前仅支持成都知识库）
        limit: 最多返回条数，默认 5
    """
    import asyncio

    # 禁止在 async 工具里同步阻塞事件循环（stdio MCP 会死锁）；整段检索丢到线程
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(search_local_gov_kb_sync, query, city, limit),
            timeout=_RAG_SEARCH_TIMEOUT + 10,
        )
    except asyncio.TimeoutError:
        logger.warning("search_local_gov_kb hard timeout, keyword-only fallback")
        code = _resolve_city_code(city)
        results = _search_keyword(code, query, max(1, min(int(limit), 10)))
        if not results:
            tid = _guess_topic_id(query, _load_articles(code))
            art = next((a for a in _load_articles(code) if str(a.get("id")) == tid), None) if tid else None
            if art:
                results = [_article_result(art, 0.5)]
        meta = _load_meta(code)
        return json.dumps({
            "ok": bool(results),
            "city": meta.get("city", city),
            "city_code": code,
            "query": query,
            "retrieval_mode": "keyword_fallback",
            "result_count": len(results),
            "results": results,
            "note": "检索硬超时，已返回关键词/主题回退结果。",
        }, ensure_ascii=False, indent=2)


def get_service_guide_sync(topic_id: str, city: str = "成都") -> str:
    code = _resolve_city_code(city)
    if not _has_kb(code):
        return json.dumps({"ok": False, "error": f"未找到城市知识库: {city}"}, ensure_ascii=False)

    meta = _load_meta(code)
    articles = _load_articles(code)
    tid = (topic_id or "").strip().lower()
    for art in articles:
        if str(art.get("id", "")).lower() == tid:
            return json.dumps({
                "ok": True,
                "city": meta.get("city"),
                "guide": _format_guide(art),
                "hotline": meta.get("hotline", "12345"),
            }, ensure_ascii=False, indent=2)

    return json.dumps({
        "ok": False,
        "error": f"未找到主题: {topic_id}",
        "available_ids": [a.get("id") for a in articles],
    }, ensure_ascii=False)


@mcp.tool()
async def get_service_guide(topic_id: str, city: str = "成都") -> str:
    """按主题 ID 获取完整办事指南（材料、步骤、渠道、注意事项）。

    Args:
        topic_id: 主题 ID，如 residence_permit、hukou_migration
        city: 城市名，默认成都
    """
    return get_service_guide_sync(topic_id, city)


@mcp.tool()
async def list_service_topics(city: str = "成都", category: str = None) -> str:
    """列出本地知识库可咨询的办事主题。

    Args:
        city: 城市名，默认成都
        category: 可选筛选，如「政务服务」「民生保障」
    """
    code = _resolve_city_code(city)
    if not _has_kb(code):
        return json.dumps({"ok": False, "error": f"未找到城市知识库: {city}"}, ensure_ascii=False)

    meta = _load_meta(code)
    topics = []
    cat_filter = (category or "").strip()
    for art in _load_articles(code):
        if cat_filter and cat_filter not in str(art.get("category", "")):
            continue
        topics.append({
            "id": art.get("id"),
            "topic": art.get("topic"),
            "category": art.get("category"),
            "summary": art.get("summary"),
            "tags": art.get("tags"),
        })
    return json.dumps({
        "ok": True,
        "city": meta.get("city"),
        "category_filter": category,
        "topics": topics,
    }, ensure_ascii=False, indent=2)


@mcp.tool()
async def list_gov_service_centers(city: str = "成都", district: str = None) -> str:
    """查询成都市政务服务中心列表（结构化地址与受理范围）。

    Args:
        city: 城市名，默认成都
        district: 可选区县，如「武侯区」「高新区」
    """
    code = _resolve_city_code(city)
    meta = _load_meta(code)
    centers = list(meta.get("service_centers") or [])
    dist = (district or "").strip()
    if dist:
        centers = [c for c in centers if dist in str(c.get("district", ""))]
    return json.dumps({
        "ok": True,
        "city": meta.get("city"),
        "district_filter": district,
        "centers": centers,
        "note": "地址与作息时间如有变更以各区官方公告为准；可结合 map_search_places 导航。",
    }, ensure_ascii=False, indent=2)


@mcp.tool()
async def list_hospitals(city: str = "成都", district: str = None, level: str = None) -> str:
    """查询成都市 curated 医院列表（含三甲示例）。

    Args:
        city: 城市名，默认成都
        district: 可选区县筛选
        level: 可选等级，如「三级甲等」
    """
    code = _resolve_city_code(city)
    meta = _load_meta(code)
    hospitals = list(meta.get("hospitals") or [])
    dist = (district or "").strip()
    lv = (level or "").strip()
    if dist:
        hospitals = [h for h in hospitals if dist in str(h.get("district", ""))]
    if lv:
        hospitals = [h for h in hospitals if lv in str(h.get("level", ""))]
    return json.dumps({
        "ok": True,
        "city": meta.get("city"),
        "hospitals": hospitals,
        "note": "完整医院名录与挂号请以卫健部门及医院官方渠道为准；可结合 map_search_places 查路线。",
    }, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    logger.info("city-kb MCP Server 启动 (default_city=%s mode=word+rag)", _DEFAULT_CITY)
    mcp.run(transport="stdio")
