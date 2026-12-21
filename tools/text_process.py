# -*- coding: utf-8 -*-
"""文稿 AI 清理 / 摘要 / 改写，以及 Markdown → Word（真实表格）。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from openai import OpenAI

from config import (
    DASHSCOPE_API_KEY,
    DOWNLOAD_DIR,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
)
from tools.file_utils import ensure_unique, public_result, resolve_local_path, safe_stem, save_bytes
from tools.md_docx import markdown_to_docx_bytes

_MODES = {
    "clean": "清理口语化、重复与无关内容，保留事实与结构，输出通顺书面中文。",
    "summary": "用简洁中文总结要点，分条列出，不超过原文 30%。",
    "rewrite": "在保留原意前提下改写得更清晰专业，适合实训报告。",
    "outline": "提取层级大纲（一、二、三 / 1.1 等），不要扩写正文。",
    "to_word": "将 Markdown/文稿原样整理为适合导出 Word 的 Markdown（保留标题与管道表）。",
}

_PRESERVE_TABLE_RULE = (
    "硬性格式要求：若原文含 Markdown 管道表（| 列 |），必须完整保留为多行管道表，"
    "含表头分隔行 |---|，禁止压成一段话或用空格对齐冒充表格；"
    "禁止删除表格；单元格内不要加多余装饰符。"
)


def _read_input(text: str = "", file_path: str = "") -> str:
    if (text or "").strip():
        return text.strip()
    if (file_path or "").strip():
        p = resolve_local_path(file_path)
        if p.suffix.lower() == ".zip":
            raise ValueError(
                "process_text 不支持 ZIP；若要做项目分析请用 analyze_project_or_resume，"
                "若要转换图片/音频请说明「转成 jpg/mp3」。"
            )
        if p.suffix.lower() == ".docx":
            from services.codec_fix import open_docx

            doc = open_docx(p)
            parts = [x.text for x in doc.paragraphs if (x.text or "").strip()]
            for ti, tbl in enumerate(doc.tables):
                rows = []
                for row in tbl.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    rows.append("| " + " | ".join(cells) + " |")
                if rows and len(rows) >= 1:
                    # 补分隔行便于再导出为表
                    ncol = rows[0].count("|") - 1
                    sep = "|" + "|".join(["---"] * max(ncol, 1)) + "|"
                    parts.append("\n\n".join([rows[0], sep] + rows[1:]))
            return "\n\n".join(parts)
        if p.suffix.lower() == ".pdf" or p.read_bytes()[:4] == b"%PDF":
            from tools.research import _read_pdf_text

            return _read_pdf_text(p)
        from services.codec_fix import read_text_fallback

        return read_text_fallback(p)
    raise ValueError("请提供 text 或 file_path")


def _want_docx(
    *,
    mode: str,
    output_format: str,
    output_name: str,
    requirement: str,
    content: str,
) -> bool:
    blob = f"{mode} {output_format} {output_name} {requirement}".lower()
    if any(k in blob for k in ("docx", "word", "转成word", "转word", "导出word", "to_word", "to_docx")):
        return True
    fmt = (output_format or "").strip().lower().lstrip(".")
    if fmt in ("docx", "word", "doc"):
        return True
    if (output_name or "").lower().endswith(".docx"):
        return True
    if mode in ("to_word", "to_docx", "docx"):
        return True
    # Markdown 含表格/标题时，默认出 Word 更清晰
    if re.search(r"(?m)^#{1,6}\s+\S", content or "") and "|" in (content or ""):
        if "md" not in blob and "markdown" not in blob:
            return True
    return False


def _passthrough(mode: str, requirement: str, output_format: str) -> bool:
    """纯格式转换：不跑 LLM，避免破坏表格。"""
    blob = f"{mode} {requirement} {output_format}".lower()
    if mode in ("to_word", "to_docx", "docx", "passthrough", "convert"):
        return True
    keys = ("转成word", "转word", "导出word", "md转word", "markdown转word", "转成docx", "导出docx")
    return any(k in blob for k in keys)


def process_text(
    text: str = "",
    file_path: str = "",
    mode: str = "clean",
    save_output: bool = True,
    output_name: str = "",
    output_format: str = "auto",
    requirement: str = "",
) -> dict:
    """
    对文本或本地文件做 AI 处理，并可导出 Word（Markdown 管道表 → 真实表格）。
    mode: clean | summary | rewrite | outline | to_word
    output_format: auto | md | docx | txt
    """
    mode = (mode or "clean").strip().lower()
    if mode in ("to_docx", "docx", "convert", "passthrough"):
        mode = "to_word"
    if mode not in _MODES:
        raise ValueError(f"mode 应为 {list(_MODES)}")

    content = _read_input(text, file_path)
    if not content:
        raise ValueError("输入内容为空")

    skip_llm = _passthrough(mode, requirement, output_format)
    if skip_llm:
        out_text = content.strip()
        used_mode = "to_word"
    else:
        key = (DASHSCOPE_API_KEY or "").strip()
        if not key:
            raise RuntimeError("需要配置 DASHSCOPE_API_KEY / DSZ_KEY")
        client = OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=LLM_TIMEOUT)
        system = (
            f"你是文稿处理助手。{_MODES[mode]}"
            f"{_PRESERVE_TABLE_RULE}"
            "只输出结果正文（可用 Markdown 标题与管道表），不要解释。"
        )
        resp = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": content[:30000]},
            ],
            temperature=LLM_TEMPERATURE,
        )
        out_text = (resp.choices[0].message.content or "").strip()
        used_mode = mode

    want_docx = _want_docx(
        mode=used_mode,
        output_format=output_format,
        output_name=output_name,
        requirement=requirement,
        content=out_text,
    )
    # 显式要 md 时不强转
    fmt_req = (output_format or "auto").strip().lower().lstrip(".")
    if fmt_req in ("md", "markdown", "txt"):
        want_docx = False

    result = {
        "ok": True,
        "mode": used_mode,
        "text": out_text if not want_docx else out_text[:4000],
        "chars": len(out_text),
        "output_format": "docx" if want_docx else (fmt_req if fmt_req not in ("", "auto") else "md"),
    }

    if not save_output:
        return result

    stem = (output_name or "").strip()
    if stem:
        stem = Path(stem).stem
    elif file_path:
        try:
            src = resolve_local_path(file_path)
            stem = f"{src.stem}_{used_mode}" if used_mode != "to_word" else f"{src.stem}"
        except Exception:
            stem = f"text_{used_mode}"
    else:
        stem = f"text_{used_mode}"

    if want_docx:
        title = stem.replace("_", " ")
        raw = markdown_to_docx_bytes(out_text, title=title)
        out_path = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(stem)}.docx")
        out_path.write_bytes(raw)
        result.update(public_result(out_path))
        result["message"] = (
            f"已导出 Word（标题/正文按黑体·宋体规范，表格为三线表）："
            f"`workspace/downloads/{out_path.name}`"
        )
        # 全量正文仍给下载，聊天里只放摘要避免刷屏
        result["text"] = (
            f"（已生成 Word，正文约 {len(out_text)} 字，含 Markdown 表格已正确转换）\n\n"
            + out_text[:1200]
            + ("…" if len(out_text) > 1200 else "")
        )
    else:
        ext = ".txt" if fmt_req == "txt" else ".md"
        path = save_bytes(out_text.encode("utf-8"), stem, default_ext=ext)
        result.update(public_result(path))
        result["message"] = f"已保存 `workspace/downloads/{path.name}`"

    return result
