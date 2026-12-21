# -*- coding: utf-8 -*-
"""制作模式：Word 模板填表自动执行，避免模型空口返回空模板。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import UPLOAD_DIR
from tools.file_utils import resolve_local_path

_FILL_EXTS = (".docx", ".pdf", ".doc", ".odt")


def _extract_doc_refs(text: str) -> List[str]:
    raw = text or ""
    found: List[str] = []
    ext_alt = "|".join(e.lstrip(".") for e in _FILL_EXTS)
    patterns = [
        rf'["\']([^"\']+?\.(?:{ext_alt}))["\']',
        rf"([A-Za-z]:[\\/][^\s\"'<>]+\.(?:{ext_alt}))",
        rf"((?:workspace|uploads|downloads)[\\/][^\s\"'<>]+\.(?:{ext_alt}))",
        rf"([\w.\u4e00-\u9fff\-]+?\.(?:{ext_alt}))",
    ]
    for pat in patterns:
        for m in re.finditer(pat, raw, flags=re.I):
            item = (m.group(1) or "").strip().strip("`")
            low = item.lower()
            if item and any(low.endswith(e) for e in _FILL_EXTS) and item not in found:
                found.append(item)
    return found


def _resolve_doc(ref: str) -> Optional[Path]:
    try:
        p = resolve_local_path(ref)
        if p.is_file() and p.suffix.lower() in _FILL_EXTS:
            return p
    except Exception:
        pass
    name = Path(ref.replace("\\", "/")).name
    cand = (UPLOAD_DIR / name).resolve()
    if cand.is_file() and cand.suffix.lower() in _FILL_EXTS:
        return cand
    return None


def _pick_source_template(paths: List[Path]) -> Optional[Tuple[Path, Path]]:
    if len(paths) < 2:
        return None

    a, b = paths[0], paths[1]
    an, bn = a.name, b.name
    a_tpl = "模板" in an or "template" in an.lower()
    b_tpl = "模板" in bn or "template" in bn.lower()
    if a_tpl and not b_tpl:
        return b, a
    if b_tpl and not a_tpl:
        return a, b
    # PDF 更常作模板；同格式时体积更大的多为源正文
    a_pdf = a.suffix.lower() == ".pdf"
    b_pdf = b.suffix.lower() == ".pdf"
    if a_pdf and not b_pdf:
        return b, a
    if b_pdf and not a_pdf:
        return a, b
    if a.stat().st_size >= b.stat().st_size:
        return a, b
    return b, a


def detect_template_fill(
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Tuple[Path, Path]]:
    """
    仅当「当前消息」出现模板意图，且能解析到至少 2 个文档（docx/pdf 等）时自动执行。
    路径优先取自本轮正文；不足时再从近期 history / 附件脚注补齐（同窗续作）。
    禁止无路径时扫整个 uploads 瞎选文件；分析/资讯/数据集等意图不抢答。
    """
    text = (user_text or "").strip()
    if not text:
        return None

    from services.auto_zip_convert import (
        is_dataset_intent,
        is_news_intent,
        is_project_analysis_intent,
        is_template_fill_intent,
    )

    if is_project_analysis_intent(text) or is_dataset_intent(text) or is_news_intent(text):
        return None
    if not is_template_fill_intent(text):
        return None

    blob = text
    if history:
        # 同窗附件常只在上一轮 user 消息里带「文件路径:」
        for m in reversed(list(history)[-8:]):
            if not isinstance(m, dict):
                continue
            if (m.get("role") or "") != "user":
                continue
            c = m.get("content")
            if isinstance(c, str) and c.strip():
                blob = f"{blob}\n{c}"

    refs = _extract_doc_refs(blob)
    paths: List[Path] = []
    for ref in refs:
        p = _resolve_doc(ref)
        if p and p not in paths:
            paths.append(p)
    if len(paths) < 2:
        return None
    return _pick_source_template(paths[:2] if len(paths) == 2 else paths)


def run_template_fill_auto(
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    detected = detect_template_fill(user_text, history)
    if not detected:
        return None
    src, tpl = detected
    from tools.template_fill import fill_template

    args = {
        "source_path": str(src),
        "template_path": str(tpl),
        "use_llm": True,
    }
    try:
        result = fill_template(**args)
    except Exception as e:
        reply = (
            f"模板填表失败：{e}\n\n"
            f"- 源：`{src.name}`\n"
            f"- 模板：`{tpl.name}`\n"
        )
        return {
            "tool": "fill_word_template",
            "arguments": args,
            "result": {"ok": False, "error": str(e)},
            "reply": reply,
        }

    fname = result.get("filename") or ""
    filled = result.get("filled_count", 0)
    slots = result.get("slot_count", 0)
    # 只给一份 Word：正文不列中间稿；下载入口交给「最终文档」footer / linkify
    msg = (result.get("message") or "已完成模板填表").split("；输出")[0].split("，输出")[0].rstrip("；， ")
    reply = (
        f"{msg}。\n\n"
        f"源文档：{src.name}；模板：{tpl.name}；写入槽位 {filled}/{slots}。\n"
        f"请下载下方最终 Word（`{fname}`），无需其它 md/html 中间文件。\n"
    )
    if result.get("warning"):
        reply += f"\n注意：{result['warning']}\n"
    if int(filled or 0) <= 0:
        reply += "\n（本次未写入有效正文，请勿使用该空模板文件。）\n"
    return {
        "tool": "fill_word_template",
        "arguments": args,
        "result": result,
        "reply": reply,
    }
