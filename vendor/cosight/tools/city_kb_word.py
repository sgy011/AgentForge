#!/usr/bin/env python
# coding=utf-8
"""
城市知识库 Word 语料（合并为单一文档）

语料文件：data/city_kb/<city>/docs/成都市政务知识库.docx
（其它城市为 <city>_gov_kb.docx）

- load_docs_as_articles：解析合并 Word（按一级标题分篇）
- merge_docs_to_one：将多篇 Word 合并为一个，并删除旧分篇
- article_to_docx：单篇写入（调试用）
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger("city-kb-word")

ROOT = Path(__file__).resolve().parent.parent
KB_ROOT = ROOT / "data" / "city_kb"

_MERGED_NAMES = {
    "chengdu": "成都市政务知识库.docx",
}


def docs_dir(city_code: str) -> Path:
    return KB_ROOT / city_code / "docs"


def meta_json_path(city_code: str) -> Path:
    return KB_ROOT / city_code / "meta.json"


def merged_doc_path(city_code: str) -> Path:
    city_code = (city_code or "chengdu").strip().lower()
    name = _MERGED_NAMES.get(city_code, f"{city_code}_gov_kb.docx")
    return docs_dir(city_code) / name


def _set_run_font(run, *, east_asia: str = "宋体", size_pt: float = 12, bold: bool = False) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    run.bold = bold
    run.font.size = Pt(size_pt)
    run.font.name = "Times New Roman"
    r = run._element
    rPr = r.get_or_add_rPr()
    rFonts = rPr.get_or_add_rFonts()
    rFonts.set(qn("w:eastAsia"), east_asia)


def _add_heading(doc, text: str, level: int = 1) -> None:
    p = doc.add_heading(text, level=level)
    for run in p.runs:
        _set_run_font(run, east_asia="黑体", size_pt=16 if level == 1 else 14, bold=True)


def _add_para(doc, text: str, *, bold: bool = False, size_pt: float = 12) -> None:
    p = doc.add_paragraph()
    run = p.add_run(text)
    _set_run_font(run, size_pt=size_pt, bold=bold)


def _add_bullets(doc, items: list[Any]) -> None:
    for it in items:
        p = doc.add_paragraph(style="List Bullet")
        run = p.add_run(str(it))
        _set_run_font(run)


def _add_numbered(doc, items: list[Any]) -> None:
    for it in items:
        p = doc.add_paragraph(style="List Number")
        run = p.add_run(str(it))
        _set_run_font(run)


def _append_article_body(doc, article: dict, city_name: str = "") -> None:
    topic = str(article.get("topic") or article.get("id") or "办事指南")
    aid = str(article.get("id") or "")

    _add_heading(doc, topic, 1)
    _add_para(doc, f"文档ID：{aid}", bold=True)
    if city_name:
        _add_para(doc, f"城市：{city_name}")
    _add_para(doc, f"分类：{article.get('category') or ''}")
    tags = article.get("tags") or []
    if tags:
        _add_para(doc, f"标签：{'、'.join(map(str, tags))}")

    if article.get("summary"):
        _add_heading(doc, "摘要", 2)
        _add_para(doc, str(article["summary"]))

    if article.get("content"):
        _add_heading(doc, "正文说明", 2)
        _add_para(doc, str(article["content"]))

    materials = article.get("materials") or []
    if materials:
        _add_heading(doc, "所需材料", 2)
        _add_bullets(doc, materials)

    steps = article.get("steps") or []
    if steps:
        _add_heading(doc, "办理步骤", 2)
        _add_numbered(doc, steps)

    channels = article.get("channels") or {}
    if channels:
        _add_heading(doc, "办理渠道", 2)
        if channels.get("online"):
            _add_para(doc, f"线上：{channels['online']}")
        if channels.get("offline"):
            _add_para(doc, f"线下：{channels['offline']}")

    notes = article.get("notes") or []
    if notes:
        _add_heading(doc, "注意事项", 2)
        _add_bullets(doc, notes)

    sources = article.get("sources") or []
    if sources:
        _add_heading(doc, "来源", 2)
        for src in sources:
            if isinstance(src, dict):
                title = src.get("title") or ""
                url = src.get("url") or ""
                _add_para(doc, f"{title} {url}".strip())
            else:
                _add_para(doc, str(src))


def article_to_docx(article: dict, out_path: Path, city_name: str = "") -> Path:
    """单篇文章导出为 Word（调试用）。"""
    import docx
    from docx.shared import Cm

    doc = docx.Document()
    for section in doc.sections:
        section.top_margin = Cm(2.5)
        section.bottom_margin = Cm(2.5)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.5)
    _append_article_body(doc, article, city_name=city_name)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def _load_meta(city_code: str) -> dict[str, Any]:
    mpath = meta_json_path(city_code)
    if mpath.is_file():
        try:
            return json.loads(mpath.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _write_manifest(city_code: str, city: str, files: list[str], article_count: int) -> None:
    d = docs_dir(city_code)
    manifest = {
        "city_code": city_code,
        "city": city,
        "merged": True,
        "article_count": article_count,
        "files": files,
        "docs_dir": str(d),
    }
    (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def write_merged_kb(
    city_code: str,
    articles: list[dict],
    *,
    remove_parts: bool = True,
) -> Path:
    """将多篇文章写入单一 Word，可选删除旧分篇。"""
    import docx
    from docx.shared import Cm

    city_code = (city_code or "chengdu").strip().lower()
    meta = _load_meta(city_code)
    city = str(meta.get("city") or city_code)
    out_path = merged_doc_path(city_code)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = docx.Document()
    for section in doc.sections:
        section.top_margin = Cm(2.5)
        section.bottom_margin = Cm(2.5)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.5)

    # 封面 / 目录
    _add_heading(doc, f"{city}政务知识库", 1)
    _add_para(doc, "文档ID：_book", bold=True)
    _add_para(doc, f"热线：{meta.get('hotline') or '12345'}")
    _add_para(doc, f"线上入口：{meta.get('online_portal') or ''}")
    _add_para(doc, f"更新时间：{meta.get('updated_at') or ''}")
    _add_para(doc, f"篇目数：{len(articles)}")
    _add_heading(doc, "目录", 2)
    for art in articles:
        _add_para(
            doc,
            f"{art.get('id')}｜{art.get('topic')}｜{art.get('category')}｜{art.get('summary') or ''}",
        )

    for art in articles:
        _append_article_body(doc, art, city_name=city)

    doc.save(str(out_path))

    if remove_parts:
        for path in list(docs_dir(city_code).glob("*.docx")):
            if path.resolve() == out_path.resolve():
                continue
            if path.name.startswith("~"):
                continue
            try:
                path.unlink()
            except Exception as e:
                logger.warning("remove part doc failed %s: %s", path, e)

    _write_manifest(city_code, city, [out_path.name], len(articles))
    logger.info("merged %d articles -> %s", len(articles), out_path)
    return out_path


def merge_docs_to_one(city_code: str, *, remove_parts: bool = True) -> dict[str, Any]:
    """读取现有分篇/合并文档，写出单一知识库 Word。"""
    city_code = (city_code or "chengdu").strip().lower()
    articles = load_docs_as_articles(city_code, prefer_merged=False)
    if not articles:
        # 已是合并文档时再试
        articles = load_docs_as_articles(city_code, prefer_merged=True)
    if not articles:
        raise FileNotFoundError(f"无可用办事指南语料: {docs_dir(city_code)}")
    path = write_merged_kb(city_code, articles, remove_parts=remove_parts)
    return {
        "ok": True,
        "path": str(path),
        "article_count": len(articles),
        "ids": [a.get("id") for a in articles],
    }


def _docx_paragraphs(path: Path) -> list[tuple[str, str]]:
    import docx

    doc = docx.Document(str(path))
    rows: list[tuple[str, str]] = []
    for p in doc.paragraphs:
        text = (p.text or "").strip()
        if not text:
            continue
        style = ""
        try:
            style = (p.style.name or "") if p.style else ""
        except Exception:
            style = ""
        rows.append((style, text))
    return rows


def _parse_article_block(rows: list[tuple[str, str]], default_id: str = "") -> dict[str, Any]:
    aid = default_id
    topic = default_id or "办事指南"
    category = ""
    tags: list[str] = []
    summary = ""
    content = ""
    materials: list[str] = []
    steps: list[str] = []
    notes: list[str] = []
    channels: dict[str, str] = {}
    sources: list[dict[str, str]] = []

    section = "meta"
    body_buf: list[str] = []

    def flush_body() -> None:
        nonlocal content, summary
        text = "\n".join(body_buf).strip()
        body_buf.clear()
        if not text:
            return
        if section == "摘要":
            summary = text
        elif section == "正文说明":
            content = text

    for style, text in rows:
        is_h1 = style.startswith("Heading 1") or style == "Title"
        is_h2 = style.startswith("Heading 2")
        if is_h1:
            flush_body()
            topic = text
            section = "meta"
            continue
        if is_h2:
            flush_body()
            section = text.strip()
            continue

        if section == "meta":
            if text.startswith("文档ID：") or text.startswith("文档ID:"):
                aid = text.split("：", 1)[-1].split(":", 1)[-1].strip() or aid
            elif text.startswith("分类："):
                category = text.split("：", 1)[-1].strip()
            elif text.startswith("标签："):
                tags = [t.strip() for t in re.split(r"[、,，/|]", text.split("：", 1)[-1]) if t.strip()]
            continue

        if section in ("目录",):
            continue
        if section == "所需材料":
            materials.append(re.sub(r"^[-•\d\.、\s]+", "", text))
            continue
        if section == "办理步骤":
            steps.append(re.sub(r"^[-•\d\.、\s]+", "", text))
            continue
        if section == "注意事项":
            notes.append(re.sub(r"^[-•\d\.、\s]+", "", text))
            continue
        if section == "办理渠道":
            if text.startswith("线上："):
                channels["online"] = text.split("：", 1)[-1].strip()
            elif text.startswith("线下："):
                channels["offline"] = text.split("：", 1)[-1].strip()
            else:
                channels.setdefault("online", text)
            continue
        if section == "来源":
            m = re.match(r"^(.+?)\s+(https?://\S+)\s*$", text)
            if m:
                sources.append({"title": m.group(1).strip(), "url": m.group(2).strip()})
            else:
                sources.append({"title": text, "url": ""})
            continue

        if section in ("摘要", "正文说明"):
            body_buf.append(text)

    flush_body()
    return {
        "id": aid,
        "topic": topic,
        "category": category,
        "tags": tags,
        "summary": summary,
        "content": content,
        "materials": [m for m in materials if m],
        "steps": [s for s in steps if s],
        "notes": [n for n in notes if n],
        "channels": channels,
        "sources": sources,
    }


def parse_merged_docx(path: Path) -> list[dict]:
    """按一级标题拆分为多篇文章；跳过文档ID 以 _ 开头的封面/目录块。"""
    rows = _docx_paragraphs(path)
    blocks: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    for style, text in rows:
        is_h1 = style.startswith("Heading 1") or style == "Title"
        if is_h1 and current:
            blocks.append(current)
            current = [(style, text)]
        else:
            current.append((style, text))
    if current:
        blocks.append(current)

    articles: list[dict] = []
    for block in blocks:
        art = _parse_article_block(block)
        aid = str(art.get("id") or "").strip()
        if not aid or aid.startswith("_"):
            continue
        art["source_docx"] = path.name
        articles.append(art)
    return articles


def parse_docx_article(path: Path) -> dict[str, Any]:
    """单篇 Word（整文件一篇）。"""
    art = _parse_article_block(_docx_paragraphs(path), default_id=path.stem)
    art["source_docx"] = path.name
    return art


def load_docs_as_articles(city_code: str, prefer_merged: bool = True) -> list[dict]:
    """
    读取知识库文章。
    prefer_merged=True：优先读合并文档；否则读分篇 *.docx。
    """
    city_code = (city_code or "chengdu").strip().lower()
    d = docs_dir(city_code)
    if not d.is_dir():
        return []

    merged = merged_doc_path(city_code)
    if prefer_merged and merged.is_file():
        try:
            arts = parse_merged_docx(merged)
            if arts:
                return arts
        except Exception as e:
            logger.warning("parse merged doc failed %s: %s", merged, e)

    articles: list[dict] = []
    for path in sorted(d.glob("*.docx")):
        name = path.name
        if name.startswith("_") or name.startswith("~"):
            continue
        if prefer_merged is False and path.resolve() == merged.resolve():
            # 合并前从分篇读取时跳过旧合并文件
            continue
        if path.resolve() == merged.resolve():
            # 无分篇时再解析合并文件
            continue
        try:
            art = parse_docx_article(path)
            if art.get("id") and not str(art["id"]).startswith("_"):
                articles.append(art)
        except Exception as e:
            logger.warning("parse docx failed %s: %s", path, e)

    if not articles and merged.is_file():
        try:
            return parse_merged_docx(merged)
        except Exception as e:
            logger.warning("fallback merged parse failed: %s", e)
    return articles


def docs_fingerprint(city_code: str) -> str:
    d = docs_dir(city_code)
    if not d.is_dir():
        return ""
    merged = merged_doc_path(city_code)
    targets = [merged] if merged.is_file() else sorted(d.glob("*.docx"))
    parts: list[str] = []
    for path in targets:
        if path.name.startswith("~"):
            continue
        if not path.is_file():
            continue
        st = path.stat()
        parts.append(f"{path.name}:{st.st_mtime_ns}:{st.st_size}")
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()
