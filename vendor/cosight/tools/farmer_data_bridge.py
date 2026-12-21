# -*- coding: utf-8 -*-
"""智城通数据桥接层 — MCP 子进程复用 farmer_api 中的政策检索等逻辑。"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent

os.environ.setdefault("FARMER_MCP_LITE", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)


def _ensure_import_path() -> None:
    root = str(ROOT)
    deep = str(ROOT / "cosight_server" / "deep_research")
    for p in (root, deep):
        if p not in sys.path:
            sys.path.insert(0, p)


def _web_search_subsidy(query: str, max_results: int = 3) -> dict:
    """政策专用快速搜索：Bing+搜狗并行。"""
    _ensure_import_path()
    import concurrent.futures
    from routers.farmer_api import _search_bing, _search_sogou

    all_results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            pool.submit(_search_bing, query, max_results): "Bing",
            pool.submit(_search_sogou, query, max_results): "Sogou",
        }
        try:
            for fut in concurrent.futures.as_completed(futures, timeout=18):
                try:
                    _, res = fut.result()
                    all_results.extend(res)
                except Exception:
                    pass
        except concurrent.futures.TimeoutError:
            pass

    seen = set()
    deduped = []
    for r in all_results:
        url = r.get("url", "")
        if url and url not in seen and r.get("title"):
            seen.add(url)
            deduped.append(r)
    if deduped:
        return {"ok": True, "data": {"results": deduped[:max_results], "engine": "Bing+Sogou"}}
    return {"ok": False, "error": "搜索无结果"}


def _fetch_page_text(url: str, max_chars: int = 2500, timeout_sec: int = 12) -> dict:
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

    def _run() -> dict:
        try:
            resp = httpx.get(
                url,
                headers={"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"},
                timeout=timeout_sec,
                verify=False,
                follow_redirects=True,
            )
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "nav", "footer", "header"]):
                tag.decompose()
            text = re.sub(r"\s+", " ", soup.get_text(separator=" ", strip=True))
            return {"ok": True, "data": {"text": text[:max_chars], "url": url}}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(_run)
        try:
            return fut.result(timeout=timeout_sec + 2)
        except FuturesTimeout:
            return {"ok": False, "error": f"抓取超时（>{timeout_sec}s）"}


def search_agri_subsidy_policy(query: str, province: str = None, city: str = None) -> dict:
    """检索惠民/政务政策：搜索 + 抓取 gov.cn 权威页面摘要。"""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

    timeout_sec = int(os.getenv("FARMER_SUBSIDY_SEARCH_TIMEOUT", "45"))

    def _run():
        return _search_policy_impl(query, province, city)

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(_run)
        try:
            return fut.result(timeout=timeout_sec)
        except FuturesTimeout:
            return {
                "ok": False,
                "error": f"政策检索超时（>{timeout_sec}s），请缩小关键词后重试",
                "query": query,
            }


def _search_policy_impl(query: str, province: str = None, city: str = None) -> dict:
    try:
        from datetime import datetime
        year_hint = f"{datetime.now().year}年"
    except Exception:
        year_hint = ""

    parts = [p for p in (province, city, query, year_hint, "政策") if p]
    search_q = " ".join(parts)
    search_res = _web_search_subsidy(search_q, max_results=3)
    if not search_res.get("ok"):
        return {"ok": False, "error": search_res.get("error", "搜索失败"), "query": search_q}

    results = search_res.get("data", {}).get("results", [])
    snippets = []
    fetched = []
    max_fetch = int(os.getenv("FARMER_SUBSIDY_MAX_FETCH", "1"))
    fetch_budget = max_fetch
    for r in results[:3]:
        url = r.get("url", "")
        title = r.get("title", "")
        snippet = r.get("snippet", "")
        snippets.append({"title": title, "url": url, "snippet": snippet})
        if fetch_budget <= 0 or not url:
            continue
        if not any(dom in url for dom in ("gov.cn", "12345.", "zwfw")):
            continue
        fr = _fetch_page_text(url, max_chars=2500, timeout_sec=12)
        fetch_budget -= 1
        if fr.get("ok"):
            text = (fr.get("data") or {}).get("text", "")[:2000]
            fetched.append({"title": title, "url": url, "excerpt": text})
            break

    return {
        "ok": True,
        "query": search_q,
        "result_count": len(snippets),
        "snippets": snippets,
        "authority_pages": fetched,
        "note": "已含搜索摘要；正文仅抓取 1 条 gov.cn 权威页面。若需更多细节请指定政策类型。",
    }
