# -*- coding: utf-8 -*-
"""DeepSeek Search / Fetch 原始 JSON API。

文档：https://api-docs.deepseek.com/guides/search/
  POST https://api.deepseek.com/v1/tools/search
  POST https://api.deepseek.com/v1/tools/fetch
鉴权与对话共用 DEEPSEEK_API_KEY / DSZ_KEY。
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_DEFAULT_BASE = "https://api.deepseek.com"
_UA = "AgentForge-DeepSeekTools/1.0"


def deepseek_api_key() -> str:
    return (
        os.getenv("DSZ_KEY")
        or os.getenv("DEEPSEEK_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()


def deepseek_tools_base() -> str:
    return (
        os.getenv("DEEPSEEK_TOOLS_BASE")
        or os.getenv("DEEPSEEK_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or _DEFAULT_BASE
    ).strip().rstrip("/")


def deepseek_search_enabled() -> bool:
    """默认有 key 即启用；可用 DEEPSEEK_SEARCH=0 关闭。"""
    flag = (os.getenv("DEEPSEEK_SEARCH") or "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    return bool(deepseek_api_key())


def _post_json(path: str, body: Dict[str, Any], *, timeout: float = 30.0) -> Dict[str, Any]:
    key = deepseek_api_key()
    if not key:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY / DSZ_KEY，无法调用 DeepSeek Search/Fetch")
    base = deepseek_tools_base()
    url = base + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            detail = str(e)
        raise RuntimeError(f"DeepSeek {path} HTTP {e.code}: {detail}") from e
    except Exception as e:
        raise RuntimeError(f"DeepSeek {path} 请求失败: {e}") from e
    try:
        out = json.loads(raw or "{}")
    except json.JSONDecodeError as e:
        raise RuntimeError(f"DeepSeek {path} 返回非 JSON") from e
    if isinstance(out, dict) and isinstance(out.get("error"), dict):
        err = out["error"]
        raise RuntimeError(str(err.get("message") or err))
    return out if isinstance(out, dict) else {"raw": out}


def search(
    query: str,
    *,
    count: int = 10,
    need_content: bool = False,
    ori_question: str = "",
    localization: str = "",
    timeout: float = 30.0,
) -> List[Dict[str, Any]]:
    """联网搜索，返回 results 列表（title/url/snippet/summary/...）。"""
    q = (query or "").strip()
    if not q:
        return []
    # API：1–128 Unicode chars
    q = q[:128]
    body: Dict[str, Any] = {
        "query": q,
        "count": max(1, min(50, int(count or 10))),
        "need_content": bool(need_content),
    }
    oq = (ori_question or "").strip()[:128]
    if oq:
        body["ori_question"] = oq
    loc = (localization or "").strip()
    if loc:
        body["localization"] = loc
    data = _post_json("/v1/tools/search", body, timeout=timeout)
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "").strip()
        title = str(row.get("title") or "").strip()
        if not url and not title:
            continue
        out.append(
            {
                "title": title,
                "url": url,
                "snippet": str(row.get("snippet") or "").strip(),
                "summary": str(row.get("summary") or "").strip(),
                "content": str(row.get("content") or "").strip(),
                "site_name": row.get("site_name"),
                "date": row.get("date"),
                "authority": row.get("authority"),
                "rerank_score": row.get("rerank_score"),
                "source": "DeepSeek Search",
            }
        )
    return out


def fetch(url: str, *, timeout: float = 45.0) -> Dict[str, Any]:
    """抓取单页，返回 {title, content}（Markdown）。"""
    u = (url or "").strip()
    if not u.startswith("http://") and not u.startswith("https://"):
        raise ValueError("url 须为 http(s)")
    if len(u) > 8192:
        raise ValueError("url 过长")
    data = _post_json("/v1/tools/fetch", {"url": u}, timeout=timeout)
    return {
        "ok": True,
        "url": u,
        "title": str(data.get("title") or "").strip(),
        "content": str(data.get("content") or "").strip(),
        "source": "DeepSeek Fetch",
    }


def search_as_tavily_hits(
    query: str,
    *,
    max_results: int = 8,
    timeout: float = 30.0,
) -> List[Dict[str, Any]]:
    """映射为 tavily_search 兼容结构，便于现有深度搜索 / 资讯链路复用。"""
    if not deepseek_search_enabled():
        return []
    try:
        rows = search(query, count=max_results, need_content=False, timeout=timeout)
    except Exception as e:
        logger.warning("DeepSeek search fallback failed: %s", e)
        return []
    hits: List[Dict[str, Any]] = []
    for r in rows:
        score = r.get("rerank_score")
        try:
            sc = float(score) / 3.0 if score is not None else 0.5
        except (TypeError, ValueError):
            sc = 0.5
        hits.append(
            {
                "title": r.get("title") or "",
                "url": r.get("url") or "",
                "snippet": (r.get("summary") or r.get("snippet") or "")[:400],
                "score": max(0.0, min(1.0, sc)),
                "published_date": str(r.get("date") or "").strip(),
                "provider": "deepseek",
            }
        )
    return hits
