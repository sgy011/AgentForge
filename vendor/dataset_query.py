"""图片数据集：关键词解析、数量上限与多词爬取分配。"""
from __future__ import annotations

import os
import re
from typing import List, Tuple

# 单次任务图片数量上限（前后端一致，可用环境变量覆盖）
DEFAULT_DATASET_MAX_COUNT = 2000
DEFAULT_DATASET_MAX_QUERIES = 20

_QUERY_SPLIT_RE = re.compile(r"[,，;；|/、\n]+")


def get_dataset_max_count() -> int:
    try:
        n = int(os.getenv("DATASET_MAX_COUNT", str(DEFAULT_DATASET_MAX_COUNT)))
    except ValueError:
        n = DEFAULT_DATASET_MAX_COUNT
    return max(1, min(n, 10000))


def get_dataset_max_queries() -> int:
    try:
        n = int(os.getenv("DATASET_MAX_QUERIES", str(DEFAULT_DATASET_MAX_QUERIES)))
    except ValueError:
        n = DEFAULT_DATASET_MAX_QUERIES
    return max(1, min(n, 50))


def clamp_dataset_count(count: int) -> int:
    return max(1, min(int(count), get_dataset_max_count()))


def parse_dataset_queries(text: str) -> List[str]:
    """
    解析关键词：支持英文/中文逗号、分号、竖线、顿号、斜杠、换行。
    例：「猫,狗」「猫，狗」「猫;狗」
    """
    raw = (text or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in _QUERY_SPLIT_RE.split(raw) if p.strip()]
    seen: set[str] = set()
    out: List[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out[: get_dataset_max_queries()]


def queries_display_label(queries: List[str]) -> str:
    if not queries:
        return ""
    if len(queries) == 1:
        return queries[0]
    return "、".join(queries)


def allocate_counts_per_query(total: int, n_queries: int) -> List[int]:
    """将 total 尽量均分到 n 个关键词（余数给靠前的词）。"""
    total = max(1, int(total))
    n = max(1, int(n_queries))
    base = total // n
    rem = total % n
    return [base + (1 if i < rem else 0) for i in range(n)]


def safe_query_filename_prefix(query: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", (query or "").strip())
    s = s.strip("._") or "img"
    return s[:48]


def scrape_image_url_items(
    queries: List[str],
    total_count: int,
    *,
    max_links: int,
    delay_ms: int,
    timeout_sec: int,
    headless: bool = True,
) -> List[Tuple[str, str]]:
    """
    按多个关键词分别爬取链接，返回 [(url, 关键词), ...]（URL 全局去重）。
    每个词分配 count 配额；实际链接数为目标的约 2～3 倍以应对下载/过滤损耗。
    """
    from vendor.baidu_image_scraper import scrape_baidu_image_urls  # noqa: PLC0415

    if not queries:
        return []
    total_count = clamp_dataset_count(total_count)
    per = allocate_counts_per_query(total_count, len(queries))
    items: List[Tuple[str, str]] = []
    seen: set[str] = set()
    link_budget = min(total_count * 3, get_dataset_max_count() * 3)

    for q, n in zip(queries, per):
        if len(items) >= link_budget:
            break
        want_links = max(n * 2, n + 15, 20)
        scraped = scrape_baidu_image_urls(
            q,
            count=want_links,
            max_links=max(int(max_links), want_links),
            delay_ms=delay_ms,
            timeout_sec=timeout_sec,
            headless=headless,
        )
        for s in scraped:
            if s.url in seen:
                continue
            seen.add(s.url)
            items.append((s.url, q))
            if len(items) >= link_budget:
                break

    return items
