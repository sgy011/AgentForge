# -*- coding: utf-8 -*-
"""Markdown → Word：按报告标准（黑体/宋体 + 三线表）。"""
from __future__ import annotations

import io
import re
from typing import List, Optional, Tuple, Union

from tools.word_style import (
    add_body_para,
    add_doc_title,
    add_horizontal_line,
    add_list_item,
    add_quote_para,
    add_section_heading,
    add_strong_para,
    add_three_line_table,
    setup_document,
)
from docx.shared import Pt


DocBlock = Tuple[str, Optional[int], Union[str, List[List[str]]]]

_PIPE_SEP = re.compile(r"^\|\s*[-: ]+\s*(\|\s*[-: ]+\s*)+\|?\s*$")
_HR = re.compile(r"^(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
_QUOTE_MARK = re.compile(r"^[>＞]\s?")
_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
_LIST = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.+)$")
# 中文章节标题：一、 （一） 1.
_CN_H1 = re.compile(r"^[一二三四五六七八九十]+[、．.].+")
_CN_H2 = re.compile(r"^（[一二三四五六七八九十]+）.+")
_CN_H3 = re.compile(r"^\d{1,2}[\.、．)].+")  # 仅 1./2. 编号，勿把 2024.09 当年月当标题

# 简历裸章节名（无 # 时也当二级标题）
_RESUME_SECTION = re.compile(
    r"^(?:#{1,3}\s*)?(个人信息|基本信息|求职意向|教育经历|教育背景|"
    r"荣誉证书|获奖情况|证书奖项|项目经历|项目经验|实习经历|工作经历|"
    r"校园经历|专业技能|技能特长|技能清单|自我评价|自我鉴定|科研成果)"
    r"\s*[:：]?\s*$"
)
# 加粗整行（项目名）
_BOLD_LINE = re.compile(r"^\*\*(.+)\*\*$")
_IMG_LINE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$")



def strip_md_inline(text: str) -> str:
    s = text or ""
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"<(https?://[^>\s]+)>", r"\1", s)
    s = re.sub(r"</?(?:br|u|strong|em|b|i|p|span|div|sub|sup|code|mark|a)\b[^>]*>", "", s, flags=re.I)
    s = re.sub(r"~~([^~]+)~~", r"\1", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"__(.+?)__", r"\1", s)
    s = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"\1", s)
    s = re.sub(r"(?<!_)_(?!_)(.+?)(?<!_)_(?!_)", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    return s.strip()


def _is_hr(line: str) -> bool:
    return bool(_HR.match((line or "").strip()))


def _is_quote(line: str) -> bool:
    t = (line or "").strip()
    return t.startswith(">") or t.startswith("＞")


def _is_fence(line: str) -> bool:
    return (line or "").strip().startswith("```")


def _block_break(line: str) -> bool:
    s2 = (line or "").strip()
    return bool(
        _HEADING.match(s2)
        or _RESUME_SECTION.match(s2)
        or _BOLD_LINE.match(s2)
        or _CN_H1.match(s2)
        or _CN_H2.match(s2)
        or _is_hr(s2)
        or _is_quote(s2)
        or _is_fence(s2)
        or _LIST.match(line or "")
    )


def _is_pipe_row(line: str) -> bool:
    t = (line or "").strip()
    return t.startswith("|") and t.count("|") >= 2


def _pipe_to_rows(lines: List[str]) -> List[List[str]]:
    rows: List[List[str]] = []
    for ln in lines:
        t = ln.strip()
        if not t or not t.startswith("|"):
            continue
        if _PIPE_SEP.match(t):
            continue
        parts = [strip_md_inline(p.strip()) for p in t.strip("|").split("|")]
        if parts:
            rows.append(parts)
    if not rows:
        return []
    width = max(len(r) for r in rows)
    return [r + [""] * (width - len(r)) for r in rows]


def _looks_like_table(lines: List[str], start: int) -> bool:
    chunk = [lines[i].strip() for i in range(start, len(lines)) if lines[i].strip()]
    if len(chunk) < 2:
        return False
    pipes = [ln for ln in chunk if _is_pipe_row(ln)]
    if len(pipes) < 2:
        return False
    return any(_PIPE_SEP.match(ln) for ln in chunk) or len(pipes) >= 3


def iter_md_blocks(text: str) -> List[DocBlock]:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    text = re.sub(r"^```(?:markdown|md)?\s*\n", "", text)
    text = re.sub(r"\n```\s*$", "", text)

    lines = text.split("\n")
    n = len(lines)
    out: List[DocBlock] = []
    i = 0
    while i < n:
        st = lines[i].strip()
        if not st:
            i += 1
            continue
        if _is_fence(st):
            i += 1
            while i < n and not _is_fence(lines[i]):
                code_line = lines[i].rstrip()
                if code_line.strip():
                    out.append(("code", None, code_line))
                i += 1
            if i < n and _is_fence(lines[i]):
                i += 1
            continue
        im = _IMG_LINE.match(st)
        if im:
            out.append(("img", None, (im.group(1).strip(), im.group(2).strip())))
            i += 1
            continue
        mh = _HEADING.match(st)
        if mh:
            level = min(len(mh.group(1)), 6)
            out.append(("h", level, strip_md_inline(mh.group(2))))
            i += 1
            continue
        # 简历裸章节（教育经历 / 项目经历 / 自我评价 …）
        rs = _RESUME_SECTION.match(st)
        if rs:
            out.append(("h", 2, rs.group(1)))
            i += 1
            continue
        bm = _BOLD_LINE.match(st)
        if bm:
            out.append(("strong", None, strip_md_inline(bm.group(1))))
            i += 1
            continue
        # 中文报告式标题
        if _CN_H1.match(st):
            out.append(("h", 1, strip_md_inline(st)))
            i += 1
            continue
        if _CN_H2.match(st):
            out.append(("h", 2, strip_md_inline(st)))
            i += 1
            continue
        if _CN_H3.match(st) and len(st) < 80 and not re.match(r"^20\d{2}", st):
            out.append(("h", 3, strip_md_inline(st)))
            i += 1
            continue
        if _is_hr(st):
            out.append(("hr", None, ""))
            i += 1
            continue
        if _is_quote(st):
            parts: List[str] = []
            while i < n and _is_quote(lines[i].strip()):
                parts.append(_QUOTE_MARK.sub("", lines[i].strip(), count=1).strip())
                i += 1
            text = strip_md_inline(" ".join(p for p in parts if p))
            if text:
                out.append(("quote", None, text))
            continue
        if _looks_like_table(lines, i):
            j = i
            buf: List[str] = []
            while j < n:
                s2 = lines[j].strip()
                if not s2:
                    break
                if (
                    _HEADING.match(s2)
                    or _RESUME_SECTION.match(s2)
                    or _CN_H1.match(s2)
                    or _CN_H2.match(s2)
                    or _is_hr(s2)
                    or _is_quote(s2)
                ):
                    break
                if _is_pipe_row(s2) or _PIPE_SEP.match(s2):
                    buf.append(lines[j])
                    j += 1
                    continue
                break
            rows = _pipe_to_rows(buf)
            if len(rows) >= 2:
                out.append(("table", None, rows))
                i = j
                continue
        lm = _LIST.match(lines[i])
        if lm:
            items: List[str] = []
            while i < n:
                m2 = _LIST.match(lines[i])
                if not m2:
                    if lines[i].strip() == "":
                        break
                    if items and not _HEADING.match(lines[i].strip()) and not _looks_like_table(lines, i):
                        # 勿把下一项目标题/章节吞进列表
                        nxt = lines[i].strip()
                        if (
                            _RESUME_SECTION.match(nxt)
                            or _BOLD_LINE.match(nxt)
                            or _is_hr(nxt)
                            or _is_quote(nxt)
                            or _is_fence(nxt)
                        ):
                            break
                        items[-1] = items[-1] + " " + strip_md_inline(nxt)
                        i += 1
                        continue
                    break
                items.append(strip_md_inline(re.sub(r"^\[[ xX]\]\s*", "", m2.group(3))))
                i += 1
            for it in items:
                out.append(("li", None, it))
            continue
        buf = [st]
        i += 1
        while i < n:
            s2 = lines[i].strip()
            if not s2:
                break
            if _block_break(s2) or _looks_like_table(lines, i):
                break
            buf.append(s2)
            i += 1
        body = strip_md_inline(" ".join(" ".join(buf).split()))
        if body:
            out.append(("p", None, body))
    return out


def extract_title(md: str, fallback: str = "文稿") -> Tuple[str, str]:
    lines = (md or "").replace("\r\n", "\n").split("\n")
    for idx, ln in enumerate(lines):
        st = ln.strip()
        if not st:
            continue
        m = re.match(r"^#\s+(.+)$", st)
        if m:
            title = strip_md_inline(m.group(1))
            rest = "\n".join(lines[:idx] + lines[idx + 1 :]).strip()
            return title or fallback, rest
        break
    return fallback, (md or "").strip()


def markdown_to_docx_bytes(
    md: str,
    title: str = "",
    *,
    include_title: bool = True,
    resume_layout: bool = False,
) -> bytes:
    """Markdown → Word：主标题黑体三号，章节黑体/宋体小四，表格三线表。"""
    fallback = (title or "文稿").strip() or "文稿"
    doc_title, body = extract_title(md, fallback)
    if title and not re.match(r"^#\s+", (md or "").lstrip()):
        doc_title = title.strip() or doc_title

    doc = setup_document()
    if include_title and (doc_title or "").strip():
        add_doc_title(doc, doc_title)

    for kind, level, payload in iter_md_blocks(body):
        if kind == "h" and level is not None:
            # MD # → 一级黑体；## → 二级；其余三级
            lv = 1 if int(level) <= 1 else (2 if int(level) == 2 else 3)
            if resume_layout:
                title_txt = str(payload).strip()
                # 自我评价等收尾节前多空一段，避免贴在上一个项目末尾
                if title_txt in ("自我评价", "自我鉴定", "专业技能", "技能特长"):
                    spacer = doc.add_paragraph()
                    spacer.paragraph_format.space_before = Pt(6)
                    spacer.paragraph_format.space_after = Pt(0)
                add_section_heading(doc, title_txt, level=1 if lv <= 2 else 3)
            else:
                add_section_heading(doc, str(payload), level=lv)
        elif kind == "strong":
            if resume_layout:
                # 项目与上一块之间再空一段，避免项目挤在一起
                spacer = doc.add_paragraph()
                spacer.paragraph_format.space_before = Pt(0)
                spacer.paragraph_format.space_after = Pt(0)
                add_strong_para(doc, str(payload), space_before_pt=6)
            else:
                add_strong_para(doc, str(payload))
        elif kind == "table" and isinstance(payload, list):
            add_three_line_table(doc, payload)
        elif kind == "hr":
            add_horizontal_line(doc)
        elif kind == "quote":
            add_quote_para(doc, str(payload))
        elif kind == "code":
            add_body_para(doc, str(payload), first_indent=False)
        elif kind == "li":
            add_list_item(doc, str(payload), space_after_pt=8 if resume_layout else 4)
        elif kind == "img" and isinstance(payload, tuple) and len(payload) == 2:
            alt, src = payload
            try:
                from docx.shared import Inches, Cm  # noqa: PLC0415
                from config import DOWNLOAD_DIR  # noqa: PLC0415
                from pathlib import Path as _P  # noqa: PLC0415

                p = _P(str(src))
                if not p.is_file():
                    cand = (DOWNLOAD_DIR / _P(src).name).resolve()
                    if cand.is_file():
                        p = cand
                if p.is_file():
                    para = doc.add_paragraph()
                    para.alignment = 1  # center
                    run = para.add_run()
                    run.add_picture(str(p), width=Inches(5.2))
                    if alt:
                        cap = doc.add_paragraph(str(alt))
                        cap.alignment = 1
                else:
                    add_body_para(doc, f"[图片] {alt or src}", first_indent=False)
            except Exception:
                add_body_para(doc, f"[图片] {alt or src}", first_indent=False)
        else:
            add_body_para(doc, str(payload), first_indent=not resume_layout)



    bio = io.BytesIO()
    doc.save(bio)
    return bio.getvalue()
