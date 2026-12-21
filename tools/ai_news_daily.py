# -*- coding: utf-8 -*-
"""拉取 fuxin9257/ai-news-daily 静态聚合数据（每条含独立原文 URL）。"""
from __future__ import annotations

import json
import logging
import re
import ssl
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

REPO = "fuxin9257/ai-news-daily"
REPO_RAW = f"https://raw.githubusercontent.com/{REPO}/main"
# 镜像兜底（国内访问 raw.githubusercontent.com 常超时/SSL 失败）
_MIRROR_PREFIXES = (
    REPO_RAW,
    f"https://cdn.jsdelivr.net/gh/{REPO}@main",
    f"https://fastly.jsdelivr.net/gh/{REPO}@main",
    f"https://ghproxy.net/https://raw.githubusercontent.com/{REPO}/main",
)
MANIFEST_PATH = "data/manifest.js"
DAY_PATH_TMPL = "data/{date}.js"
USER_AGENT = "YunZhanAgent/1.0 (+ai-news-daily; research)"

_CATEGORY_ZH = {
    "product_release": "产品发布",
    "research_paper": "研究论文",
    "funding": "融资商业",
    "opensource": "开源项目",
    "regulation": "监管政策",
    "community_hot": "社区热点",
}

# 每日动态条数：默认 30 条 / 硬上限 60 条（与 ai_news_today、ai_wiki_browse 一致）
DEFAULT_NEWS_LIMIT = 30
MAX_NEWS_LIMIT = 60

# 进程内短缓存，避免同一次简报里重复打 GitHub
_CACHE: Dict[str, Any] = {}
_CACHE_TTL_SEC = 600


def _cache_dir() -> Path:
    root: Path
    try:
        # 跟随部署的 workspace（测试会把它指到临时目录，避免污染真实缓存）
        from config import WORKSPACE

        root = Path(WORKSPACE) / ".cache" / "ai_news_daily"
    except Exception:
        root = Path(__file__).resolve().parents[1] / "workspace" / ".cache" / "ai_news_daily"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    # 部分环境中间盒导致 handshake 失败；仍优先校验，失败时再降级一次
    return ctx


def _http_get_once(url: str, *, timeout: int, insecure: bool = False) -> str:
    req = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Connection": "close",
        },
    )
    ctx = ssl._create_unverified_context() if insecure else _ssl_context()
    with urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _http_get(path: str, *, timeout: int = 20, retries: int = 2) -> str:
    """按镜像顺序拉取相对仓库路径的文件，带重试。"""
    path = path.lstrip("/")
    errors: List[str] = []
    for prefix in _MIRROR_PREFIXES:
        url = f"{prefix.rstrip('/')}/{path}"
        for attempt in range(retries + 1):
            for insecure in (False, True):
                try:
                    text = _http_get_once(url, timeout=timeout, insecure=insecure)
                    if text and len(text) > 20:
                        return text
                except (URLError, HTTPError, TimeoutError, OSError, ssl.SSLError) as e:
                    errors.append(f"{url} (insecure={insecure}, try={attempt}): {e}")
                    time.sleep(0.4 * (attempt + 1))
                except Exception as e:
                    errors.append(f"{url}: {e}")
                    time.sleep(0.3)
    raise RuntimeError("ai-news-daily 拉取失败: " + " | ".join(errors[-4:]))


def _js_object_to_json(blob: str) -> Optional[dict]:
    """把近似 JSON 的 JS 对象字面量（允许单引号键/值）转成 dict。"""
    try:
        return json.loads(blob)
    except json.JSONDecodeError:
        pass
    s = blob
    s = re.sub(r"'([^'\\]*(?:\\.[^'\\]*)*)'", lambda m: json.dumps(m.group(1)), s)
    s = re.sub(r",\s*([}\]])", r"\1", s)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return None


def _extract_json_object(text: str, after: str) -> Optional[dict]:
    """从 JS 赋值语句中截取第一个完整对象并解析。"""
    idx = text.find(after)
    if idx < 0:
        return None
    start = text.find("{", idx)
    if start < 0:
        return None
    depth = 0
    in_str = False
    quote = ""
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                in_str = False
                quote = ""
            continue
        if ch in ('"', "'"):
            in_str = True
            quote = ch
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return _js_object_to_json(text[start : i + 1])
    return None


def _mem_get(key: str) -> Optional[Any]:
    row = _CACHE.get(key)
    if not row:
        return None
    ts, val = row
    if time.time() - ts > _CACHE_TTL_SEC:
        _CACHE.pop(key, None)
        return None
    return val


def _mem_set(key: str, val: Any) -> None:
    _CACHE[key] = (time.time(), val)


def _disk_load(name: str) -> Optional[str]:
    path = _cache_dir() / name
    if not path.is_file():
        return None
    try:
        age = time.time() - path.stat().st_mtime
        if age > _CACHE_TTL_SEC * 6:  # 磁盘最长约 1 小时
            return None
        return path.read_text(encoding="utf-8")
    except Exception:
        return None


def _disk_save(name: str, text: str) -> None:
    try:
        (_cache_dir() / name).write_text(text, encoding="utf-8")
    except Exception as e:
        logger.debug("cache save failed: %s", e)


def fetch_manifest() -> Dict[str, Any]:
    cached = _mem_get("manifest")
    if isinstance(cached, dict):
        return cached
    text = _disk_load("manifest.js")
    if not text:
        text = _http_get(MANIFEST_PATH)
        _disk_save("manifest.js", text)
    data = _extract_json_object(text, "NEWS_MANIFEST")
    if not data:
        m_latest = re.search(r"latest\s*:\s*['\"](\d{4}-\d{2}-\d{2})['\"]", text)
        dates = re.findall(r"['\"](\d{4}-\d{2}-\d{2})['\"]", text)
        if m_latest:
            data = {"latest": m_latest.group(1), "dates": dates}
        else:
            raise RuntimeError("无法解析 ai-news-daily manifest.js")
    _mem_set("manifest", data)
    return data


def fetch_day(date: str) -> Dict[str, Any]:
    date = (date or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ValueError(f"非法日期: {date}")
    ck = f"day:{date}"
    cached = _mem_get(ck)
    if isinstance(cached, dict):
        return cached
    fname = f"{date}.js"
    text = _disk_load(fname)
    if not text:
        text = _http_get(DAY_PATH_TMPL.format(date=date))
        _disk_save(fname, text)
    data = _extract_json_object(text, f"NEWS_DATA['{date}']")
    if not data:
        data = _extract_json_object(text, "NEWS_DATA")
    if not data:
        raise RuntimeError(f"无法解析 ai-news-daily {date}.js")
    _mem_set(ck, data)
    return data


def fetch_latest(
    *, limit: int = DEFAULT_NEWS_LIMIT, with_summary: bool = False
) -> Dict[str, Any]:
    """返回最新一日新闻，items 已按 heat 降序截断、URL 去重。

    上游单日条数常不足（10~20 条），不足 limit 时用自建当日聚合补齐，
    保证首页每天稳定出满 limit 条。

    `with_summary`：自建聚合兜底时是否生成 ~150 字中文总结（要调 LLM，慢）。
    **默认 False（页面同步路径，必须快）；后台刷新路径显式传 True。**
    """
    limit = max(1, min(int(limit or DEFAULT_NEWS_LIMIT), MAX_NEWS_LIMIT))
    try:
        manifest = fetch_manifest()
    except Exception as e:
        # 上游整仓不可达（删除 / 改名 / 长期网络故障）。
        # 兜底顺序：① 本地缓存日 → ② 自建当日聚合 → ③ 才抛错。
        #
        # ⚠️ 这里曾经只有 ①，一旦本地缓存也没有（新部署 / 缓存被清）就直接
        # raise，把首页动态整条链路打挂。而 `_try_self_built_today` 是**完全不
        # 依赖上游仓**的自建聚合，正是为这种情况准备的 —— 必须在这里也调用，
        # 否则「上游仓消失」这个已知风险会变成线上故障。
        files = sorted(_cache_dir().glob("????-??-??.js"))
        day = None
        latest = ""
        if files:
            latest = files[-1].stem
            logger.warning("manifest 拉取失败，使用本地缓存日 %s: %s", latest, e)
            try:
                day = fetch_day(latest)
            except Exception as e2:
                logger.warning("本地缓存日 %s 也不可用: %s", latest, e2)
                day = None
        if day is None:
            fb = _try_self_built_today(limit=limit, with_summary=with_summary)
            if fb:
                logger.warning("上游不可达且无本地缓存，改用自建当日聚合：%s", e)
                return fb
            # 两条兜底都走不通，才向上抛（由调用方决定如何呈现）
            raise
    else:
        latest = (manifest.get("latest") or "").strip()
        dates = manifest.get("dates") or []
        if not latest and dates:
            latest = str(dates[-1]).strip()
        if not latest:
            return {"ok": False, "error": "manifest 无 latest 日期", "manifest": manifest}
        day = fetch_day(latest)

    # 上游停更（最新日期不是今天）→ 用自建当日聚合兜底，避免首页长期停在旧日期
    if (latest or "") != _today_cn():
        fb = _try_self_built_today(limit=limit, with_summary=with_summary)
        if fb:
            return fb

    raw_items = day.get("items") or []
    if not isinstance(raw_items, list):
        raw_items = []

    articles: List[Dict[str, str]] = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        url = (it.get("url") or "").strip()
        if not title or not url:
            continue
        summary = (it.get("summary") or "").strip()
        detail = (it.get("detail") or "").strip()
        body = detail or summary
        cat = (it.get("category") or "").strip()
        heat = it.get("heat")
        try:
            heat_n = int(heat) if heat is not None else 0
        except (TypeError, ValueError):
            heat_n = 0
        articles.append(
            {
                "id": str(it.get("id") or ""),
                "title": title,
                "url": url,
                "source": (it.get("source") or "ai-news-daily").strip(),
                "summary": summary,
                "detail": detail,
                "content": body,
                "category": cat,
                "category_zh": _CATEGORY_ZH.get(cat, cat),
                "tags": ",".join(it.get("tags") or []) if isinstance(it.get("tags"), list) else "",
                "heat": heat_n,
                "date": (it.get("date") or day.get("date") or latest).strip(),
                "time": (it.get("date") or day.get("date") or latest).strip(),
            }
        )

    articles.sort(key=lambda x: (-int(x.get("heat") or 0), x.get("id") or ""))

    seen_urls: set = set()
    unique: List[Dict[str, str]] = []
    for art in articles:
        u = (art.get("url") or "").strip().lower().rstrip("/")
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        unique.append(art)

    domain_count: Dict[str, int] = {}
    preferred: List[Dict[str, str]] = []
    deferred: List[Dict[str, str]] = []
    for art in unique:
        try:
            host = (urlparse(art.get("url") or "").netloc or "").lower()
        except Exception:
            host = ""
        if host and domain_count.get(host, 0) >= 1:
            deferred.append(art)
        else:
            if host:
                domain_count[host] = domain_count.get(host, 0) + 1
            preferred.append(art)
    ordered = preferred + deferred
    articles = ordered[:limit]
    today = _today_cn()
    stale = bool(latest and latest != today)

    # 上游当天条数不足 → 用自建聚合补齐到 limit 条（仅当天数据才补，避免给旧日期凑数）
    added = 0
    if not stale and len(articles) < limit:
        articles, added = _augment_with_self_built(
            articles, limit=limit, date=latest, day=day
        )

    return {
        "ok": True,
        "date": latest,
        "generated_at": day.get("generated_at") or "",
        "total_count": max(int(day.get("total_count") or len(raw_items)), len(articles)),
        "categories": day.get("categories") or {},
        "manifest_url": f"{REPO_RAW}/{MANIFEST_PATH}",
        "data_url": f"{REPO_RAW}/{DAY_PATH_TMPL.format(date=latest)}",
        "site": f"https://github.com/{REPO}",
        "count": len(articles),
        "articles": articles,
        # 上游最新日期不是今天 → 标记为陈旧，页面据此提示
        "stale": stale,
        "self_built": False,
        "augmented": added > 0,
        "added": added,
        "sources": sorted({str(a.get("source") or "") for a in articles if a.get("source")}),
    }


def _augment_with_self_built(
    articles: List[Dict[str, Any]],
    *,
    limit: int,
    date: str,
    day: Optional[Dict[str, Any]] = None,
) -> tuple[List[Dict[str, Any]], int]:
    """上游当天条目不足 limit 条时，用公开信源自建聚合补齐（按 URL / 标题去重）。"""
    if len(articles) >= limit:
        return articles, 0
    try:
        from tools import ai_news_today

        digest = ai_news_today.build_today_digest(
            limit=limit, persist=False, budget_sec=11.0
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("augment via self-built failed: %s", e)
        return articles, 0
    if not (isinstance(digest, dict) and digest.get("ok") and digest.get("articles")):
        return articles, 0

    def _keys(a: Dict[str, Any]) -> set:
        u = (a.get("url") or "").strip().lower().rstrip("/")
        t = (a.get("title") or "").strip().lower()
        return {k for k in (u, t) if k}

    seen: set = set()
    for a in articles:
        seen |= _keys(a)

    added = 0
    for a in digest.get("articles") or []:
        if len(articles) >= limit:
            break
        ks = _keys(a)
        if not ks or (ks & seen):
            continue
        seen |= ks
        summary = (a.get("summary") or "").strip()
        articles.append(
            {
                "id": "",
                "title": a.get("title") or "",
                "url": a.get("url") or "",
                "source": a.get("source") or "聚合",
                "summary": summary,
                "detail": "",
                "content": summary,
                "category": a.get("category") or "",
                "category_zh": a.get("category_zh") or a.get("category") or "",
                "tags": "",
                "heat": int(a.get("heat") or 0),
                "date": a.get("date") or date,
                "time": a.get("date") or date,
                # 标记为「补足条目」：排序时排在人工精选之后
                "augmented": True,
            }
        )
        added += 1

    if added:
        logger.info(
            "ai-news-daily %s 仅 %s 条，已用自建聚合补齐 %s 条（共 %s 条）",
            date,
            len(articles) - added,
            added,
            len(articles),
        )
        # 合并结果落盘，后续页面直接秒回满额
        try:
            from tools.ai_news_today import write_day_cache

            base = dict(day or {})
            base["date"] = date
            base["items"] = articles
            base["total_count"] = len(articles)
            base["source"] = "ai-news-daily+self_aggregate"
            base["sources"] = sorted(
                {str(a.get("source") or "") for a in articles if a.get("source")}
            )
            write_day_cache(date, base)
        except Exception as e:  # noqa: BLE001
            logger.debug("write augmented cache failed: %s", e)
    return articles, added


def _today_cn() -> str:
    """今天（东八区）日期字符串。"""
    try:
        from tools.ai_news_today import today_cn

        return today_cn()
    except Exception:
        from datetime import datetime, timedelta, timezone

        return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _try_self_built_today(*, limit: int, with_summary: bool = True) -> Optional[Dict[str, Any]]:
    """上游停更时用公开信源自建当日动态；条目不足则返回 None 交回上游旧数据。

    `with_summary`：是否生成 ~150 字中文总结（要调 LLM，慢）。
    **后台刷新路径传 True，页面同步路径传 False**（避免阻塞首屏）。
    """
    try:
        from tools import ai_news_today

        fb = ai_news_today.build_today_digest(
            limit=max(int(limit or 10), 10), with_summary=with_summary
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("self-built today digest failed: %s", e)
        return None
    if isinstance(fb, dict) and fb.get("ok") and len(fb.get("articles") or []) >= 3:
        logger.info(
            "ai-news-daily 上游停更，改用自建当日聚合 %s 条（来源：%s）",
            len(fb["articles"]),
            ",".join(fb.get("sources") or []),
        )
        return fb
    return None


# 兼容旧引用
MANIFEST_URL = f"{REPO_RAW}/{MANIFEST_PATH}"
DAY_URL_TMPL = f"{REPO_RAW}/{DAY_PATH_TMPL}"
