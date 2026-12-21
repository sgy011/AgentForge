# -*- coding: utf-8 -*-
"""AI Wiki 点击 / 收藏互动：供周更「代表性」打分与阅读页展示。"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_CACHE: Optional[Dict[str, Any]] = None
_CACHE_SIG: Optional[tuple] = None

# 打分权重（并入周更 _item_quality_score）
CLICK_WEIGHT = 2.0
FAVORITE_WEIGHT = 18.0
ENGAGEMENT_CAP = 200.0


def _store_path() -> Path:
    try:
        from config import KB_DOCS_DIR

        root = Path(KB_DOCS_DIR)
    except Exception:
        root = Path(__file__).resolve().parent.parent / "workspace" / "zsk"
    p = root / ".monitor_state" / "wiki_engagement.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _empty() -> Dict[str, Any]:
    return {"version": 1, "updated_at": 0, "items": {}}


def _file_sig(path: Path) -> tuple:
    """文件指纹：mtime_ns + size。用于跨进程（多 uvicorn worker）判定缓存是否过期。"""
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (-1, -1)


def _load() -> Dict[str, Any]:
    """读取互动数据。

    注意：服务是多 worker 进程，缓存必须按文件指纹失效，否则每个 worker 各持一份
    旧快照互相覆盖，导致「收藏了又变没」「计数来回跳」。
    """
    global _CACHE, _CACHE_SIG
    with _LOCK:
        path = _store_path()
        sig = _file_sig(path)
        if _CACHE is not None and _CACHE_SIG == sig:
            return _CACHE
        if not path.is_file():
            _CACHE = _empty()
            _CACHE_SIG = sig
            return _CACHE
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
            if not isinstance(data, dict):
                data = _empty()
            data.setdefault("items", {})
            data.setdefault("version", 1)
            _CACHE = data
        except Exception as e:
            logger.warning("engagement load failed: %s", e)
            _CACHE = _empty()
        _CACHE_SIG = sig
        return _CACHE


def _save(data: Dict[str, Any]) -> None:
    global _CACHE, _CACHE_SIG
    with _LOCK:
        data["updated_at"] = int(time.time())
        _CACHE = data
        path = _store_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(path)
        # 写盘后同步指纹，避免下次读盘前被其它 worker 改动却仍命中旧缓存
        _CACHE_SIG = _file_sig(path)


def normalize_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    try:
        p = urlparse(u)
        host = (p.netloc or "").lower().removeprefix("www.")
        path = (p.path or "").rstrip("/")
        return f"{host}{path}".lower()
    except Exception:
        return u.lower().rstrip("/")


def normalize_path(path: str) -> str:
    return (path or "").replace("\\", "/").strip().lstrip("/")


def _item_key(path: str = "", url: str = "") -> str:
    p = normalize_path(path)
    if p:
        return f"path:{p}"
    u = normalize_url(url)
    if u:
        return f"url:{u}"
    return ""


def _ensure_item(data: Dict[str, Any], key: str) -> Dict[str, Any]:
    items = data.setdefault("items", {})
    row = items.get(key)
    if not isinstance(row, dict):
        row = {
            "clicks": 0,
            "favorites": 0,
            "favorited_by": [],
            "path": "",
            "url": "",
            "title": "",
            "last_click_at": 0,
            "last_favorite_at": 0,
        }
        items[key] = row
    row.setdefault("favorited_by", [])
    return row


def _link_aliases(data: Dict[str, Any], primary: str, path: str, url: str) -> None:
    """同一文档的 path / url 键互相镜像计数指针（写入时同步）。"""
    items = data["items"]
    primary_row = items.get(primary) or {}
    aliases = []
    pk = normalize_path(path)
    uk = normalize_url(url)
    if pk:
        aliases.append(f"path:{pk}")
    if uk:
        aliases.append(f"url:{uk}")
    for ak in aliases:
        if not ak or ak == primary:
            continue
        # 别名直接指向同一对象引用语义：复制数值保持一致
        items[ak] = primary_row


def record_click(
    *,
    path: str = "",
    url: str = "",
    title: str = "",
    client_id: str = "",
) -> Dict[str, Any]:
    key = _item_key(path, url)
    if not key:
        return {"ok": False, "error": "缺少 path 或 url"}
    with _LOCK:
        data = _load()
        row = _ensure_item(data, key)
        row["clicks"] = int(row.get("clicks") or 0) + 1
        row["last_click_at"] = int(time.time())
        if path:
            row["path"] = normalize_path(path)
        if url:
            row["url"] = (url or "").strip()
        if title:
            row["title"] = (title or "").strip()[:200]
        _link_aliases(data, key, row.get("path") or path, row.get("url") or url)
        _save(data)
        return {"ok": True, **stats_of(row)}


def toggle_favorite(
    *,
    path: str = "",
    url: str = "",
    title: str = "",
    client_id: str = "",
    on: Optional[bool] = None,
) -> Dict[str, Any]:
    key = _item_key(path, url)
    if not key:
        return {"ok": False, "error": "缺少 path 或 url"}
    cid = (client_id or "anon").strip()[:64] or "anon"
    with _LOCK:
        data = _load()
        row = _ensure_item(data, key)
        favs: List[str] = list(row.get("favorited_by") or [])
        is_on = cid in favs
        if on is None:
            want = not is_on
        else:
            want = bool(on)
        if want and not is_on:
            favs.append(cid)
        elif not want and is_on:
            favs = [x for x in favs if x != cid]
        row["favorited_by"] = favs[-500:]  # 防膨胀
        row["favorites"] = len(row["favorited_by"])
        row["last_favorite_at"] = int(time.time())
        if path:
            row["path"] = normalize_path(path)
        if url:
            row["url"] = (url or "").strip()
        if title:
            row["title"] = (title or "").strip()[:200]
        _link_aliases(data, key, row.get("path") or path, row.get("url") or url)
        _save(data)
        return {
            "ok": True,
            "favorited": want,
            **stats_of(row),
        }


def get_stats(
    *,
    path: str = "",
    url: str = "",
    client_id: str = "",
) -> Dict[str, Any]:
    key = _item_key(path, url)
    if not key:
        return {"ok": True, "clicks": 0, "favorites": 0, "favorited": False, "score": 0.0}
    data = _load()
    row = (data.get("items") or {}).get(key) or {}
    # 尝试互补键
    if not row:
        alt = _item_key("", url) if path else _item_key(path, "")
        if alt:
            row = (data.get("items") or {}).get(alt) or {}
    out = {"ok": True, **stats_of(row)}
    cid = (client_id or "").strip()
    if cid:
        out["favorited"] = cid in list(row.get("favorited_by") or [])
    else:
        out["favorited"] = False
    return out


def stats_of(row: Dict[str, Any]) -> Dict[str, Any]:
    clicks = int(row.get("clicks") or 0)
    favorites = int(row.get("favorites") or 0)
    if not favorites and row.get("favorited_by"):
        favorites = len(row.get("favorited_by") or [])
    return {
        "clicks": clicks,
        "favorites": favorites,
        "score": round(engagement_points(clicks=clicks, favorites=favorites), 2),
    }


def engagement_points(*, clicks: int = 0, favorites: int = 0) -> float:
    raw = float(clicks) * CLICK_WEIGHT + float(favorites) * FAVORITE_WEIGHT
    return min(ENGAGEMENT_CAP, raw)


def score_for_item(
    *,
    path: str = "",
    url: str = "",
    title: str = "",
) -> float:
    """供周更代表性打分：按 path/url 查互动；无记录则 0。"""
    data = _load()
    items = data.get("items") or {}
    best = 0.0
    for key in (_item_key(path, ""), _item_key("", url)):
        if not key:
            continue
        row = items.get(key)
        if isinstance(row, dict):
            best = max(
                best,
                engagement_points(
                    clicks=int(row.get("clicks") or 0),
                    favorites=int(row.get("favorites") or len(row.get("favorited_by") or [])),
                ),
            )
    # 标题弱匹配：已收藏/高点击文档标题包含候选标题关键词时给小幅加成
    t = (title or "").strip().lower()
    if t and len(t) >= 6 and best <= 0:
        tokens = [w for w in re.split(r"[^\w\u4e00-\u9fff]+", t) if len(w) >= 4][:4]
        if tokens:
            for row in items.values():
                if not isinstance(row, dict):
                    continue
                rt = (row.get("title") or "").lower()
                if not rt:
                    continue
                hits = sum(1 for w in tokens if w in rt)
                if hits >= 2:
                    best = max(
                        best,
                        engagement_points(
                            clicks=int(row.get("clicks") or 0),
                            favorites=int(row.get("favorites") or 0),
                        )
                        * 0.35,
                    )
                    break
    return best


def top_engaged(*, limit: int = 20) -> List[Dict[str, Any]]:
    data = _load()
    rows: List[Tuple[float, Dict[str, Any]]] = []
    seen_paths = set()
    for key, row in (data.get("items") or {}).items():
        if not isinstance(row, dict):
            continue
        if not key.startswith("path:"):
            continue
        p = row.get("path") or key[5:]
        if p in seen_paths:
            continue
        seen_paths.add(p)
        pts = engagement_points(
            clicks=int(row.get("clicks") or 0),
            favorites=int(row.get("favorites") or len(row.get("favorited_by") or [])),
        )
        if pts <= 0:
            continue
        rows.append(
            (
                pts,
                {
                    "path": p,
                    "url": row.get("url") or "",
                    "title": row.get("title") or "",
                    "clicks": int(row.get("clicks") or 0),
                    "favorites": int(row.get("favorites") or 0),
                    "score": round(pts, 2),
                },
            )
        )
    rows.sort(key=lambda x: x[0], reverse=True)
    return [r for _, r in rows[: max(1, limit)]]
