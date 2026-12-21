# -*- coding: utf-8 -*-
"""制作模式：项目/简历分析自动执行，避免被 ZIP 转图误抢。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import DOWNLOAD_DIR, UPLOAD_DIR, WORKSPACE
from services.auto_zip_convert import is_project_analysis_intent
from tools.file_utils import resolve_local_path

_ANALYSIS_EXTS = {".zip", ".docx", ".md", ".txt", ".pdf"}


def _extract_refs(text: str) -> List[str]:
    raw = text or ""
    found: List[str] = []
    patterns = [
        r'["\']([^"\']+?\.(?:zip|docx|md|txt|pdf))["\']',
        r"([A-Za-z]:[\\/][^\s\"'<>]+\.(?:zip|docx|md|txt|pdf))",
        r"((?:workspace|uploads|downloads)[\\/][^\s\"'<>]+\.(?:zip|docx|md|txt|pdf))",
        r"([\w.\u4e00-\u9fff\-]+?\.(?:zip|docx|md|txt|pdf))",
    ]
    for pat in patterns:
        for m in re.finditer(pat, raw, flags=re.I):
            item = (m.group(1) or "").strip().strip("`")
            if item and Path(item).suffix.lower() in _ANALYSIS_EXTS and item not in found:
                found.append(item)
    return found


def _resolve_file(ref: str) -> Optional[Path]:
    try:
        p = resolve_local_path(ref)
        if p.is_file() and p.suffix.lower() in _ANALYSIS_EXTS:
            return p
    except Exception:
        pass
    name = Path(ref.replace("\\", "/")).name
    for base in (UPLOAD_DIR, DOWNLOAD_DIR, WORKSPACE):
        cand = (base / name).resolve()
        if cand.is_file() and cand.suffix.lower() in _ANALYSIS_EXTS:
            return cand
    return None


def _guess_analysis_type(text: str) -> str:
    t = text or ""
    if any(k in t for k in ("面试题", "出面试题", "interview")):
        return "interview"
    if any(k in t for k in ("简历", "resume", "履历")):
        optimize_keys = (
            "优化", "改写", "润色", "重写", "改一改", "帮我改",
            "polish", "rewrite", "optimize",
        )
        analyze_keys = (
            "分析", "点评", "诊断", "评估", "审阅", "看看这份", "分析一下",
            "review",
        )
        # 「优化」优先；仅说「分析简历」走分析报告，禁止误走改写
        if any(k in t for k in optimize_keys):
            return "resume"
        if any(k in t for k in analyze_keys):
            return "resume_review"
        return "resume_review"
    return "project"


def detect_project_analyze(
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Tuple[Path, str]]:
    """
    当前消息有分析意图，且能解析到可分析文件时返回 (path, analysis_type)。
    """
    _ = history
    text = (user_text or "").strip()
    if not text or not is_project_analysis_intent(text):
        return None
    # 明确媒体转换时不抢
    if re.search(r"转成\s*(jpg|jpeg|png|webp|mp3|wav)", text, flags=re.I):
        return None

    paths: List[Path] = []
    for ref in _extract_refs(text):
        p = _resolve_file(ref)
        if p and p not in paths:
            paths.append(p)
    if not paths:
        return None

    # 多文件时优先 zip，其次 docx，再 md/txt
    def rank(p: Path) -> int:
        s = p.suffix.lower()
        return {".zip": 0, ".docx": 1, ".md": 2, ".txt": 3, ".pdf": 4}.get(s, 9)

    paths.sort(key=rank)
    return paths[0], _guess_analysis_type(text)


def run_project_analyze_auto(
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    detected = detect_project_analyze(user_text, history)
    if not detected:
        return None
    path, analysis_type = detected
    from tools.research import analyze_project_or_resume

    args = {
        "file_path": str(path),
        "analysis_type": analysis_type,
        "content": "",
    }
    try:
        result = analyze_project_or_resume(**args)
    except Exception as e:
        reply = (
            f"项目分析失败：{e}\n\n"
            f"- 文件：`{path.name}`\n"
            f"- 类型：{analysis_type}\n"
        )
        return {
            "tool": "analyze_project_or_resume",
            "arguments": args,
            "result": {"ok": False, "error": str(e)},
            "reply": reply,
        }

    report = (result.get("report") or "").strip()
    msg = (result.get("message") or "分析完成").strip()
    reply = f"{msg}\n\n{report}" if report else msg
    docx = (result.get("docx_filename") or result.get("resume_docx") or "").strip()
    if docx:
        atype = (result.get("analysis_type") or analysis_type or "").strip()
        if atype == "resume" and result.get("format_preserved"):
            label = "优化简历 Word（保留原模板版式）"
        elif atype == "resume":
            label = "优化简历 Word"
        elif atype == "resume_review":
            label = "简历分析 Word"
        else:
            label = "Word"
        link = f"`workspace/downloads/{docx}`"
        if link not in reply:
            reply = reply.rstrip() + f"\n\n- {label}：{link}\n"
    return {
        "tool": "analyze_project_or_resume",
        "arguments": args,
        "result": result,
        "reply": reply,
    }
