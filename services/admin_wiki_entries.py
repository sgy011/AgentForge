# -*- coding: utf-8 -*-
"""专栏人工条目：项目跟踪 / 动态前沿（按已有分类落盘，可增删改/上传）。"""
from __future__ import annotations

import re
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ADMIN_DIR_NAME = "admin"  # 仅兼容旧路径；新建不再写入

_UPLOAD_EXTS = {".md", ".txt", ".docx", ".pdf"}
_UPLOAD_MAX_BYTES = 10 * 1024 * 1024  # 10MB
_CAT_RE = re.compile(r"^>\s*分类[：:]\s*(.+?)\s*$")
_INGESTED_AT_RE = re.compile(r"(?m)^ingested_at:\s*(\d{4}-\d{2}-\d{2})")
_TZ_CN = timezone(timedelta(hours=8))
_SKIP_MD_NAMES = frozenset(
    {"00_index.md", "index.md", "ingest_log.md", "readme.md", "lint-report.md"}
)


def _wiki_root() -> Path:
    try:
        from config import KB_DOCS_DIR

        return Path(KB_DOCS_DIR) / "wiki"
    except Exception:
        return Path(__file__).resolve().parent.parent / "workspace" / "zsk" / "wiki"


def _safe_slug(title: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff\-]+", "-", (title or "").strip(), flags=re.UNICODE)
    s = re.sub(r"-{2,}", "-", s).strip("-_")
    if not s:
        s = "entry"
    return s[:48]


def _rel_under_wiki(path: Path) -> str:
    return path.relative_to(_wiki_root()).as_posix()


def _existing_code_dirs() -> List[str]:
    fw = _wiki_root() / "02_frameworks"
    if not fw.is_dir():
        return []
    out: List[str] = []
    try:
        for p in fw.iterdir():
            if p.is_dir() and not p.name.startswith(".") and p.name != ADMIN_DIR_NAME:
                out.append(p.name)
    except OSError:
        pass
    return out


def _resolve_code_dir(*, title: str, body: str, category: str) -> Path:
    from services.github_ai_taxonomy import resolve_code_category_dir

    slug = resolve_code_category_dir(
        title=title,
        summary=body,
        category=category,
        existing_dirs=_existing_code_dirs(),
    )
    if not slug or slug == ADMIN_DIR_NAME:
        slug = "other"
    return _wiki_root() / "02_frameworks" / slug


def _existing_subs(parent: str) -> List[str]:
    base = _wiki_root() / parent
    if not base.is_dir():
        return []
    out: List[str] = []
    try:
        for p in base.iterdir():
            if p.is_dir() and not p.name.startswith(".") and p.name != ADMIN_DIR_NAME:
                out.append(p.name)
    except OSError:
        pass
    return out


def _resolve_frontier_dir(*, title: str, body: str, category: str) -> Path:
    from services.github_ai_taxonomy import resolve_frontier_target

    parent, sub = resolve_frontier_target(
        title=title,
        summary=body,
        category=category,
        existing_paper_subs=_existing_subs("03_papers"),
        existing_model_subs=_existing_subs("01_models"),
    )
    if not sub or sub == ADMIN_DIR_NAME:
        sub = "zh" if parent == "03_papers" else "cn_blogs"
    return _wiki_root() / parent / sub


def _section_target_dir(section: str, *, title: str, body: str, category: str) -> Path:
    sid = (section or "").strip().lower()
    if sid == "code":
        return _resolve_code_dir(title=title, body=body, category=category)
    if sid == "frontier":
        return _resolve_frontier_dir(title=title, body=body, category=category)
    raise ValueError("section 须为 code 或 frontier")


def _display_category(section: str, category: str, target: Path) -> str:
    cat = (category or "").strip()
    if cat and cat.lower() != ADMIN_DIR_NAME and cat != "人工精选":
        return cat
    if (section or "").strip().lower() == "code":
        try:
            from services.github_ai_taxonomy import label_of_category

            return label_of_category(target.name)
        except Exception:
            return target.name
    # frontier：用中文子目录名
    labels = {"zh": "开放论文", "cn_blogs": "中文博客"}
    return labels.get(target.name, target.name)


def _assert_admin_path(rel: str) -> Path:
    """仅允许操作人工条目：legacy admin/ 或各分类下 admin_*.md。"""
    rel = (rel or "").replace("\\", "/").lstrip("/")
    if ".." in rel.split("/"):
        raise ValueError("非法路径")
    if not rel.endswith(".md"):
        raise ValueError("仅支持 Markdown 文件")
    parts = rel.split("/")
    if len(parts) < 3:
        raise ValueError("仅允许操作人工条目目录下的文件")
    root_seg = parts[0]
    if root_seg not in ("02_frameworks", "03_papers", "01_models"):
        raise ValueError("仅允许操作人工条目目录下的文件")
    fname = parts[-1]
    under_legacy_admin = len(parts) >= 3 and parts[1] == ADMIN_DIR_NAME
    if not (under_legacy_admin or fname.startswith("admin_")):
        raise ValueError("仅允许操作人工条目")
    path = (_wiki_root() / rel).resolve()
    root = _wiki_root().resolve()
    if not str(path).startswith(str(root)):
        raise ValueError("路径越界")
    return path


def _parse_md(text: str) -> Tuple[str, str, str]:
    """从人工条目 Markdown 解析 title / category / body。"""
    lines = (text or "").splitlines()
    title = ""
    category = ""
    body_start = 0
    for i, line in enumerate(lines[:12]):
        if not title and line.startswith("# "):
            title = line[2:].strip()
            body_start = i + 1
            continue
        if title and not category:
            m = _CAT_RE.match(line.strip())
            if m:
                category = (m.group(1) or "").strip()
                body_start = i + 1
                continue
            if line.strip() == "":
                body_start = i + 1
                continue
            break
        if not title and line.strip() == "":
            continue
        if not title:
            break
    body = "\n".join(lines[body_start:]).strip()
    return title, category, body


def _format_md(title: str, body: str, category: str = "") -> str:
    lines = [f"# {title}", ""]
    cat = (category or "").strip()
    if cat and cat.lower() != ADMIN_DIR_NAME and cat != "人工精选":
        lines.append(f"> 分类：{cat}")
        lines.append("")
    lines.append((body or "").strip())
    lines.append("")
    return "\n".join(lines)


def _iter_manual_files(section: str) -> Iterable[Path]:
    wiki = _wiki_root()
    sid = (section or "").strip().lower()
    roots: List[Path]
    if sid == "code":
        roots = [wiki / "02_frameworks"]
    elif sid == "frontier":
        roots = [wiki / "03_papers", wiki / "01_models"]
    else:
        raise ValueError("section 须为 code 或 frontier")

    seen: set = set()
    for root in roots:
        if not root.is_dir():
            continue
        # legacy admin/
        legacy = root / ADMIN_DIR_NAME
        if legacy.is_dir():
            try:
                for f in legacy.glob("*.md"):
                    if f.name.lower() == "index.md":
                        continue
                    key = str(f.resolve())
                    if key not in seen:
                        seen.add(key)
                        yield f
            except OSError:
                pass
        # 各分类下 admin_*.md
        try:
            for sub in root.iterdir():
                if not sub.is_dir() or sub.name.startswith("."):
                    continue
                if sub.name == ADMIN_DIR_NAME:
                    continue
                for f in sub.glob("admin_*.md"):
                    key = str(f.resolve())
                    if key not in seen:
                        seen.add(key)
                        yield f
        except OSError:
            pass


def _count_admin_md(section: str) -> int:
    return sum(1 for _ in _iter_manual_files(section))


def migrate_legacy_admin_entries() -> Dict[str, Any]:
    """把 legacy */admin/*.md 迁到按内容归类的目录；幂等。"""
    moved: List[Dict[str, str]] = []
    wiki = _wiki_root()
    jobs = [
        ("code", wiki / "02_frameworks" / ADMIN_DIR_NAME),
        ("frontier", wiki / "03_papers" / ADMIN_DIR_NAME),
        ("frontier", wiki / "01_models" / ADMIN_DIR_NAME),
    ]
    for section, legacy in jobs:
        if not legacy.is_dir():
            continue
        try:
            files = list(legacy.glob("*.md"))
        except OSError:
            files = []
        for f in files:
            if f.name.lower() == "index.md":
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            title, category, body = _parse_md(text)
            if not title:
                title = f.stem
            if not body:
                body = text.strip() or title
            target_dir = _section_target_dir(
                section, title=title, body=body, category=category
            )
            target_dir.mkdir(parents=True, exist_ok=True)
            # 统一成 admin_ 前缀，便于识别
            new_name = f.name if f.name.startswith("admin_") else f"admin_{f.name}"
            dest = target_dir / new_name
            if dest.resolve() == f.resolve():
                continue
            if dest.exists():
                stamp = time.strftime("%Y%m%d%H%M%S")
                dest = target_dir / f"admin_{_safe_slug(title)}_{stamp}.md"
            display = _display_category(section, category, target_dir)
            dest.write_text(_format_md(title, body or title, display), encoding="utf-8")
            try:
                f.unlink()
            except OSError:
                pass
            moved.append(
                {
                    "from": _rel_under_wiki(f) if f.exists() else str(f),
                    "to": _rel_under_wiki(dest),
                }
            )
        # 空目录清理
        try:
            if legacy.is_dir() and not any(legacy.iterdir()):
                legacy.rmdir()
        except OSError:
            pass
    return {"ok": True, "moved": moved, "count": len(moved)}


def _day_bounds() -> Tuple[float, float]:
    """返回 (今日 0 点 timestamp, 近 7 日起点 timestamp)。"""
    now = datetime.now(tz=_TZ_CN)
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week0 = today0 - timedelta(days=6)
    return today0.timestamp(), week0.timestamp()


def _file_ingest_ts(path: Path) -> Optional[float]:
    """优先 frontmatter ingested_at，否则用文件 mtime。"""
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")[:1200]
        m = _INGESTED_AT_RE.search(head)
        if m:
            dt = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=_TZ_CN)
            return dt.timestamp()
    except OSError:
        return None
    except Exception:
        pass
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return None


def _count_md_with_new(base: Path) -> Tuple[int, int, int]:
    """返回 (pages, new_today, new_7d)。"""
    if not base.is_dir():
        return 0, 0, 0
    today0, week0 = _day_bounds()
    pages = new_today = new_7d = 0
    try:
        for p in base.rglob("*.md"):
            if not p.is_file() or p.name.lower() in _SKIP_MD_NAMES:
                continue
            pages += 1
            ts = _file_ingest_ts(p)
            if ts is None:
                continue
            if ts >= week0:
                new_7d += 1
            if ts >= today0:
                new_today += 1
            if pages >= 8000:
                break
    except OSError:
        return pages, new_today, new_7d
    return pages, new_today, new_7d


def _count_subdir_cats(
    base: Path, *, parent_name: str = "", skip: Optional[set] = None
) -> List[Dict[str, Any]]:
    """统计某目录下一层子目录的 md 页数，并附带今日/近7日新增。"""
    from services import ai_wiki_browse

    skip = skip or set()
    out: List[Dict[str, Any]] = []
    if not base.is_dir():
        return out
    try:
        subs = [p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")]
    except OSError:
        return out
    parent = parent_name or base.name
    for sub in sorted(subs, key=lambda p: p.name.lower()):
        if sub.name in skip or sub.name == ADMIN_DIR_NAME or sub.name == "人工精选":
            continue
        pages, new_today, new_7d = _count_md_with_new(sub)
        if pages <= 0:
            continue
        out.append(
            {
                "id": sub.name,
                "name": ai_wiki_browse.label_of(sub.name, parent=parent),
                "pages": pages,
                "new_today": new_today,
                "new_7d": new_7d,
            }
        )
    out.sort(key=lambda x: (-int(x["new_7d"]), -int(x["pages"]), str(x["name"])))
    return out


def _section_categories(sid: str) -> List[Dict[str, Any]]:
    """把各专栏分栏细化到下一层分类（便于管理页图表）。"""
    from services import ai_wiki_browse

    root = ai_wiki_browse._wiki_root()
    meta = ai_wiki_browse.SECTIONS.get(sid) or {}
    cats: List[Dict[str, Any]] = []

    if sid == "home":
        for rel, name in (
            ("curriculum", "学习路径 / 课表"),
            ("04_industry", "行业动态落盘"),
        ):
            pages, new_today, new_7d = _count_md_with_new(root / rel)
            if pages > 0:
                cats.append(
                    {
                        "id": rel,
                        "name": name,
                        "pages": pages,
                        "new_today": new_today,
                        "new_7d": new_7d,
                    }
                )
        try:
            from tools import ai_news_daily

            cache = ai_news_daily._cache_dir()
            files = sorted(cache.glob("????-??-??.js"))
            daily_n = 0
            if files:
                text = files[-1].read_text(encoding="utf-8", errors="ignore")
                day = (
                    ai_news_daily._extract_json_object(
                        text, f"NEWS_DATA['{files[-1].stem}']"
                    )
                    or ai_news_daily._extract_json_object(text, "NEWS_DATA")
                )
                if isinstance(day, dict):
                    items = day.get("items") or []
                    daily_n = sum(
                        1
                        for it in items
                        if isinstance(it, dict)
                        and (it.get("title") or "").strip()
                        and (it.get("url") or "").strip()
                    )
            if daily_n > 0:
                cats.append(
                    {
                        "id": "daily_cache",
                        "name": "今日动态缓存",
                        "pages": daily_n,
                        "new_today": daily_n,
                        "new_7d": daily_n,
                    }
                )
        except Exception:
            pass
        return cats

    if meta.get("root"):
        return _count_subdir_cats(root / meta["root"], parent_name=Path(meta["root"]).name)

    if meta.get("roots"):
        # 项目跟踪 / 动态前沿：合并各 root 下分类
        merged: Dict[str, Dict[str, Any]] = {}
        for rel in meta["roots"]:
            parent = Path(rel).name
            for c in _count_subdir_cats(root / rel, parent_name=parent):
                key = c["id"]
                if key in merged:
                    merged[key]["pages"] = int(merged[key]["pages"]) + int(c["pages"])
                    merged[key]["new_today"] = int(merged[key].get("new_today") or 0) + int(
                        c.get("new_today") or 0
                    )
                    merged[key]["new_7d"] = int(merged[key].get("new_7d") or 0) + int(
                        c.get("new_7d") or 0
                    )
                else:
                    merged[key] = dict(c)
        cats = list(merged.values())
        cats.sort(
            key=lambda x: (-int(x.get("new_7d") or 0), -int(x["pages"]), str(x["name"]))
        )
        return cats

    return cats


def overview() -> Dict[str, Any]:
    """专栏总览：五栏页面数 + 人工精选 + 分类明细（含今日/近7日新增）。"""
    try:
        migrate_legacy_admin_entries()
    except Exception:
        pass
    sections_out: List[Dict[str, Any]] = []
    total_pages = 0
    total_new_today = 0
    total_new_7d = 0
    try:
        from services import ai_wiki_browse

        br = ai_wiki_browse.overview()
        for s in br.get("sections") or []:
            sid = str(s.get("id") or "")
            pages = int(s.get("pages") or 0)
            total_pages += pages
            cats: List[Dict[str, Any]] = []
            try:
                cats = _section_categories(sid)
            except Exception:
                cats = []
            sec_new_today = sum(int(c.get("new_today") or 0) for c in cats)
            sec_new_7d = sum(int(c.get("new_7d") or 0) for c in cats)
            # 无下级分类时，直接扫分栏根目录
            if not cats:
                meta = ai_wiki_browse.SECTIONS.get(sid) or {}
                root = ai_wiki_browse._wiki_root()
                if meta.get("root"):
                    _, sec_new_today, sec_new_7d = _count_md_with_new(root / meta["root"])
                elif meta.get("roots"):
                    for rel in meta["roots"]:
                        _, nt, n7 = _count_md_with_new(root / rel)
                        sec_new_today += nt
                        sec_new_7d += n7
            total_new_today += sec_new_today
            total_new_7d += sec_new_7d
            sections_out.append(
                {
                    "id": sid,
                    "name": s.get("name"),
                    "pages": pages,
                    "exists": bool(s.get("exists")),
                    "new_today": sec_new_today,
                    "new_7d": sec_new_7d,
                    "categories": cats,
                }
            )
    except Exception:
        sections_out = []

    manual_code = _count_admin_md("code")
    manual_frontier = _count_admin_md("frontier")
    return {
        "ok": True,
        "total_pages": total_pages,
        "new_today": total_new_today,
        "new_7d": total_new_7d,
        "manual_total": manual_code + manual_frontier,
        "manual_code": manual_code,
        "manual_frontier": manual_frontier,
        "sections": sections_out,
    }


def list_entries(*, section: str = "code") -> Dict[str, Any]:
    try:
        migrate_legacy_admin_entries()
    except Exception:
        pass
    items: List[Dict[str, Any]] = []
    files = sorted(
        _iter_manual_files(section),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )
    for f in files:
        title = f.stem
        category = ""
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
            title_p, category, _ = _parse_md(text)
            if title_p:
                title = title_p
        except OSError:
            pass
        # 未写分类时，用所在目录名展示
        if not category or category.lower() == ADMIN_DIR_NAME:
            try:
                from services.github_ai_taxonomy import label_of_category

                category = label_of_category(f.parent.name)
            except Exception:
                category = f.parent.name
            if category == ADMIN_DIR_NAME:
                category = ""
        try:
            st = f.stat()
            mtime = int(st.st_mtime)
            size = st.st_size
        except OSError:
            mtime = 0
            size = 0
        items.append(
            {
                "path": _rel_under_wiki(f),
                "title": title,
                "category": category,
                "section": section,
                "source": "manual",
                "mtime": mtime,
                "bytes": size,
            }
        )
    return {"ok": True, "section": section, "items": items, "count": len(items)}


def get_entry(*, path: str) -> Dict[str, Any]:
    p = _assert_admin_path(path)
    if not p.is_file():
        raise ValueError("文件不存在")
    text = p.read_text(encoding="utf-8", errors="ignore")
    title, category, body = _parse_md(text)
    if not title:
        title = p.stem
    rel = path.replace("\\", "/")
    if rel.startswith("02_frameworks/"):
        section = "code"
    else:
        section = "frontier"
    if not category or category.lower() == ADMIN_DIR_NAME:
        try:
            from services.github_ai_taxonomy import label_of_category

            category = label_of_category(p.parent.name)
        except Exception:
            category = p.parent.name
        if category == ADMIN_DIR_NAME:
            category = ""
    return {
        "ok": True,
        "path": _rel_under_wiki(p),
        "title": title,
        "category": category,
        "body": body,
        "section": section,
        "raw": text,
    }


def create_entry(
    *,
    section: str,
    title: str,
    body: str,
    category: str = "",
) -> Dict[str, Any]:
    title = (title or "").strip()
    if not title:
        raise ValueError("标题不能为空")
    body = (body or "").strip()
    if not body:
        raise ValueError("正文不能为空")
    target = _section_target_dir(section, title=title, body=body, category=category)
    target.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d%H%M%S")
    slug = _safe_slug(title)
    fname = f"admin_{slug}_{stamp}.md"
    path = target / fname
    display = _display_category(section, category, target)
    path.write_text(_format_md(title, body, display), encoding="utf-8")
    return {
        "ok": True,
        "path": _rel_under_wiki(path),
        "title": title,
        "section": section,
        "category": display,
    }


def update_entry(
    *,
    path: str,
    title: str,
    body: str,
    category: str = "",
) -> Dict[str, Any]:
    p = _assert_admin_path(path)
    if not p.is_file():
        raise ValueError("文件不存在")
    title = (title or "").strip()
    if not title:
        raise ValueError("标题不能为空")
    body = (body or "").strip()
    if not body:
        raise ValueError("正文不能为空")
    rel = path.replace("\\", "/")
    section = "code" if rel.startswith("02_frameworks/") else "frontier"
    target = _section_target_dir(section, title=title, body=body, category=category)
    target.mkdir(parents=True, exist_ok=True)
    display = _display_category(section, category, target)
    new_text = _format_md(title, body, display)
    # 分类变化时迁文件；文件名保持 admin_ 前缀
    dest = target / p.name
    if not p.name.startswith("admin_"):
        dest = target / f"admin_{p.name}"
    if dest.resolve() != p.resolve():
        if dest.exists():
            stamp = time.strftime("%Y%m%d%H%M%S")
            dest = target / f"admin_{_safe_slug(title)}_{stamp}.md"
        dest.write_text(new_text, encoding="utf-8")
        try:
            p.unlink()
        except OSError:
            pass
        p = dest
    else:
        p.write_text(new_text, encoding="utf-8")
    return {
        "ok": True,
        "path": _rel_under_wiki(p),
        "title": title,
        "category": display,
    }


def delete_entry(*, path: str) -> Dict[str, Any]:
    p = _assert_admin_path(path)
    if not p.is_file():
        raise ValueError("文件不存在")
    p.unlink()
    return {"ok": True, "deleted": path}


def _guess_title_from_filename(filename: str) -> str:
    stem = Path(filename or "entry").stem
    stem = re.sub(r"^admin_", "", stem)
    stem = re.sub(r"_\d{8,14}$", "", stem)
    return (stem or "未命名条目").strip()


def _extract_text_from_bytes(filename: str, raw: bytes) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in (".md", ".txt", ""):
        return raw.decode("utf-8", errors="ignore").strip()
    suffix = ext if ext in _UPLOAD_EXTS else ".bin"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
        tf.write(raw)
        tmp = Path(tf.name)
    try:
        from services.attachment_moderation import extract_text

        text = (extract_text(tmp, filename) or "").strip()
        if not text:
            raise ValueError("未能从文档抽取到文本（可能加密、扫描件或格式不支持）")
        return text
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def create_entry_from_upload(
    *,
    section: str,
    filename: str,
    raw_bytes: bytes,
    title: str = "",
    category: str = "",
) -> Dict[str, Any]:
    name = (filename or "").strip() or "upload.md"
    ext = Path(name).suffix.lower()
    if ext not in _UPLOAD_EXTS:
        raise ValueError("仅支持上传 .md / .txt / .docx / .pdf")
    raw = raw_bytes or b""
    if not raw:
        raise ValueError("文件为空")
    if len(raw) > _UPLOAD_MAX_BYTES:
        raise ValueError(f"文件超过 {_UPLOAD_MAX_BYTES // (1024 * 1024)}MB 上限")

    text = _extract_text_from_bytes(name, raw)
    parsed_title, parsed_cat, parsed_body = _parse_md(text)
    use_title = (title or "").strip() or parsed_title or _guess_title_from_filename(name)
    use_cat = (category or "").strip() or parsed_cat
    if parsed_body and (parsed_title or ext in (".md", ".txt")):
        body = parsed_body if parsed_title else text
    else:
        body = text
    if not body.strip():
        raise ValueError("抽取后正文为空")
    return create_entry(
        section=section,
        title=use_title,
        body=body,
        category=use_cat,
    )
