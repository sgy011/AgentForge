"""图片数据集清洗：下载、去重、尺寸过滤、本地去广告；可选多模态（默认关闭以控成本）。"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from PIL import Image, ImageStat

from vendor.dataset_query import allocate_counts_per_query, safe_query_filename_prefix

logger = logging.getLogger(__name__)


DOWNLOAD_CONCURRENCY = int(os.getenv("DATASET_DOWNLOAD_CONCURRENCY", "8"))
CLEAN_CONCURRENCY = int(os.getenv("DATASET_CLEAN_CONCURRENCY", "4"))


def _env_use_mm() -> bool:
    return (os.getenv("DATASET_USE_MM") or "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class CleanConfig:
    query: str
    count: int
    mm_model: str = ""
    min_width: int = 256
    min_height: int = 256
    dedup_md5: bool = True
    dedup_dhash: bool = True
    dhash_threshold: int = 6
    # 默认本地规则去广告；多模态 NSFW/匹配默认关（省成本）
    enable_ad_filter: bool = True
    enable_nsfw: bool = False
    enable_match_query: bool = False
    use_mm: bool = False
    # 各类目标张数（多关键词时）；空则自动均分 count
    per_query_targets: Dict[str, int] = field(default_factory=dict)


def _md5_bytes(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def _dhash(img: Image.Image, *, size: int = 8) -> int:
    g = img.convert("L").resize((size + 1, size))
    pixels = list(g.getdata())
    rows = [pixels[i * (size + 1) : (i + 1) * (size + 1)] for i in range(size)]
    bits = 0
    for r in rows:
        for i in range(size):
            bits = (bits << 1) | (1 if r[i] > r[i + 1] else 0)
    return bits


def _hamming(a: int, b: int) -> int:
    x = a ^ b
    try:
        return x.bit_count()  # type: ignore[attr-defined]
    except Exception:
        n = 0
        while x:
            x &= x - 1
            n += 1
        return n


def _looks_like_html(data: bytes) -> bool:
    head = data[:256].lstrip()
    if not head:
        return True
    lower = head[:32].lower()
    return lower.startswith(b"<") or lower.startswith(b"<!doctype")


def validate_image_bytes(
    data: bytes,
    *,
    min_width: int = 128,
    min_height: int = 128,
) -> Tuple[bool, str]:
    if not data or len(data) < 200:
        return False, ""
    if _looks_like_html(data):
        return False, ""
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if w < min_width or h < min_height:
                return False, ""
            fmt = (im.format or "JPEG").upper()
    except Exception:
        return False, ""
    mapping = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "BMP": ".bmp"}
    return True, mapping.get(fmt, ".jpg")


_AD_URL_TOKENS = (
    "/ad/",
    "/ads/",
    "ad.",
    "ads.",
    "banner",
    "promo",
    "sponsor",
    "doubleclick",
    "googlesyndication",
    "googleadservices",
    "pagead",
    "affiliate",
    "clickurl",
    "trk.",
    "tracking",
    "utm_medium=cpc",
)


def local_reject_image(
    im: Image.Image,
    data: bytes,
    url: str = "",
    *,
    min_width: int = 256,
    min_height: int = 256,
) -> Tuple[bool, str]:
    """
    本地规则判定是否丢弃。返回 (reject, reason)。
    用于去广告条、劣质图、无效图，不调用多模态。
    """
    w, h = im.size
    if w < min_width or h < min_height:
        return True, "too_small"

    aspect = max(w, h) / max(1, min(w, h))
    if aspect >= 4.0:
        return True, "ad_banner_aspect"
    if min(w, h) < 96 and aspect >= 2.8:
        return True, "ad_strip"

    ul = (url or "").lower()
    if any(t in ul for t in _AD_URL_TOKENS):
        return True, "ad_url"

    try:
        nframes = int(getattr(im, "n_frames", 1) or 1)
        if getattr(im, "is_animated", False) and nframes > 2:
            return True, "ad_animated"
    except Exception:
        pass

    try:
        thumb = im.convert("RGB").resize((24, 24))
        uniq = len({px for px in thumb.getdata()})
        if uniq <= 6:
            return True, "ad_flat_color"
        # 纯色/渐变条：颜色种类少且对比度极低
        st = ImageStat.Stat(thumb)
        if uniq <= 16 and st.var and max(st.var) < 8:
            return True, "ad_low_variance"
    except Exception:
        pass

    pixels = max(1, w * h)
    bpp = (len(data) * 8) / pixels
    if pixels >= 180_000 and bpp < 0.12:
        return True, "ad_overcompressed"
    if len(data) < 1500 and pixels >= 80_000:
        return True, "ad_tiny_payload"

    if w >= 1200 and h <= 180:
        return True, "ad_wide_banner"
    if h >= 1200 and w <= 180:
        return True, "ad_tall_banner"

    return False, ""


def download_image(url: str, *, timeout: int = 30) -> Tuple[Optional[bytes], str]:
    try:
        r = requests.get(
            url,
            timeout=timeout,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                "Referer": "https://image.baidu.com/",
            },
        )
        if r.status_code != 200:
            return None, f"http_{r.status_code}"
        if not r.content:
            return None, "empty"
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype or "application/json" in ctype:
            return None, "not_image_content_type"
        if _looks_like_html(r.content):
            return None, "html_body"
        return r.content, ""
    except Exception as e:
        return None, f"download_error:{e.__class__.__name__}"


def batch_download_images(
    urls: List[str],
    *,
    max_workers: int = DOWNLOAD_CONCURRENCY,
    timeout: int = 30,
) -> List[Tuple[int, str, Optional[bytes], str]]:
    results: List[Tuple[int, str, Optional[bytes], str]] = []

    def _fetch(idx_url: Tuple[int, str]) -> Tuple[int, str, Optional[bytes], str]:
        idx, url = idx_url
        b, err = download_image(url, timeout=timeout)
        return (idx, url, b, err)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_fetch, (i, u)): (i, u) for i, u in enumerate(urls)}
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as e:
                idx, url = futures[future]
                results.append((idx, url, None, f"thread_error:{e.__class__.__name__}"))

    results.sort(key=lambda x: x[0])
    logger.info("batch_download: requested=%d, completed=%d", len(urls), len(results))
    return results


def _decode_image(b: bytes) -> Tuple[Optional[Image.Image], str]:
    try:
        im = Image.open(io.BytesIO(b))
        im.load()
        return im, ""
    except Exception as e:
        return None, f"decode_error:{e.__class__.__name__}"


def _resolve_targets(cfg: CleanConfig, url_tags: List[Tuple[str, str]]) -> Dict[str, int]:
    if cfg.per_query_targets:
        return dict(cfg.per_query_targets)
    tags: List[str] = []
    seen = set()
    for _, q in url_tags:
        t = (q or "").strip() or (cfg.query or "").strip() or "img"
        if t not in seen:
            seen.add(t)
            tags.append(t)
    if not tags:
        tags = [(cfg.query or "img").strip() or "img"]
    per = allocate_counts_per_query(cfg.count, len(tags))
    return dict(zip(tags, per))


def _should_use_mm(cfg: CleanConfig) -> bool:
    """仅显式开启（cfg.use_mm 或 DATASET_USE_MM）且模型非 off 时走多模态。"""
    if not (cfg.use_mm or _env_use_mm()):
        return False
    m = (cfg.mm_model or "").strip().lower()
    return m not in ("", "off", "none", "local", "0", "false")


def clean_images(
    url_items: List[Tuple[str, str]],
    out_dir: Path,
    *,
    cfg: CleanConfig,
    progress_callback=None,
) -> Tuple[List[Dict[str, Any]], List[Path]]:
    """
    下载 + 本地清洗（去重/尺寸/去广告），凑够 count 张后停止。
    多关键词时按类配额保存。仅当 use_mm / DATASET_USE_MM 时才调用多模态。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    report: List[Dict[str, Any]] = []
    kept: List[Path] = []
    seen_md5: set[str] = set()
    seen_hashes: List[int] = []
    url_tags = list(url_items or [])
    urls = [u for u, _ in url_tags]
    targets = _resolve_targets(cfg, url_tags)
    tag_kept: Dict[str, int] = {t: 0 for t in targets}
    multi_query = len(targets) > 1
    prefix_counters: Dict[str, int] = {}
    use_mm = _should_use_mm(cfg)

    client = None
    if use_mm:
        try:
            from vendor.mm_clean_qwen import build_modelscope_mm_client

            client = build_modelscope_mm_client()
        except Exception as e:
            logger.warning("多模态客户端不可用，回退本地清洗: %s", e)
            use_mm = False
            client = None

    logger.info(
        "clean_images: download=%d targets=%s use_mm=%s ad_filter=%s",
        len(urls),
        targets,
        use_mm,
        cfg.enable_ad_filter,
    )
    if progress_callback:
        progress_callback("downloading", 0, len(urls))
    download_results = batch_download_images(urls)
    if progress_callback:
        progress_callback("downloading", len(download_results), len(urls))

    candidates: List[Tuple[Dict[str, Any], bytes, str, Image.Image]] = []
    filtered = 0

    for idx, url, b, derr in download_results:
        tag_q = (url_tags[idx][1] if idx < len(url_tags) else cfg.query) or cfg.query
        tag_q = (tag_q or "img").strip() or "img"
        row: Dict[str, Any] = {
            "index": idx + 1,
            "url": url,
            "query_tag": tag_q,
            "kept": False,
            "reason": "",
        }

        if not b:
            row["reason"] = derr or "download_failed"
            report.append(row)
            continue

        row["bytes"] = len(b)
        md5 = _md5_bytes(b)
        row["md5"] = md5

        if cfg.dedup_md5 and md5 in seen_md5:
            row["reason"] = "dedup_md5"
            report.append(row)
            continue

        im, ierr = _decode_image(b)
        if not im:
            row["reason"] = ierr
            report.append(row)
            continue

        w, h = im.size
        row["width"], row["height"] = w, h

        if cfg.enable_ad_filter:
            rej, why = local_reject_image(
                im, b, url, min_width=cfg.min_width, min_height=cfg.min_height
            )
            if rej:
                row["reason"] = why
                report.append(row)
                continue
        elif w < cfg.min_width or h < cfg.min_height:
            row["reason"] = "too_small"
            report.append(row)
            continue

        if cfg.dedup_dhash:
            dh = _dhash(im)
            if any(_hamming(dh, x) <= cfg.dhash_threshold for x in seen_hashes):
                row["reason"] = "dedup_phash"
                report.append(row)
                continue
            seen_hashes.append(dh)

        seen_md5.add(md5)
        candidates.append((row, b, tag_q, im))
        filtered += 1
        if progress_callback and filtered % max(1, len(download_results) // 10) == 0:
            progress_callback("filtering", filtered, len(download_results))

    logger.info(
        "clean_images: 本地过滤通过 %d/%d，目标 %d 张（%s）",
        len(candidates),
        len(urls),
        cfg.count,
        targets,
    )
    if progress_callback:
        progress_callback("filtering", len(candidates), len(urls))

    mm_by_idx: Dict[int, Dict[str, Any]] = {}
    if use_mm and client and candidates:
        from vendor.mm_clean_qwen import qwen_mm_clean_one

        if progress_callback:
            progress_callback("ai_cleaning", 0, len(candidates))

        def _ai_task(item):
            row, img_bytes, tag_q, _im = item
            try:
                return row["index"], qwen_mm_clean_one(
                    client,
                    query=(tag_q or cfg.query),
                    image_bytes=img_bytes,
                    model=cfg.mm_model,
                )
            except Exception as e:
                return row["index"], {"_error": str(e)}

        with ThreadPoolExecutor(max_workers=CLEAN_CONCURRENCY) as executor:
            futs = {executor.submit(_ai_task, c): c for c in candidates}
            done_n = 0
            for fut in as_completed(futs):
                done_n += 1
                try:
                    ix, mm = fut.result()
                    mm_by_idx[ix] = mm
                except Exception as e:
                    mm_by_idx[futs[fut][0]["index"]] = {"_error": str(e)}
                if progress_callback and (
                    done_n % max(1, len(futs) // 10) == 0 or done_n == len(futs)
                ):
                    progress_callback("ai_cleaning", done_n, len(futs))

    if progress_callback:
        progress_callback("saving", 0, min(cfg.count, len(candidates)))

    def _mm_blocks(row: Dict[str, Any]) -> Optional[str]:
        mm = mm_by_idx.get(row["index"])
        if not mm or not isinstance(mm, dict):
            return None
        row["mm"] = mm
        if mm.get("_error"):
            return None
        safety = mm.get("safety")
        if cfg.enable_nsfw and isinstance(safety, dict) and safety.get("blocked") is True:
            return "blocked_safety"
        mq = mm.get("match_query")
        if cfg.enable_match_query and isinstance(mq, dict) and mq.get("ok") is False:
            return "mismatch_query"
        return None

    def _save_one(row: Dict[str, Any], b: bytes, tag_q: str, im: Image.Image) -> Path:
        if multi_query and (tag_q or "").strip():
            prefix = safe_query_filename_prefix(tag_q)
            prefix_counters[prefix] = prefix_counters.get(prefix, 0) + 1
            fname = f"{prefix}_{prefix_counters[prefix]:04d}.jpg"
        else:
            fname = f"{len(kept) + 1:06d}.jpg"
        out_path = out_dir / fname
        try:
            im.convert("RGB").save(out_path, format="JPEG", quality=92, optimize=True)
        except Exception:
            out_path.write_bytes(b)
        return out_path

    overflow: List[Tuple[Dict[str, Any], bytes, str, Image.Image]] = []
    for row, b, tag_q, im in candidates:
        if len(kept) >= cfg.count:
            row["reason"] = "quota_full"
            report.append(row)
            continue
        block = _mm_blocks(row)
        if block:
            row["reason"] = block
            report.append(row)
            continue
        target = targets.get(tag_q, cfg.count)
        if tag_kept.get(tag_q, 0) >= target:
            overflow.append((row, b, tag_q, im))
            continue
        path = _save_one(row, b, tag_q, im)
        row["kept"] = True
        row["path"] = path.name
        row["reason"] = "ok"
        tag_kept[tag_q] = tag_kept.get(tag_q, 0) + 1
        kept.append(path)
        report.append(row)

    for row, b, tag_q, im in overflow:
        if len(kept) >= cfg.count:
            row["reason"] = "quota_full"
            report.append(row)
            continue
        block = _mm_blocks(row)
        if block:
            row["reason"] = block
            report.append(row)
            continue
        path = _save_one(row, b, tag_q, im)
        row["kept"] = True
        row["path"] = path.name
        row["reason"] = "ok_fill"
        tag_kept[tag_q] = tag_kept.get(tag_q, 0) + 1
        kept.append(path)
        report.append(row)

    report.sort(key=lambda r: r.get("index", 0))
    if progress_callback:
        progress_callback("done", len(kept), cfg.count)

    logger.info(
        "clean_images: kept=%d/%d by_tag=%s ad_rejects=%s",
        len(kept),
        cfg.count,
        tag_kept,
        sum(1 for r in report if str(r.get("reason", "")).startswith("ad_")),
    )
    return report, kept


def write_report_jsonl(rows: List[Dict[str, Any]], path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
