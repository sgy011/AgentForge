"""Tavily Search 统一调用：双 key 轮换 + 降耗 + 额度熔断。

HTTP 432 = 套餐额度用尽。支持：
  TAVILY_API_KEY=当前主 key
  TAVILY_API_KEY_ALT=备用 key（每月轮换时互换即可）
单 key 432 后自动切备用；全部耗尽才全局熔断。
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any

import httpx

from vendor.cosight.cosight_app.common.logger_util import logger

_API_URL = "https://api.tavily.com/search"
_lock = threading.Lock()
_circuit_until = 0.0
_last_error = ""
# key 指纹 -> 冷却截止时间（单 key 额度耗尽）
_key_cooldown: dict[str, float] = {}
_active_idx = 0

_DEFAULT_COOLDOWN_SEC = 1800


def _key_fp(key: str) -> str:
    return f"{key[:12]}…{key[-4:]}" if len(key) > 20 else key[:8]


def _api_keys() -> list[str]:
    """主 key + 备用 key；去重保序。"""
    primary = (os.getenv("TAVILY_API_KEY") or "").strip()
    alt = (os.getenv("TAVILY_API_KEY_ALT") or "").strip()
    multi = (os.getenv("TAVILY_API_KEYS") or "").strip()
    keys: list[str] = []
    if primary:
        keys.append(primary)
    if alt and alt not in keys:
        keys.append(alt)
    if multi:
        for part in multi.split(","):
            k = part.strip()
            if k and k not in keys:
                keys.append(k)
    return keys


def _search_depth() -> str:
    raw = (os.getenv("TAVILY_SEARCH_DEPTH") or "basic").strip().lower()
    return raw if raw in ("basic", "advanced") else "basic"


def _cooldown_sec() -> int:
    try:
        return max(60, int(os.getenv("TAVILY_QUOTA_COOLDOWN") or _DEFAULT_COOLDOWN_SEC))
    except ValueError:
        return _DEFAULT_COOLDOWN_SEC


def tavily_circuit_open() -> bool:
    if time.time() < _circuit_until:
        return True
    # 只要还有未冷却的 key，就不算全局熔断
    return len(_available_keys()) == 0 and len(_api_keys()) > 0


def _available_keys() -> list[str]:
    now = time.time()
    keys = _api_keys()
    return [k for k in keys if _key_cooldown.get(_key_fp(k), 0) <= now]


def tavily_circuit_remaining_sec() -> int:
    if time.time() < _circuit_until:
        return max(0, int(_circuit_until - time.time()))
    avail = _available_keys()
    if avail:
        return 0
    now = time.time()
    ends = [_key_cooldown.get(_key_fp(k), 0) for k in _api_keys()]
    ends = [e for e in ends if e > now]
    return max(0, int(min(ends) - now)) if ends else 0


def tavily_last_error() -> str:
    return _last_error


def _cooldown_key(api_key: str, reason: str, status: int | None = None) -> None:
    global _last_error, _circuit_until, _active_idx
    cool = _cooldown_sec()
    fp = _key_fp(api_key)
    with _lock:
        _key_cooldown[fp] = time.time() + cool
        _last_error = reason
        keys = _api_keys()
        # 切到下一可用 key
        for i, k in enumerate(keys):
            if _key_cooldown.get(_key_fp(k), 0) <= time.time():
                _active_idx = i
                break
        if not _available_keys():
            _circuit_until = time.time() + cool
    logger.warning(
        "Tavily key %s cooldown %ss (status=%s): %s. "
        "将自动尝试备用 key；全部耗尽则跳过 Tavily。",
        fp,
        cool,
        status,
        reason,
    )


def _trip_all(reason: str, status: int | None = None) -> None:
    global _circuit_until, _last_error
    cool = _cooldown_sec()
    with _lock:
        _circuit_until = time.time() + cool
        _last_error = reason
        now = time.time()
        for k in _api_keys():
            _key_cooldown[_key_fp(k)] = now + cool
    logger.warning(
        "Tavily ALL keys circuit OPEN for %ss (status=%s): %s",
        cool,
        status,
        reason,
    )


def reset_tavily_circuit() -> None:
    global _circuit_until, _last_error, _active_idx
    with _lock:
        _circuit_until = 0.0
        _last_error = ""
        _key_cooldown.clear()
        _active_idx = 0


def _deepseek_search_fallback(query: str, max_results: int = 8) -> list[dict[str, Any]]:
    """Tavily 不可用或空结果时，用 DeepSeek Search 补位（同 key 体系）。"""
    try:
        from services.deepseek_tools_api import search_as_tavily_hits

        hits = search_as_tavily_hits(query, max_results=max_results) or []
        if hits:
            logger.info(
                "DeepSeek Search fallback: %s hits for %r",
                len(hits),
                (query or "")[:80],
            )
        return hits
    except Exception as e:
        logger.warning("DeepSeek Search fallback error: %s", e)
        return []


def tavily_search(
    query: str,
    *,
    max_results: int = 8,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    days: int | None = None,
    include_images: bool = False,
    topic: str | None = None,
    timeout: float = 20.0,
    proxy: str | None = None,
) -> list[dict[str, Any]]:
    """同步搜索。主 key 额度耗尽自动切备用；全部熔断则 DeepSeek Search 补位。"""
    keys = _available_keys()
    if not keys:
        if _api_keys():
            logger.debug(
                "Tavily skipped (all keys cooling, %ss left)",
                tavily_circuit_remaining_sec(),
            )
        return _deepseek_search_fallback(query, max_results)

    payload: dict[str, Any] = {
        "query": query,
        "max_results": max(1, min(20, int(max_results))),
        "search_depth": _search_depth(),
        "include_answer": False,
        "include_images": bool(include_images),
    }
    if days is not None:
        payload["days"] = max(1, min(365, int(days)))
    if include_domains:
        payload["include_domains"] = include_domains
    if exclude_domains:
        payload["exclude_domains"] = exclude_domains
    if topic:
        payload["topic"] = topic

    # 从当前 active 起轮询
    ordered = keys[:]
    with _lock:
        global _active_idx
        all_keys = _api_keys()
        if all_keys:
            start = _active_idx % len(all_keys)
            rotated = all_keys[start:] + all_keys[:start]
            ordered = [k for k in rotated if k in keys] or keys

    last_err = ""
    for api_key in ordered:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        try:
            with httpx.Client(timeout=timeout, proxy=proxy) as client:
                resp = client.post(_API_URL, headers=headers, json=payload)
        except Exception as e:
            last_err = str(e)
            logger.warning("tavily request failed (%s): %s", _key_fp(api_key), e)
            continue

        if resp.status_code in (432, 433):
            try:
                detail = resp.json().get("detail") or {}
                err = detail.get("error") if isinstance(detail, dict) else str(detail)
            except Exception:
                err = resp.text[:200]
            _cooldown_key(api_key, err or f"HTTP {resp.status_code}", resp.status_code)
            continue

        if resp.status_code == 401:
            _cooldown_key(api_key, "Unauthorized: invalid API key", 401)
            continue

        if resp.status_code == 429:
            _cooldown_key(api_key, "rate limited (429)", 429)
            # 429 用较短冷却：覆盖写入
            with _lock:
                _key_cooldown[_key_fp(api_key)] = time.time() + 60
            continue

        try:
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            last_err = str(e)
            logger.warning(
                "tavily search failed (%s): %s body=%s",
                _key_fp(api_key),
                e,
                resp.text[:200],
            )
            continue

        # 成功：记住当前 key
        with _lock:
            all_keys = _api_keys()
            if api_key in all_keys:
                _active_idx = all_keys.index(api_key)

        out: list[dict[str, Any]] = []
        for item in data.get("results") or []:
            out.append({
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": (item.get("content") or "")[:400],
                "score": item.get("score", 0),
                # topic="news" 时 Tavily 返回发布日期（RFC 2822），
                # 供「今日动态」做新鲜度过滤与排序（2026-10-12 新增）
                "published_date": item.get("published_date") or "",
                "images": data.get("images") or [],
                "provider": "tavily",
            })
        if out:
            return out
        # 成功但空结果：再用 DeepSeek 补一次
        fb = _deepseek_search_fallback(query, max_results)
        if fb:
            return fb
        return out

    if not _available_keys():
        _trip_all(last_err or "all Tavily keys exhausted", 432)
    return _deepseek_search_fallback(query, max_results)
