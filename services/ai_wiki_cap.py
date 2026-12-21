# -*- coding: utf-8 -*-
"""项目跟踪 / 动态前沿库存上限：超出时按「点击 + 收藏 + 时间」保留分淘汰低分旧稿。"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# 索引 / 元数据文件不参与淘汰
_SKIP_NAMES = frozenset(
    {
        "00_index.md",
        "index.md",
        "ingest_log.md",
        "lint-report.md",
        "readme.md",
    }
)
_PROTECTED_DIR_NAMES = frozenset({"admin", "人工精选"})

# 默认分栏根目录（相对 wiki/）
SECTION_ROOTS: Dict[str, Tuple[str, ...]] = {
    "code": ("02_frameworks", "07_repo_wikis"),  # 项目跟踪
    "frontier": ("03_papers", "01_models"),  # 动态前沿
}


def _wiki_root() -> Path:
    try:
        from config import KB_DOCS_DIR

        return Path(KB_DOCS_DIR) / "wiki"
    except Exception:
        return Path(__file__).resolve().parent.parent / "workspace" / "zsk" / "wiki"


def section_cap() -> int:
    try:
        from config import WIKI_SECTION_CAP

        return max(50, int(WIKI_SECTION_CAP or 520))
    except Exception:
        return 520


def _is_protected(path: Path, wiki_root: Path) -> bool:
    try:
        rel_parts = path.relative_to(wiki_root).parts
    except ValueError:
        return True
    if any(p in _PROTECTED_DIR_NAMES for p in rel_parts[:-1]):
        return True
    if path.name.lower() in _SKIP_NAMES:
        return True
    return False


def _list_section_md(wiki_root: Path, roots: Sequence[str]) -> List[Path]:
    out: List[Path] = []
    for rel in roots:
        base = wiki_root / rel
        if not base.is_dir():
            continue
        try:
            for p in base.rglob("*.md"):
                if not p.is_file():
                    continue
                if p.name.lower() in _SKIP_NAMES:
                    continue
                out.append(p)
        except OSError as e:
            logger.warning("list md under %s failed: %s", base, e)
    return out


def retention_score(
    path: Path,
    *,
    now: Optional[float] = None,
    wiki_root: Optional[Path] = None,
) -> float:
    """保留分：越高越该留下。综合点击、收藏、文件时间、最近点击。"""
    from services.ai_wiki_engagement import (
        engagement_points,
        get_stats,
        normalize_path,
    )

    ts = float(now if now is not None else time.time())
    root = wiki_root or _wiki_root()
    if _is_protected(path, root):
        return 1e12

    try:
        st = path.stat()
        mtime = float(st.st_mtime)
        # 兼容：取 mtime / ctime 较新者作「入库新鲜度」
        ctime = float(getattr(st, "st_ctime", mtime) or mtime)
        born = max(mtime, ctime)
    except OSError:
        mtime = ts
        born = ts

    rel = ""
    try:
        rel = normalize_path(path.relative_to(root).as_posix())
    except ValueError:
        rel = normalize_path(path.as_posix())

    stats = get_stats(path=rel)
    clicks = int(stats.get("clicks") or 0)
    favorites = int(stats.get("favorites") or 0)
    eng = float(engagement_points(clicks=clicks, favorites=favorites))

    # 文件年龄：180 天内线性衰减，满分 120；更旧继续缓降但不低于 -40
    age_days = max(0.0, (ts - born) / 86400.0)
    if age_days <= 180:
        age_pts = 120.0 * (1.0 - age_days / 180.0)
    else:
        age_pts = max(-40.0, 120.0 - age_days * 0.35)

    # 最近有点击加分（30 天内）
    last_click = 0.0
    try:
        from services.ai_wiki_engagement import _item_key, _load

        data = _load()
        row = (data.get("items") or {}).get(_item_key(rel, "")) or {}
        last_click = float(row.get("last_click_at") or 0)
    except Exception:
        last_click = 0.0
    click_recency = 0.0
    if last_click > 0:
        days = max(0.0, (ts - last_click) / 86400.0)
        if days <= 30:
            click_recency = 50.0 * (1.0 - days / 30.0)
        elif days <= 90:
            click_recency = 12.0

    # 极新入库保护：7 天内额外加分，避免刚写入就被挤掉
    if age_days <= 7:
        age_pts += 80.0 * (1.0 - age_days / 7.0)

    return eng + age_pts + click_recency


def prune_section(
    section_id: str,
    *,
    max_keep: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """将指定分栏裁到 max_keep：删保留分最低的条目。"""
    sid = (section_id or "").strip()
    roots = SECTION_ROOTS.get(sid)
    if not roots:
        return {"ok": False, "error": f"未知分栏: {sid}", "removed": []}

    cap = int(max_keep) if max_keep is not None else section_cap()
    cap = max(1, cap)
    wiki_root = _wiki_root()
    files = _list_section_md(wiki_root, roots)
    total = len(files)
    if total <= cap:
        return {
            "ok": True,
            "section": sid,
            "cap": cap,
            "before": total,
            "after": total,
            "removed": [],
            "dry_run": dry_run,
        }

    now = time.time()
    scored: List[Tuple[float, Path]] = []
    protected = 0
    for p in files:
        if _is_protected(p, wiki_root):
            protected += 1
            scored.append((1e12, p))
            continue
        scored.append((retention_score(p, now=now, wiki_root=wiki_root), p))

    # 分高保留；同分保留较新文件
    scored.sort(
        key=lambda x: (
            x[0],
            x[1].stat().st_mtime if x[1].exists() else 0,
        ),
        reverse=True,
    )
    keep_n = cap
    # 若受保护文件已超过 cap，仍全部保留受保护的，只裁可删的
    if protected >= cap:
        keep_set = {p for sc, p in scored if sc >= 1e12}
        victims = [p for sc, p in scored if sc < 1e12]
    else:
        keep_set = {p for _, p in scored[:keep_n]}
        victims = [p for _, p in scored[keep_n:]]

    removed: List[Dict[str, Any]] = []
    for p in victims:
        try:
            rel = p.relative_to(wiki_root).as_posix()
        except ValueError:
            rel = str(p)
        sc = retention_score(p, now=now, wiki_root=wiki_root)
        info = {"path": rel, "score": round(sc, 2)}
        if not dry_run:
            try:
                p.unlink(missing_ok=True)
                info["deleted"] = True
            except OSError as e:
                info["deleted"] = False
                info["error"] = str(e)
                logger.warning("prune unlink failed %s: %s", p, e)
        else:
            info["deleted"] = False
        removed.append(info)

    after = total - sum(1 for r in removed if r.get("deleted") or dry_run)
    if dry_run:
        after = total - len(removed)

    logger.info(
        "wiki cap prune section=%s before=%s cap=%s removed=%s dry_run=%s",
        sid,
        total,
        cap,
        len(removed),
        dry_run,
    )
    return {
        "ok": True,
        "section": sid,
        "cap": cap,
        "before": total,
        "after": after,
        "protected": protected,
        "removed": removed,
        "dry_run": dry_run,
    }


def prune_tracked_sections(
    *,
    max_keep: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """裁剪项目跟踪 + 动态前沿。"""
    results = []
    for sid in ("code", "frontier"):
        results.append(prune_section(sid, max_keep=max_keep, dry_run=dry_run))
    return {
        "ok": all(r.get("ok") for r in results),
        "cap": int(max_keep) if max_keep is not None else section_cap(),
        "sections": results,
        "removed_total": sum(len(r.get("removed") or []) for r in results),
    }
