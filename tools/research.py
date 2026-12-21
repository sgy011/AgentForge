"""每日资讯 / AI 分析 / 云智答疑（复用原项目能力，不改其代码）"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from openai import OpenAI
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import (
    DASHSCOPE_API_KEY,
    DOWNLOAD_DIR,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
)
from tools.file_utils import ensure_unique, public_result, resolve_local_path, safe_stem, save_bytes




def _looks_like_model_thinking(text: str) -> bool:
    """识别误把思考/分析过程当成简历正文的内容。"""
    s = (text or "")[:4000]
    markers = (
        "原始材料分析",
        "优化策略",
        "硬性要求：",
        "严格输出 JSON",
        "我需要先",
        "让我分析",
        "思考过程",
        "内部推理",
        "不要输出思考",
        "用户要的是「可直接投递",
        "当前是2025",
        "当前年份是2025",
    )
    hits = sum(1 for m in markers if m in s)
    if hits >= 2:
        return True
    if "优化后简历" in s[:80] and ("硬性要求" in s or "原始材料" in s):
        return True
    return False


def _parse_resume_optimize_json(raw: str) -> Dict[str, str]:
    """从模型输出解析 title / resume_text / change_summary；拒绝思考过程落盘。"""
    import re

    from vendor.openai_compat import extract_json_object_text

    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    data: Dict[str, Any] = {}
    candidates = [text, extract_json_object_text(text)]
    for cand in candidates:
        if not cand:
            continue
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict) and (obj.get("resume_text") or obj.get("title")):
                data = obj
                break
        except Exception:
            continue
    if not data:
        blob = extract_json_object_text(raw or "")
        if blob:
            try:
                obj = json.loads(blob)
                if isinstance(obj, dict):
                    data = obj
            except Exception:
                # 尝试修复截断 JSON：补全引号与括号
                try:
                    fixed = blob.rstrip()
                    if '"resume_text"' in fixed and not fixed.endswith("}"):
                        if fixed.count('"') % 2 == 1:
                            fixed += '"'
                        fixed += "}" * max(0, fixed.count("{") - fixed.count("}"))
                        obj = json.loads(fixed)
                        if isinstance(obj, dict):
                            data = obj
                except Exception:
                    data = {}

    title = str((data or {}).get("title") or "").strip()
    resume_text = str((data or {}).get("resume_text") or "").strip()
    change_summary = str((data or {}).get("change_summary") or "").strip()

    if _looks_like_model_thinking(resume_text):
        resume_text = ""
    if not resume_text or len(resume_text) < 80:
        raise RuntimeError(
            "模型未返回可用的优化简历正文（可能混入了思考过程）。请重试「AI 修改简历」。"
        )
    if _looks_like_model_thinking(change_summary):
        change_summary = "- 已按求职表达与 STAR 原则润色，并校正时间线表述"

    return {
        "title": title or "优化后简历",
        "resume_text": resume_text,
        "change_summary": change_summary or "- 已按求职表达与 STAR 原则润色",
    }


def _strip_meta_sections_from_resume(text: str) -> str:
    """去掉误写入正文的标题/优化说明，保证 Word 可直接投递。"""
    import re

    body = (text or "").strip()
    if not body:
        return ""
    # 去掉文首一级标题（如「张三-AI应用开发-实习版」），保留 ## 小节
    lines = body.splitlines()
    if lines and re.match(r"^#\s+[^#\s]", lines[0].strip()):
        body = "\n".join(lines[1:]).strip()
    # 从「本次主要优化点 / 优化说明」及其后全部裁掉（点评只进报告，不进简历正文）
    body = re.split(
        r"\n#{0,3}\s*本次主要优化点\b|"
        r"\n#{0,3}\s*优化说明\b|"
        r"\n#{0,3}\s*优化点评\b|"
        r"\n#{0,3}\s*修改建议\b|"
        r"\n##?\s*change_summary\b",
        body,
        maxsplit=1,
    )[0].strip()
    # 文首来源备注整行去掉
    body = re.sub(r"(?m)^[ \t]*材料来自[^\n]*\n?", "", body).strip()
    return body


# 简历常见章节名（导出前强制变成 ## 并前后空行，避免 Word 粘成一大段）
_RESUME_SECTION_NAMES = (
    "个人信息",
    "基本信息",
    "求职意向",
    "教育经历",
    "教育背景",
    "荣誉证书",
    "获奖情况",
    "证书奖项",
    "项目经历",
    "项目经验",
    "实习经历",
    "工作经历",
    "校园经历",
    "专业技能",
    "技能特长",
    "技能清单",
    "自我评价",
    "自我鉴定",
    "科研成果",
)


def _split_inline_section_titles(text: str) -> str:
    """
    把粘在段落/列表末尾的章节名拆成独立行。
    例：「…模块。自我评价 具备…」→ 上一段 + ## 自我评价 + 后文
    """
    import re

    names = "|".join(re.escape(n) for n in _RESUME_SECTION_NAMES)
    # 行内出现章节名（前面已有正文）时切开
    inline = re.compile(
        rf"^(?P<head>.{{1,500}}?)(?P<sec>{names})\s*[:：]?\s*(?P<tail>.*)$"
    )
    # 仅章节名开头但后面还有正文：自我评价具备… / ## 自我评价 具备…
    leading = re.compile(
        rf"^(?:#{{1,3}}\s*)?(?P<sec>{names})\s*[:：]?\s*(?P<tail>.+)$"
    )

    out_lines: list[str] = []
    for line in (text or "").split("\n"):
        st = line.strip()
        if not st:
            out_lines.append("")
            continue
        # 已是单独一行的 ## 章节，保留
        if re.match(rf"^#{{1,3}}\s*({names})\s*$", st):
            out_lines.append(st)
            continue
        if re.match(rf"^({names})\s*[:：]?\s*$", st):
            out_lines.append(st)
            continue

        m = leading.match(st)
        if m and m.group("tail").strip():
            out_lines.append(f"## {m.group('sec')}")
            out_lines.append("")
            out_lines.append(m.group("tail").strip())
            continue

        m2 = inline.match(st)
        if m2 and m2.group("head").strip() and m2.group("sec"):
            head = m2.group("head").strip().rstrip("。．.;；、,，")
            # 避免误伤：head 太短且像项目名一部分时跳过（极少见）
            if len(head) >= 4:
                # 去掉 head 末尾可能的列表符残留后的空白
                out_lines.append(head)
                out_lines.append("")
                out_lines.append(f"## {m2.group('sec')}")
                out_lines.append("")
                tail = (m2.group("tail") or "").strip()
                if tail:
                    out_lines.append(tail)
                continue

        out_lines.append(st)
    return "\n".join(out_lines)


def _break_long_para_for_resume(text: str) -> str:
    """自我评价等大段按句号拆成短段，避免贴成一整块。"""
    import re

    lines = (text or "").split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        st = ln.strip()
        out.append(ln)
        # 章节标题后的超长非列表段 → 按句拆开
        if re.match(r"^##\s+(自我评价|自我鉴定|专业技能|技能特长)\s*$", st):
            i += 1
            while i < len(lines) and not lines[i].strip():
                out.append(lines[i])
                i += 1
            buf: list[str] = []
            while i < len(lines):
                nxt = lines[i].strip()
                if not nxt:
                    break
                if nxt.startswith("##") or nxt.startswith("**") or re.match(
                    r"^[-*•]", nxt
                ):
                    break
                buf.append(nxt)
                i += 1
            blob = "".join(buf)
            if len(blob) > 80:
                sents = re.split(r"(?<=[。！？])\s*", blob)
                sents = [s.strip() for s in sents if s.strip()]
                for s in sents:
                    out.append(s)
                    out.append("")
            else:
                for b in buf:
                    out.append(b)
            continue
        i += 1
    return "\n".join(out)


def _structure_resume_text(text: str) -> str:
    """
    把模型输出整理成「章节分明」的 Markdown：
    - 常见章节名 → ## 标题，前后空行（含粘在段尾的「自我评价」等）
    - 项目行（名称 | 时间）前后空行（含误写成 - 列表的项目名）
    - 职责行统一为 - 列表；过长句按分号拆开
    - 保证节与节、项目与项目之间至少空一行
    """
    import re

    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""

    # 无论是否已有换行，都先拆开行内章节名
    raw = _split_inline_section_titles(raw)

    # 几乎无换行的糊成一块文本：按章节名切开（已有 Markdown 标题则跳过）
    if raw.count("\n") < 3 and len(raw) > 120 and "## " not in raw:
        for name in _RESUME_SECTION_NAMES:
            raw = re.sub(
                rf"(?<![#\w])\s*({re.escape(name)})\s*[:：]?\s*",
                rf"\n\n## \1\n\n",
                raw,
                count=1,
            )
        raw = raw.strip()

    section_re = re.compile(
        r"^(?:#{1,3}\s*)?("
        + "|".join(re.escape(n) for n in _RESUME_SECTION_NAMES)
        + r")\s*[:：]?\s*$"
    )
    # 项目标题：「名称 | 时间」或「时间 …… 名称」
    project_re = re.compile(
        r"^(.{2,100}?)\s*[|｜]\s*(20\d{2}[\.年/\-].{0,40})\s*$"
        r"|^【[^】]{2,50}】\s*(20\d{2}.*)?$"
        r"|^.{2,80}[（(]\s*20\d{2}[\.年/\-].{0,30}[）)]\s*$"
    )
    # 时间在前：2025.12 - 2026.06 ..... 智城通 / 2025.12—2026.06  智城通
    date_first_re = re.compile(
        r"^(?P<d1>20\d{2}[\./]\d{1,2})\s*[-–—~～至到]{1,2}\s*"
        r"(?P<d2>20\d{2}[\./]\d{1,2}|至今|现在|进行中)"
        r"(?:\s*[.．·…]{2,}\s*|\s{2,}|\s+)"
        r"(?P<name>.{1,40})$"
    )
    # 粘在职责句末尾的「…评估2025.12-2026.06……智城通」
    inline_date_proj_re = re.compile(
        r"^(?P<head>.{8,}?)"
        r"(?P<d1>20\d{2}[\./]\d{1,2})\s*[-–—~～至到]{1,2}\s*"
        r"(?P<d2>20\d{2}[\./]\d{1,2}|至今|现在|进行中)"
        r"\s*[.．·…]{2,}\s*"
        r"(?P<name>.{1,40})$"
    )
    bullet_re = re.compile(r"^([-*•·▪◦]|\d+[.)、])\s+(.+)$")

    def _norm_date_range(d1: str, d2: str) -> str:
        return f"{d1.replace('/', '.')} - {d2.replace('/', '.')}"

    def _as_project_title(s: str) -> Optional[str]:
        t = (s or "").strip()
        t = re.sub(r"^#{1,6}\s+", "", t).strip()
        t = re.sub(r"^\*\*(.+)\*\*$", r"\1", t).strip()
        bm = bullet_re.match(t)
        if bm:
            t = bm.group(2).strip()
        # 去掉标题行里的点线领导人
        t_compact = re.sub(r"[.．·…]{2,}", " ", t).strip()
        t_compact = re.sub(r"\s{2,}", " ", t_compact)
        m = date_first_re.match(t) or date_first_re.match(t_compact)
        if m:
            name = (m.group("name") or "").strip(" .．·…")
            if name and len(name) <= 40:
                return f"{name} | {_norm_date_range(m.group('d1'), m.group('d2'))}"
        if project_re.match(t) and len(t) <= 120:
            return t
        if project_re.match(t_compact) and len(t_compact) <= 120:
            return t_compact
        return None

    def _split_duty(s: str) -> list[str]:
        """含分号的职责拆成多条；末尾粘着的「时间……项目名」拆出。"""
        t = (s or "").strip()
        if not t:
            return []
        # 若职责里又粘了章节名，先切开由上层处理
        for name in _RESUME_SECTION_NAMES:
            if name in t and not t.startswith(name):
                idx = t.find(name)
                if idx >= 4:
                    left = t[:idx].strip().rstrip("。．.;；")
                    right = t[idx:].strip()
                    parts = _split_duty(left) if left else []
                    return parts + [right]
        # 末尾粘着下一项目时间行
        im = inline_date_proj_re.match(t)
        if im:
            head = im.group("head").strip().rstrip("。．.;；、,，")
            title = (
                f"{im.group('name').strip()} | "
                f"{_norm_date_range(im.group('d1'), im.group('d2'))}"
            )
            parts = _split_duty(head) if head else []
            return parts + [f"__PROJECT__{title}"]
        # 整行就是时间……名称
        if date_first_re.match(t) or _as_project_title(t):
            title = _as_project_title(t)
            if title:
                return [f"__PROJECT__{title}"]
        parts = re.split(r"[；;]\s*", t)
        parts = [p.strip(" 。．") for p in parts if p.strip()]
        if len(parts) >= 2:
            return parts
        return [t]

    out: list[str] = []
    prev_blank = True
    in_project_bullets = False

    def _ensure_blank() -> None:
        nonlocal prev_blank
        if out and not prev_blank:
            out.append("")
            prev_blank = True

    def _emit_project(title: str) -> None:
        nonlocal prev_blank, in_project_bullets
        _ensure_blank()
        out.append(f"**{title}**")
        out.append("")
        prev_blank = True
        in_project_bullets = True

    def _emit_duties(text_body: str) -> None:
        nonlocal prev_blank, in_project_bullets
        name_pat = (
            r"^("
            + "|".join(re.escape(n) for n in _RESUME_SECTION_NAMES)
            + r")\s*[:：]?\s*(.*)$"
        )
        for piece in _split_duty(text_body):
            if piece.startswith("__PROJECT__"):
                _emit_project(piece[len("__PROJECT__") :])
                continue
            sec_m = re.match(name_pat, piece)
            if sec_m and sec_m.group(1) in _RESUME_SECTION_NAMES:
                _ensure_blank()
                out.append(f"## {sec_m.group(1)}")
                out.append("")
                prev_blank = True
                in_project_bullets = False
                rest = (sec_m.group(2) or "").strip()
                if rest:
                    out.append(rest)
                    prev_blank = False
                continue
            # 单独一行的时间……项目名
            pt = _as_project_title(piece)
            if pt and (
                date_first_re.match(piece.strip())
                or re.search(r"[.．·…]{2,}", piece)
                or "|" in piece
                or "｜" in piece
            ):
                _emit_project(pt)
                continue
            out.append(f"- {piece}")
            prev_blank = False

    for line in raw.split("\n"):
        st = line.strip()
        if not st:
            _ensure_blank()
            continue

        sm = section_re.match(st)
        if sm:
            _ensure_blank()
            out.append(f"## {sm.group(1)}")
            out.append("")
            prev_blank = True
            in_project_bullets = False
            continue

        proj = _as_project_title(st)
        if proj:
            _emit_project(proj)
            continue

        bm = bullet_re.match(st)
        if bm:
            _emit_duties(bm.group(2).strip())
            continue

        if in_project_bullets and 2 < len(st) < 280 and not st.startswith("##"):
            _emit_duties(st)
            continue

        out.append(st)
        prev_blank = False
        in_project_bullets = False

    result_lines: list[str] = []
    for ln in out:
        if ln.startswith("## "):
            if result_lines and result_lines[-1] != "":
                result_lines.append("")
            # 重要收尾节再多空一行
            if any(ln.startswith(f"## {n}") for n in ("自我评价", "自我鉴定", "专业技能")):
                if result_lines and result_lines[-1] == "" and len(result_lines) >= 2:
                    if result_lines[-2] != "":
                        result_lines.append("")
            result_lines.append(ln)
            result_lines.append("")
            continue
        if ln == "":
            if result_lines and result_lines[-1] != "":
                result_lines.append("")
            continue
        if ln.startswith("**") and ln.endswith("**") and result_lines:
            if result_lines[-1] != "":
                result_lines.append("")
            if len(result_lines) >= 2 and result_lines[-2] != "":
                result_lines.append("")
        result_lines.append(ln)
    while result_lines and result_lines[-1] == "":
        result_lines.pop()
    structured = "\n".join(result_lines).strip()
    return _break_long_para_for_resume(structured).strip()

    result_lines: list[str] = []
    for ln in out:
        if ln.startswith("## "):
            if result_lines and result_lines[-1] != "":
                result_lines.append("")
            result_lines.append(ln)
            result_lines.append("")
            continue
        if ln == "":
            if result_lines and result_lines[-1] != "":
                result_lines.append("")
            continue
        if ln.startswith("**") and ln.endswith("**") and result_lines:
            # 项目与上一块之间多空一行，视觉上明显隔开
            if result_lines[-1] != "":
                result_lines.append("")
            if len(result_lines) >= 2 and result_lines[-2] != "":
                result_lines.append("")
        result_lines.append(ln)
    while result_lines and result_lines[-1] == "":
        result_lines.pop()
    return "\n".join(result_lines).strip()


def _export_resume_docx_from_text(
    resume_text: str,
    *,
    title: str = "",
    change_summary: str = "",
    stem: str = "优化简历",
    format_preserved: bool = False,
) -> dict:
    """将简历正文落成 Word（无文档大标题；下载名由上传文件名决定）。"""
    import re

    from tools.md_docx import markdown_to_docx_bytes

    body = _structure_resume_text(
        _strip_meta_sections_from_resume(_clean_resume_source_text(resume_text))
    )
    if len(body) < 40:
        raise RuntimeError("简历正文过短，无法导出")
    summary = (change_summary or "").strip() or "- 已导出简历正文"
    base = (stem or "").strip() or "优化简历"
    if not base.endswith("_优化") and base not in ("优化简历", "粘贴简历_优化"):
        base = f"{base}_优化"
    display = (title or "").strip() or re.sub(r"_优化$", "", base) or "优化后简历"
    # 简历 Word：分节排版、无文首大标题；避免 Aspose 水印
    docx_bytes = markdown_to_docx_bytes(
        body + "\n", title=display, include_title=False, resume_layout=True
    )
    docx_path = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(base)}.docx")
    docx_path.write_bytes(docx_bytes)
    result = public_result(docx_path)
    result["analysis_type"] = "resume"
    result["title"] = display
    result["resume_text"] = body
    result["change_summary"] = summary
    result["report"] = f"## 本次主要优化点\n\n{summary}\n\n---\n\n{body}\n"
    result["docx_filename"] = docx_path.name
    result["docx_path"] = str(docx_path.resolve())
    result["resume_docx"] = docx_path.name
    result["filename"] = docx_path.name
    result["message"] = f"简历已生成 Word：`workspace/downloads/{docx_path.name}`"
    result["ok"] = True
    result["format_preserved"] = bool(format_preserved)
    return result


def _finalize_resume_optimize(
    raw_out: str,
    *,
    file_path: str = "",
    content: str = "",
    fallback_text: str = "",
    title_hint: str = "",
    output_stem: str = "",
) -> dict:
    """将模型输出落成优化简历 Word；解析失败时回退到原文导出。"""
    stem = (output_stem or "").strip()
    if not stem and file_path:
        try:
            stem = resolve_local_path(file_path).stem
        except Exception:
            stem = ""
    if not stem and (title_hint or "").strip():
        stem = title_hint.strip()
    if not stem and (content or "").strip():
        stem = "粘贴简历"
    if not stem:
        stem = "优化简历"

    display_title = (title_hint or "").strip() or stem

    try:
        parsed = _parse_resume_optimize_json(raw_out)
        # 忽略模型自拟的「岗位-实习版」大标题，历史/下载名用文件名
        return _export_resume_docx_from_text(
            parsed["resume_text"],
            title=display_title,
            change_summary=parsed["change_summary"],
            stem=stem,
            format_preserved=False,
        )
    except Exception as parse_err:
        fb = (fallback_text or content or "").strip()
        if "用户额外要求" in fb:
            fb = fb.split("用户额外要求", 1)[0].strip()
        if len(fb) >= 80 and not _looks_like_model_thinking(fb):
            return _export_resume_docx_from_text(
                fb,
                title=display_title,
                change_summary=(
                    "- 模型未返回合法优化 JSON，已回退导出可读正文\n"
                    f"- 原因：{type(parse_err).__name__}"
                ),
                stem=stem,
            )
        raise RuntimeError(
            f"模型未返回可用的优化简历正文（{parse_err}）。请重试「AI 修改简历」。"
        ) from parse_err


def _resume_docx_name_score(stem: str, hint: str = "") -> float:
    """给 uploads 里的 .docx 打分：越像简历越高；手册/合同等扣分。"""
    name = (stem or "").strip().lower()
    hint_l = (hint or "").strip().lower()
    if not name:
        return -99.0
    score = 0.0
    for k in ("简历", "resume", "cv", "求职", "个人简历"):
        if k.lower() in name:
            score += 8.0
    for k in ("手册", "合同", "实验", "讲义", "笔记", "需求分析", "报告", "模板", "作业"):
        if k.lower() in name:
            score -= 12.0
    if hint_l:
        # 与 PDF 主名相近（简历.pdf ↔ 简历.docx / 个人简历.docx）
        if hint_l in name or name in hint_l:
            score += 6.0
        hint_core = re.sub(r"[_\-\d]+$", "", hint_l)
        name_core = re.sub(r"[_\-\d]+$", "", name)
        if hint_core and hint_core == name_core:
            score += 4.0
    return score


def _pick_resume_docx_for_format(hint_path: Optional[Path] = None) -> Optional[Path]:
    """在 uploads 中挑一份最像「简历原件」的 .docx，供保版式原位改写。"""
    try:
        from config import UPLOAD_DIR
    except Exception:
        return None
    hint = ""
    roots: List[Path] = [Path(UPLOAD_DIR)]
    if hint_path is not None:
        hint = Path(hint_path).stem
        parent = Path(hint_path).resolve().parent
        if parent not in roots:
            roots.insert(0, parent)
        # 同主名 .docx 优先
        sibling = parent / f"{Path(hint_path).stem}.docx"
        if sibling.is_file():
            return sibling
    cands: List[Path] = []
    for root in roots:
        try:
            cands.extend([p for p in root.glob("*.docx") if p.is_file()])
        except Exception:
            continue
    if not cands:
        return None
    # 去重
    uniq: Dict[str, Path] = {}
    for p in cands:
        uniq[str(p.resolve())] = p
    scored = [
        (_resume_docx_name_score(p.stem, hint), p.stat().st_mtime, p)
        for p in uniq.values()
    ]
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best_score, _mt, best = scored[0]
    if best_score < 0:
        return None
    return best


def _pdf_import_layout_broken(docx_path: Path) -> bool:
    """识别 PDF→DOCX 串栏/叠字：同一段里左右栏内容被拼在一起。

    仅作提示信号，**不再据此丢弃转出稿**。双栏 PDF 转 Word 几乎总会有串栏痕迹，
    但转出的表格/照片/分栏仍远好于抽字重排；原位改写应继续用这份稿。
    """
    try:
        from services.codec_fix import open_docx

        doc = open_docx(docx_path)
    except Exception:
        return True
    left_keys = (
        "求职意向",
        "意向岗位",
        "意向城市",
        "期望月薪",
        "自我评价",
        "荣誉证书",
        "个人信息",
        "教育经历",
    )
    right_keys = ("项目经历", "实习经历", "工作经历", "项目名称")
    date_re = re.compile(r"20\d{2}\s*[\.\-/年]\s*\d{1,2}")
    mixed = 0
    long_mixed = 0
    city_date = 0
    paras = 0
    for p in doc.paragraphs:
        t = re.sub(r"\s+", " ", (p.text or "")).strip()
        if len(t) < 12:
            continue
        paras += 1
        has_left = any(k in t for k in left_keys)
        has_right = any(k in t for k in right_keys)
        has_date = bool(date_re.search(t))
        # 左栏标题词 + 日期/项目词同段 → 串栏
        if has_left and (has_right or has_date) and len(t) > 24:
            mixed += 1
        # 一段里塞了过多「字段：」像把两栏拍扁
        if t.count("：") + t.count(":") >= 3 and has_date and len(t) > 36:
            long_mixed += 1
        # 「城市/月薪/自我评价」与项目日期同段（最常见串栏形态）
        if (
            ("意向城市" in t or "期望月薪" in t or "自我评价" in t or "荣誉证书" in t)
            and has_date
            and len(t) > 30
        ):
            city_date += 1
    if paras <= 0:
        return True
    # 双栏串行一次就足以判定（再原位改只会固化乱版）
    return mixed >= 1 or long_mixed >= 1 or city_date >= 1


def _convert_resume_pdf_to_docx(pdf_path: Path) -> Path:
    """PDF→DOCX（Aspose），供原位保版式改写。

    双栏 PDF 转出后可能有串栏痕迹，但仍保留表格/照片/分栏骨架；
    比抽字重排更接近原版式。串栏只记日志，不丢弃转出稿。
    """
    from vendor.aspose_docx_processor import ensure_aspose_installed
    import aspose.words as aw

    ensure_aspose_installed()
    if not pdf_path.is_file():
        raise FileNotFoundError(str(pdf_path))
    load_opts = aw.loading.PdfLoadOptions()
    # 保留图片（证件照/装饰线）
    try:
        load_opts.skip_pdf_images = False
    except Exception:
        pass
    doc = aw.Document(str(pdf_path), load_opts)
    # 全页/背景装饰图改为衬于文字下，减轻正文绕排错乱
    try:
        for n in list(doc.get_child_nodes(aw.NodeType.SHAPE, True)):
            s = n.as_shape()
            if not s.has_image:
                continue
            try:
                # 接近整页宽的装饰底图
                if float(s.width or 0) >= 400 or bool(getattr(s, "behind_text", False)):
                    s.behind_text = True
                    s.wrap_type = aw.drawing.WrapType.NONE
            except Exception:
                continue
    except Exception:
        pass
    out = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(pdf_path.stem)}_版式.docx")
    doc.save(str(out), aw.SaveFormat.DOCX)
    # 评估水印：必须 OOXML 剥离（Aspose save 会再注入，先删后存无效）
    try:
        from vendor.aspose_watermark_remover import strip_aspose_eval_watermark_ooxml

        cleaned = strip_aspose_eval_watermark_ooxml(out.read_bytes())
        out.write_bytes(cleaned)
    except Exception:
        pass
    if _pdf_import_layout_broken(out):
        # 不删不抛：串栏痕迹可接受，原位改写仍优于清晰重排丢版式
        try:
            import logging

            logging.getLogger(__name__).info(
                "pdf→docx layout imperfect (multicolumn-ish), still use for inplace: %s",
                out.name,
            )
        except Exception:
            pass
    return out


def _is_pure_pdf_layout_docx_name(name: str) -> bool:
    """仅认「简历_版式.docx / 简历_版式_3.docx」，排除 ``*_优化*`` 重排残片。"""
    stem = Path(name or "").stem
    if not stem:
        return False
    # 抽字重排/二次优化会叫 简历_版式_2_优化.docx —— 绝不能当版式缓存
    if any(k in stem for k in ("优化", "说明", "报告", "notes", "review")):
        return False
    return bool(re.match(r"^.+_版式(?:_\d+)?$", stem))


def _resume_output_stem(src_stem: str) -> str:
    """导出文件名：去掉 ``_版式(_N)`` / 连环 ``_优化(_N)``，避免污染版式缓存。"""
    s = (src_stem or "").strip() or "优化简历"
    # 简历_版式_2_优化_2 → 简历；简历_版式_3 → 简历
    s = re.sub(r"_版式(?:_\d+)?(?:_优化(?:_\d+)*)*$", "", s)
    s = re.sub(r"(_优化(?:_\d+)*)+$", "", s)
    s = re.sub(r"_+$", "", s).strip() or "优化简历"
    return s


def _find_cached_pdf_layout_docx(pdf_path: Path) -> Optional[Path]:
    """复用近期同主名 PDF→DOCX **纯转版稿**（带图/表格，通常 >60KB）。

    绝不复用 ``*_版式*_优化*.docx``：那是抽字重排或二次优化残片（~39KB），
    会被当成「原版式」再次优化，用户看到的就是丢格式的单栏稿。
    """
    stem = safe_stem(pdf_path.stem)
    roots: list[Path] = []
    try:
        roots.append(Path(DOWNLOAD_DIR))
    except Exception:
        pass
    try:
        roots.append(pdf_path.parent)
    except Exception:
        pass
    found: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for p in root.glob(f"{stem}_版式*.docx"):
                if not p.is_file():
                    continue
                if not _is_pure_pdf_layout_docx_name(p.name):
                    continue
                # 真·转版带证件照/表格通常 >80KB；重排稿约 35–45KB
                if p.stat().st_size < 60_000:
                    continue
                found.append(p)
        except Exception:
            continue
    if not found:
        return None
    # 体积优先（更可能含图片/原版式），其次新
    found.sort(key=lambda p: (p.stat().st_size, p.stat().st_mtime), reverse=True)
    return found[0]


def _resolve_resume_inplace_source(file_path: str) -> Optional[Path]:
    """把用户路径解析成可原位改写的 .docx。

    - 已是 .docx → 直接用
    - .pdf → 同主名 Word 原件优先；否则 PDF→DOCX（含双栏，尽力保版式）
    - 转换技术失败 → 再试名字像简历的 Word；都没有才返回 None（上层抽字重排）
    """
    try:
        p = resolve_local_path(file_path)
    except Exception:
        return None
    if not p.is_file():
        return None
    suf = p.suffix.lower()
    if suf == ".docx":
        return p
    if suf == ".pdf":
        # 1) 同主名 Word 原件（简历.pdf ↔ 简历.docx）——真·原模板优先
        sibling = p.with_suffix(".docx")
        if sibling.is_file():
            return sibling
        try:
            from config import UPLOAD_DIR

            alt = Path(UPLOAD_DIR) / f"{p.stem}.docx"
            if alt.is_file() and alt.resolve() != p.resolve():
                return alt
        except Exception:
            pass
        # 2) 复用近期转出版式稿
        cached = _find_cached_pdf_layout_docx(p)
        if cached is not None:
            return cached
        # 3) PDF→DOCX（双栏也可能串栏，但仍用于原位改写保骨架）
        try:
            return _convert_resume_pdf_to_docx(p)
        except Exception:
            # 转换器不可用等技术失败：再试名字像简历的 Word 原件
            return _pick_resume_docx_for_format(p)
    return None


def _find_latest_uploaded_docx() -> Optional[Path]:
    """取 uploads 下最像简历的 .docx；没有合适的再退回最近一份。"""
    picked = _pick_resume_docx_for_format(None)
    if picked is not None:
        return picked
    try:
        from config import UPLOAD_DIR

        files = [p for p in UPLOAD_DIR.glob("*.docx") if p.is_file()]
        if not files:
            return None
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return files[0]
    except Exception:
        return None


def _clean_resume_source_text(text: str) -> str:
    """清理从 Word/PDF 抽出的噪音：域代码、Aspose 水印、异常空白等。"""
    import re

    s = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    # Word 超链接域：HYPERLINK "mail@x.com" → mail@x.com
    s = re.sub(r'HYPERLINK\s+"([^"]+)"', r"\1", s, flags=re.I)
    s = re.sub(r"HYPERLINK\s+\S+", "", s, flags=re.I)
    s = re.sub(
        r"Created with an evaluation copy of Aspose\.Words\.[^\n]*",
        "",
        s,
        flags=re.I,
    )
    s = re.sub(r"Evaluation Only\.\s*Created with Aspose\.Words\.?", "", s, flags=re.I)
    s = re.sub(r"To remove all limitations,[^\n]*", "", s, flags=re.I)
    s = re.sub(r"https?://products\.aspose\.com/[^\s\n]*", "", s, flags=re.I)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    # 抽取备注不是简历正文（如「材料来自 PDF：xxx（已抽取正文）」）
    s = re.sub(r"(?m)^[ \t]*材料来自[^\n]*\n?", "", s)
    s = re.sub(r"(?m)^[ \t]*（已抽取正文）[。.]?\s*\n?", "", s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _extract_docx_text_python(docx_path: Path) -> str:
    """用 python-docx 抽正文，避免 Aspose 评估水印混入。"""
    from services.codec_fix import open_docx

    doc = open_docx(docx_path)
    parts: list[str] = []
    for p in doc.paragraphs:
        t = (p.text or "").strip()
        if t:
            parts.append(t)
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = [c.text.strip() for c in row.cells if (c.text or "").strip()]
            if cells:
                parts.append(" | ".join(cells))
    return _clean_resume_source_text("\n".join(parts))


def _register_resume_deliverable(path: Path, *, format_preserved: bool) -> None:
    try:
        from services import deliverables

        deliverables.register(
            path,
            kind="resume",
            format_preserved=bool(format_preserved),
            source="analyze_project_or_resume",
        )
    except Exception:
        pass


def _optimize_resume_on_uploaded_docx(
    docx_path: Path,
    *,
    instructions: str = "",
) -> dict:
    """
    简历改写默认走 python-docx「原位保版式」：只改文字，表格/照片/字体不动。
    失败再回退「抽字 → 重排版」。可选 AGENT_RESUME_ASPOSE=1 走 Aspose 原位。
    """
    import os

    try:
        from services.codec_fix import ensure_zip_codecs

        ensure_zip_codecs()
    except Exception:
        pass

    extra = (instructions or "").strip()
    try:
        src_text = _extract_docx_text_python(docx_path)
    except Exception as e:
        if "cp437" in str(e).lower() or "unknown encoding" in str(e).lower():
            try:
                from services.codec_fix import ensure_zip_codecs

                ensure_zip_codecs()
            except Exception:
                pass
            src_text = _extract_docx_text_python(docx_path)
        else:
            raise
    if len(src_text) < 40:
        try:
            from vendor.aspose_docx_processor import (
                ensure_aspose_installed,
                plain_text_preview_from_docx_bytes,
            )

            ensure_aspose_installed()
            src_text = _clean_resume_source_text(
                plain_text_preview_from_docx_bytes(docx_path.read_bytes()) or ""
            )
        except Exception:
            pass
    # 原位改写自己扫块，不依赖抽字长度；抽字只给「回退重排版」用

    use_aspose = os.getenv("AGENT_RESUME_ASPOSE", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    def _text_rewrite(reason: str = "", *, from_inplace: bool = True) -> dict:
        if len(src_text) < 40:
            raise RuntimeError(
                "无法从 Word 抽出足够正文，请改用 PDF/粘贴正文后重试"
            )
        material = src_text
        if extra and not extra.lower().endswith(".docx"):
            material = src_text + "\n\n用户额外要求：\n" + extra
        out_stem = _resume_output_stem(docx_path.stem)
        result = analyze_project_or_resume(
            content=material,
            file_path="",
            analysis_type="resume",
            title_hint=out_stem,
            output_stem=out_stem,
        )
        result["format_preserved"] = False
        if from_inplace:
            result["fallback_from_inplace"] = True
        else:
            result["fallback_from_aspose"] = True
        if reason:
            result["message"] = (
                (result.get("message") or "已生成优化简历") + f"（{reason}）"
            )
        else:
            result["message"] = (
                (result.get("message") or "已生成优化简历")
                + "（已按清晰章节重排版，未保留原模板版式）"
            )
        out_name = (result.get("docx_filename") or result.get("filename") or "").strip()
        if out_name:
            try:
                _register_resume_deliverable(
                    DOWNLOAD_DIR / out_name, format_preserved=False
                )
            except Exception:
                pass
        return result

    def _finish_preserved(
        out_bytes: bytes,
        *,
        change_summary: str,
        preview: str = "",
        stats: Optional[dict] = None,
        engine: str = "inplace",
    ) -> dict:
        # PDF→DOCX / 缓存版式稿可能仍带 Aspose 评估水印；交付前必须 OOXML 剥离
        try:
            from vendor.aspose_watermark_remover import strip_aspose_eval_watermark_ooxml

            out_bytes = strip_aspose_eval_watermark_ooxml(out_bytes)
        except Exception:
            pass
        stem = f"{_resume_output_stem(docx_path.stem)}_优化"
        docx_out = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(stem)}.docx")
        docx_out.write_bytes(out_bytes)
        if not (preview or "").strip():
            try:
                preview = _extract_docx_text_python(docx_out)
            except Exception:
                preview = ""
        preview = _clean_resume_source_text(preview or "")
        summary = (change_summary or "").strip() or "- 已在原文档版式上就地优化文字"
        result = public_result(docx_out)
        result.update(
            {
                "ok": True,
                "analysis_type": "resume",
                "title": docx_path.stem,
                "resume_text": preview,
                "change_summary": summary,
                "format_preserved": True,
                "docx_filename": docx_out.name,
                "docx_path": str(docx_out.resolve()),
                "resume_docx": docx_out.name,
                "filename": docx_out.name,
                "source_template": docx_path.name,
                "inplace_engine": engine,
                "inplace_stats": stats or {},
                "report": f"## 本次主要优化点\n\n{summary}\n\n---\n\n{preview[:6000]}\n",
                "message": (
                    f"简历优化完成（保留原模板版式）："
                    f"`workspace/downloads/{docx_out.name}`"
                ),
            }
        )
        _register_resume_deliverable(docx_out, format_preserved=True)
        return result

    def _pick_better_layout_source() -> Optional[Path]:
        """当前稿是「版式名但实为重排残片」时，换一份真·转版稿再原位改。"""
        stem = docx_path.stem
        looks_polluted = ("_版式" in stem and "优化" in stem) or (
            "_版式" in stem and docx_path.stat().st_size < 60_000
        )
        if not looks_polluted:
            return None
        # 从文件名反推 PDF 主名：简历_版式_2 → 简历
        base = re.sub(r"_版式(?:_\d+)?(?:_优化.*)?$", "", stem)
        if not base:
            return None
        fake_pdf = docx_path.with_name(base + ".pdf")
        # downloads / uploads 里找纯版式
        hit = _find_cached_pdf_layout_docx(fake_pdf)
        if hit is not None and hit.resolve() != docx_path.resolve():
            return hit
        try:
            from config import UPLOAD_DIR

            pdf = Path(UPLOAD_DIR) / f"{base}.pdf"
            if pdf.is_file():
                return _convert_resume_pdf_to_docx(pdf)
        except Exception:
            pass
        return None

    # —— 默认：python-docx 原位保版式 ——
    if not use_aspose:
        try:
            from vendor.ai_analysis_prompts import RESUME_REWRITE_INPLACE_REQUEST
            from vendor.openai_compat import message_text
            from tools.docx_inplace_fill import optimize_docx_inplace

            key = (DASHSCOPE_API_KEY or "").strip()
            if not key:
                raise RuntimeError("需要配置大模型 API Key")
            analyze_timeout = max(LLM_TIMEOUT, 600)
            client = OpenAI(
                api_key=key, base_url=LLM_BASE_URL, timeout=analyze_timeout
            )

            def _llm_call(messages: list) -> str:
                from services.llm_retry import call_with_retry
                from vendor.openai_compat import analysis_completion_kwargs

                def _call():
                    kw = analysis_completion_kwargs(LLM_TEMPERATURE)
                    return client.chat.completions.create(
                        model=LLM_MODEL,
                        messages=messages,
                        max_tokens=8192,
                        **kw,
                    )

                resp = call_with_retry(_call, retries=1, base_delay=2.0)
                return (message_text(resp.choices[0].message) or "").strip()

            src_for_inplace = docx_path
            better = _pick_better_layout_source()
            if better is not None:
                src_for_inplace = better

            out_bytes, summary, stats = optimize_docx_inplace(
                src_for_inplace,
                request_text=RESUME_REWRITE_INPLACE_REQUEST,
                llm_call=_llm_call,
                instructions=extra,
            )
            # 交付名用净化后的主名（不要把 _版式_2_优化 写进文件名）
            if src_for_inplace != docx_path:
                docx_path = src_for_inplace
            return _finish_preserved(
                out_bytes,
                change_summary=summary,
                stats=stats if isinstance(stats, dict) else {},
                engine="python-docx",
            )
        except Exception as e:
            return _text_rewrite(
                f"原位改写失败已重排版：{type(e).__name__}", from_inplace=True
            )

    # —— 可选 Aspose：任一步失败都回退文本重排版 ——
    try:
        from services.llm_retry import call_with_retry

        from vendor.ai_analysis_prompts import RESUME_REWRITE_DOCX_REQUEST
        from vendor.aspose_docx_processor import (
            AsposeDocxProcessor,
            docx_has_processable_blocks,
            ensure_aspose_installed,
            plain_text_preview_from_docx_bytes,
            run_aspose_structured_fill,
        )

        ensure_aspose_installed()
        raw = docx_path.read_bytes()
        if not docx_has_processable_blocks(raw):
            return _text_rewrite("模板无可用块，已改用清晰重排版", from_inplace=False)
        _doc = AsposeDocxProcessor().load_document_bytes(raw)
        _structured, n_blocks = AsposeDocxProcessor().extract_structured_text(_doc)
        if int(n_blocks or 0) > 40:
            return _text_rewrite(
                f"文档块数 {n_blocks} 过多，已改用清晰重排版", from_inplace=False
            )

        req = RESUME_REWRITE_DOCX_REQUEST
        if extra and not extra.lower().endswith(".docx"):
            req = req + f"\n\n用户额外要求：{extra}"
        analyze_timeout = max(LLM_TIMEOUT, 600)
        key = (DASHSCOPE_API_KEY or "").strip()
        if not key:
            raise RuntimeError("需要配置大模型 API Key")
        client = OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=analyze_timeout)

        def _call():
            return run_aspose_structured_fill(
                raw,
                req,
                client,
                model=LLM_MODEL,
                require_visible_change=False,
                check_incomplete_fill=False,
                temperature=float(LLM_TEMPERATURE or 1),
                max_tokens=8192,
            )

        out_bytes = call_with_retry(_call, retries=1, base_delay=2.0)
        preview = _clean_resume_source_text(
            plain_text_preview_from_docx_bytes(out_bytes) or ""
        )
        if len(preview) < 80 or "aspose" in preview.lower() or "HYPERLINK" in preview.upper():
            return _text_rewrite("原位改写结果异常，已改用清晰重排版", from_inplace=False)
        return _finish_preserved(
            out_bytes,
            change_summary="- 已在上传模板上原位优化文字（Aspose）",
            preview=preview,
            engine="aspose",
        )
    except Exception as e:
        return _text_rewrite(
            f"原位改写失败已重排版：{type(e).__name__}", from_inplace=False
        )


def _llm() -> OpenAI:
    key = (DASHSCOPE_API_KEY or "").strip()
    if not key:
        raise RuntimeError("需要配置 DASHSCOPE_API_KEY")
    return OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=LLM_TIMEOUT)


def get_today_news(
    limit: int = 8,
    use_ai_summary: bool = False,
    softunis_tag: str = "ai",
    topic: str = "ai_news_daily",
    page_url: str = "",
) -> dict:
    """
    今日 AI 资讯：默认 ai-news-daily（GitHub 静态聚合，每条独立原文 URL）；
    topic=tmtpost 可回退钛媒体快报（同页汇总，无分条原文）。
    """
    _ = softunis_tag
    topic_l = (topic or "ai_news_daily").strip().lower()
    if topic_l in ("tmtpost", "钛媒体", "快报"):
        return _tmtpost_ai_news_digest(
            limit=limit,
            use_ai_summary=use_ai_summary if use_ai_summary is not None else True,
            page_url=page_url or "",
        )
    return _ai_news_daily_digest(
        limit=limit,
        use_ai_summary=bool(use_ai_summary),
        date=(page_url or "").strip() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", (page_url or "").strip()) else "",
    )


def monitor_ai_knowledge(limit_per_source: int = 6) -> dict:
    """AI 专业知识动态监测入库（本地 zsk，信源可扩展，不调用部署模型 API）。"""
    from services.ai_kb_monitor import list_ai_kb_sources, run_ai_kb_monitor

    report = run_ai_kb_monitor(limit_per_source=max(1, min(int(limit_per_source or 6), 20)))
    catalog = list_ai_kb_sources()
    report["source_catalog"] = catalog
    report["source_count"] = len(catalog)
    report["message"] = (
        f"监测完成：{len(catalog)} 路信源，新入库 {report.get('ingested', 0)} 条，跳过已见 "
        f"{report.get('skipped', 0)} 条；写入 workspace/zsk（未调用嵌入/摘要 API）。"
    )
    return report


def lint_ai_knowledge() -> dict:
    """知识库质检。"""
    from services.kb_lint import lint_wiki

    return lint_wiki()


def eval_ai_knowledge(top_k: int = 5) -> dict:
    """金标问答命中率。"""
    from services.kb_iterate import eval_gold_qa

    return eval_gold_qa(top_k=max(1, min(int(top_k or 5), 10)))


def condense_ai_knowledge(path: str = "", limit: int = 5, force: bool = False) -> dict:
    """浓缩过薄 Wiki 页或指定 path。"""
    from services.kb_iterate import condense_thin_pages, condense_wiki_page

    if (path or "").strip():
        return condense_wiki_page(path.strip(), force=bool(force))
    return condense_thin_pages(limit=max(1, min(int(limit or 5), 20)), force=bool(force))


def feedback_ai_knowledge(
    question: str,
    useful: bool = True,
    source_path: str = "",
    note: str = "",
) -> dict:
    """记录知识库问答反馈。"""
    from services.kb_iterate import record_feedback

    return record_feedback(
        question=question,
        useful=bool(useful),
        source_path=source_path or "",
        note=note or "",
    )


def _dedupe_articles_by_url(articles: List[Dict[str, Any]], *, limit: int) -> List[Dict[str, Any]]:
    """URL 唯一，并优先不同域名。"""
    from urllib.parse import urlparse

    seen: set = set()
    unique: List[Dict[str, Any]] = []
    for art in articles:
        u = (art.get("url") or art.get("link") or "").strip().lower().rstrip("/")
        if not u or u in seen:
            continue
        seen.add(u)
        unique.append(art)
    domain_count: Dict[str, int] = {}
    preferred: List[Dict[str, Any]] = []
    deferred: List[Dict[str, Any]] = []
    for art in unique:
        try:
            host = (urlparse(art.get("url") or art.get("link") or "").netloc or "").lower()
        except Exception:
            host = ""
        if host and domain_count.get(host, 0) >= 1:
            deferred.append(art)
        else:
            if host:
                domain_count[host] = 1
            preferred.append(art)
    return (preferred + deferred)[: max(1, limit)]


def _ai_news_daily_digest(
    *,
    limit: int = 8,
    use_ai_summary: bool = False,
    date: str = "",
) -> dict:
    """GitHub ai-news-daily：结构化条目 + 每条独立原文链接。"""
    from tools import ai_news_daily

    limit = max(1, min(int(limit or 8), 20))
    try:
        if date:
            day = ai_news_daily.fetch_day(date)
            raw_items = day.get("items") or []
            articles = []
            for it in raw_items if isinstance(raw_items, list) else []:
                if not isinstance(it, dict):
                    continue
                title = (it.get("title") or "").strip()
                link = (it.get("url") or "").strip()
                if not title or not link:
                    continue
                summary = (it.get("summary") or "").strip()
                detail = (it.get("detail") or "").strip()
                body = detail or summary
                cat = (it.get("category") or "").strip()
                try:
                    heat_n = int(it.get("heat") or 0)
                except (TypeError, ValueError):
                    heat_n = 0
                articles.append(
                    {
                        "title": title,
                        "url": link,
                        "source": (it.get("source") or "ai-news-daily").strip(),
                        "summary": summary,
                        "detail": detail,
                        "content": body,
                        "category_zh": ai_news_daily._CATEGORY_ZH.get(cat, cat),
                        "heat": heat_n,
                        "time": (it.get("date") or day.get("date") or date).strip(),
                    }
                )
            articles.sort(key=lambda x: (-int(x.get("heat") or 0),))
            articles = _dedupe_articles_by_url(articles, limit=limit)
            crawled = {
                "ok": True,
                "date": date,
                "data_url": ai_news_daily.DAY_URL_TMPL.format(date=date),
                "site": "https://github.com/fuxin9257/ai-news-daily",
                "articles": articles,
            }
        else:
            crawled = ai_news_daily.fetch_latest(limit=limit)
    except Exception as e:
        return {
            "ok": False,
            "error": f"ai-news-daily 拉取失败: {e}",
            "feed": "ai_news_daily",
            "site": "https://github.com/fuxin9257/ai-news-daily",
        }

    if not crawled.get("ok"):
        return {
            "ok": False,
            "error": crawled.get("error") or "ai-news-daily 拉取失败",
            "feed": "ai_news_daily",
            "site": crawled.get("site") or "https://github.com/fuxin9257/ai-news-daily",
        }

    articles = crawled.get("articles") or []
    if not articles:
        return {
            "ok": False,
            "error": "当日无新闻条目",
            "feed": "ai_news_daily",
            "date": crawled.get("date"),
        }

    prepared = []
    for art in articles:
        title = (art.get("title") or "").strip()
        content = (art.get("content") or art.get("detail") or art.get("summary") or "").strip()
        source = (art.get("source") or "ai-news-daily").strip()
        link = (art.get("url") or "").strip()
        prepared.append(
            {
                "title": title,
                "content": content,
                "source": source,
                "link": link,
                "time": art.get("time") or art.get("date") or "",
                "category_zh": art.get("category_zh") or "",
                "heat": art.get("heat") or 0,
            }
        )

    def _one_summary(row: dict) -> str:
        content = row.get("content") or ""
        if use_ai_summary and content:
            try:
                summary = _summarize_softunis_article(
                    title=row["title"],
                    url=row["link"],
                    content=content,
                    source=row["source"],
                )
            except Exception:
                summary = ""
            if summary:
                return summary
        return content if content else (row.get("title") or "")

    summaries: list[str] = [""] * len(prepared)
    if prepared and use_ai_summary:
        workers = min(6, len(prepared))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {pool.submit(_one_summary, row): idx for idx, row in enumerate(prepared)}
            for fut in as_completed(future_map):
                idx = future_map[fut]
                try:
                    summaries[idx] = fut.result() or ""
                except Exception:
                    summaries[idx] = prepared[idx].get("content") or ""
    else:
        for idx, row in enumerate(prepared):
            summaries[idx] = _one_summary(row)

    items = []
    digest_parts = []
    for row, summary in zip(prepared, summaries):
        title = row["title"]
        link = row["link"]
        source = row["source"]
        cat = row.get("category_zh") or ""
        heat = row.get("heat") or 0
        meta = []
        if cat:
            meta.append(cat)
        if heat:
            meta.append(f"热度{heat}")
        if row.get("time"):
            meta.append(str(row["time"]))
        meta_s = " · ".join(meta)
        items.append(
            {
                "title": title,
                "summary": summary,
                "url": link,
                "source": source,
                "time": row["time"],
                "category": cat,
                "heat": heat,
            }
        )
        head = f"### {title}"
        if meta_s:
            head += f"\n\n*{meta_s} · {source}*"
        else:
            head += f"\n\n*{source}*"
        digest_parts.append(f"{head}\n\n{summary}\n\n原文：[{title}]({link})".strip())

    digest = "\n\n".join(digest_parts).strip()
    try:
        from services import kb_tutor

        digest = kb_tutor.normalize_answer(digest)
    except Exception:
        pass

    day = crawled.get("date") or ""
    return {
        "ok": True,
        "source": "ai_news_daily",
        "feed": "ai_news_daily",
        "date": day,
        "list_url": crawled.get("data_url") or "",
        "site": crawled.get("site") or "https://github.com/fuxin9257/ai-news-daily",
        "count": len(items),
        "mode": "ai_news_daily",
        "items": items,
        "digest": digest,
        "report": digest,
        "text": digest,
        "message": (
            f"已从 GitHub ai-news-daily（{day or '最新'}）整理 {len(items)} 条，每条附独立原文链接。"
            "请将下方 digest/report 全文原样发给用户作为新闻简报；"
            "不要删链接、不要再压成标题列表；"
            "用户未要求导出文件时不要生成 Word/HTML/Markdown 下载。"
        ),
    }


def _tmtpost_ai_news_digest(
    *,
    limit: int = 8,
    use_ai_summary: bool = True,
    page_url: str = "",
) -> dict:
    """钛媒体快报：默认 https://www.tmtpost.com/nictation/6413309 ，取若干篇，遵守 robots。"""
    from tools import tmtpost_news

    limit = max(1, min(int(limit or 8), 10))
    url = (page_url or tmtpost_news.DEFAULT_NICTATION_URL).strip()
    crawled = tmtpost_news.crawl_tmtpost_nictation(url, limit=limit, ai_only=True, delay_sec=0.8)
    if not crawled.get("ok"):
        return {
            "ok": False,
            "error": crawled.get("error") or "钛媒体抓取失败",
            "feed": "tmtpost",
            "url": url,
            "robots": crawled.get("robots"),
        }

    articles = crawled.get("articles") or []
    if not articles:
        return {
            "ok": False,
            "error": "未解析到快报条目（可能页面结构变化）",
            "feed": "tmtpost",
            "url": url,
            "robots": crawled.get("robots"),
        }

    # 并行摘要，避免 8 条串行 LLM 把单工具拖到 3 分钟+
    prepared = []
    for art in articles:
        title = (art.get("title") or "").strip()
        content = (art.get("content") or "").strip()
        source = (art.get("source") or "钛媒体快报").strip()
        link = (art.get("url") or url).strip()
        prepared.append(
            {
                "title": title,
                "content": content,
                "source": source,
                "link": link,
                "time": art.get("time") or "",
            }
        )

    def _one_summary(row: dict) -> str:
        content = row.get("content") or ""
        if not (use_ai_summary and content):
            return (content[:500] + "…") if len(content) > 500 else content
        try:
            summary = _summarize_softunis_article(
                title=row["title"],
                url=row["link"],
                content=content,
                source=row["source"],
            )
        except Exception:
            summary = ""
        if not summary:
            summary = (content[:500] + "…") if len(content) > 500 else content
        return summary

    summaries: list[str] = [""] * len(prepared)
    if prepared:
        workers = min(6, len(prepared))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {pool.submit(_one_summary, row): idx for idx, row in enumerate(prepared)}
            for fut in as_completed(future_map):
                idx = future_map[fut]
                try:
                    summaries[idx] = fut.result() or ""
                except Exception:
                    content = prepared[idx].get("content") or ""
                    summaries[idx] = (content[:500] + "…") if len(content) > 500 else content

    items = []
    digest_parts = []
    for row, summary in zip(prepared, summaries):
        title = row["title"]
        link = row["link"]
        source = row["source"]
        items.append(
            {
                "title": title,
                "summary": summary,
                "url": link,
                "source": source,
                "time": row["time"],
            }
        )
        digest_parts.append(
            f"### {title}\n\n{summary}\n\n快报页：[{source or title}]({link})".strip()
        )

    digest = "\n\n".join(digest_parts).strip()
    try:
        from services import kb_tutor

        digest = kb_tutor.normalize_answer(digest)
    except Exception:
        pass

    return {
        "ok": True,
        "source": "tmtpost",
        "feed": "tmtpost",
        "list_url": url,
        "robots": crawled.get("robots"),
        "robots_note": crawled.get("note"),
        "count": len(items),
        "mode": "tmtpost_nictation",
        "items": items,
        "digest": digest,
        "report": digest,
        "text": digest,
        "message": (
            f"已遵守 robots.txt，从钛媒体快报爬取 {len(items)} 篇并由 AI 整理。"
            "注意：钛媒体快报条目共享同一快报页 URL，无分条原文。"
            "请将下方 digest/report 全文原样发给用户作为新闻简报；"
            "每条已含快报页链接；用户未要求导出文件时不要生成 Word/HTML/Markdown 下载。"
        ),
    }



def _softunis_ai_news_digest(
    *,
    limit: int = 1,
    use_ai_summary: bool = True,
    softunis_tag: str = "ai",
) -> dict:
    """软盟通道已移除；独立部署仅保留钛媒体资讯。"""
    _ = (limit, use_ai_summary, softunis_tag)
    raise RuntimeError('软盟资讯通道已移除；请使用 get_today_news(topic="ai_news_daily")')


def _summarize_softunis_article(
    *, title: str, url: str, content: str, source: str
) -> str:
    client = _llm()
    prompt = f"""请用中文把这条新闻整理成简报条目（150～250字）：交代人物/机构、关键数字、发生了什么、为何重要。不要只写一句话。末尾不要重复链接。
标题：{title}
来源：{source}
链接：{url}
正文：
{content[:9000]}
"""
    resp = client.chat.completions.create(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": "你是 AI 资讯摘要助手。"},
            {"role": "user", "content": prompt},
        ],
        temperature=LLM_TEMPERATURE,
        max_tokens=1200,
    )
    summary = (resp.choices[0].message.content or "").strip()
    try:
        from services import kb_tutor

        return kb_tutor.normalize_answer(summary)
    except Exception:
        return summary


def _eu_ai_news_digest(*, use_ai_summary: bool = True) -> dict:
    """可选：爬取一篇欧盟 AI 资讯 → AI 中文整理。"""
    from tools import eu_news

    article = eu_news.crawl_one_eu_ai_article()
    title = article.get("title") or ""
    url = article.get("url") or ""
    content = article.get("content") or ""
    source = article.get("source") or "European Commission"

    summary = ""
    if use_ai_summary:
        summary = _summarize_softunis_article(
            title=title, url=url, content=content, source=source
        )
    if not summary:
        summary = (content[:600] + "…") if len(content) > 600 else content

    item = {
        "title": title,
        "summary": summary,
        "url": url,
        "source": source,
        "region": "EU",
    }
    return {
        "ok": True,
        "source": "eu.digital-strategy",
        "count": 1,
        "mode": "crawl_one_eu_ai",
        "items": [item],
        "digest": summary,
        "message": f"已爬取 1 篇欧盟 AI 资讯并由 AI 整理：{title}",
    }



def ai_tutor_answer(question: str, context: str = "", top_k: int = 6) -> dict:
    """云智学习同款：先搜知识库，再按规范格式回答。"""
    from services import kb_tutor

    q = (question or "").strip()
    if not q:
        raise ValueError("question 不能为空")
    if context:
        q_for_kb = q + "\n" + context[:2000]
    else:
        q_for_kb = q

    enriched, kb = kb_tutor.build_enriched_user_message(q_for_kb)
    # 与对话助教同一套客户端/模型，避免 LLM_MODEL 与 AI_TUTOR_CHAT_MODEL 不一致导致「模型失败」
    try:
        from vendor.kb_embeddings import build_tutor_chat_client

        client, tutor_model = build_tutor_chat_client()
        model = (tutor_model or LLM_MODEL or "").strip() or LLM_MODEL
    except Exception:
        client = _llm()
        model = LLM_MODEL
    sys_p = kb_tutor.tutor_system_prompt(api_mcp=bool(kb.get("api_mcp")))
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": sys_p},
            {"role": "user", "content": enriched},
        ],
        temperature=LLM_TEMPERATURE,
        max_tokens=1400,
    )
    answer = kb_tutor.normalize_answer((resp.choices[0].message.content or "").strip())
    return {
        "ok": True,
        "answer": answer,
        "kb_hit_count": int(kb.get("hits") or 0),
        "sources": kb.get("sources") or [],
        "skipped": kb.get("skipped"),
        "warning": kb.get("warning") or kb.get("error"),
        "model": model,
    }


def _looks_like_pdf_garbage(text: str) -> bool:
    """识别误把 PDF 二进制当 UTF-8 读入的内容。"""
    s = (text or "")[:8000]
    if not s:
        return False
    if s.lstrip().startswith("%PDF"):
        return True
    markers = ("/FlateDecode", "/Type /XObject", "/Type/XObject", "endstream", "/Length ")
    hits = sum(1 for m in markers if m in s)
    return hits >= 2


def _read_pdf_text(pdf_path: Path, *, max_chars: int = 28000) -> str:
    """从 PDF 提取可读正文；扫描件无字时给出明确错误。"""
    parts: List[str] = []
    try:
        import pdfplumber

        with pdfplumber.open(str(pdf_path)) as pdf:
            for page in pdf.pages:
                t = (page.extract_text() or "").strip()
                if t:
                    parts.append(t)
        text = "\n\n".join(parts).strip()
        if len(text) >= 30 and not _looks_like_pdf_garbage(text):
            return text[:max_chars]
    except Exception:
        parts = []

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        for page in reader.pages:
            t = (page.extract_text() or "").strip()
            if t:
                parts.append(t)
        text = "\n\n".join(parts).strip()
        if len(text) >= 20 and not _looks_like_pdf_garbage(text):
            return text[:max_chars]
    except Exception as e:
        raise ValueError(
            f"无法解析 PDF「{pdf_path.name}」：{e}。请改用 .docx / .txt / .md，或导出可选中文字的 PDF。"
        ) from e

    raise ValueError(
        f"PDF「{pdf_path.name}」未能提取到可读文字（可能是扫描件/图片型 PDF）。"
        "请改用 Word(.docx)、纯文本，或先 OCR 后再上传。"
    )


def _extract_upload_text(path: Path, *, max_chars: int = 28000) -> tuple:
    """按后缀抽取上传材料文本，返回 (text, src_note)。"""
    p = path
    suf = p.suffix.lower()
    if suf == ".zip":
        return (
            _read_zip_project_text(p, max_chars=max_chars),
            f"材料来自 ZIP 项目包 `{p.name}`（已抽取目录树与关键源码）。",
        )
    if suf == ".pdf":
        return (
            _read_pdf_text(p, max_chars=max_chars),
            f"材料来自 PDF：`{p.name}`（已抽取正文）。",
        )
    if suf == ".docx":
        from services.codec_fix import open_docx

        doc = open_docx(p)
        text = "\n".join(x.text for x in doc.paragraphs if x.text)
        try:
            for tbl in doc.tables:
                for row in tbl.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        text += "\n" + " | ".join(cells)
        except Exception:
            pass
        return (text or "").strip()[:max_chars], f"材料来自 Word：`{p.name}`。"
    if suf in (".pptx", ".ppt"):
        try:
            from pptx import Presentation

            slides = []
            prs = Presentation(str(p))
            for i, slide in enumerate(prs.slides, 1):
                bits = []
                for shape in slide.shapes:
                    if hasattr(shape, "text") and (shape.text or "").strip():
                        bits.append(shape.text.strip())
                if bits:
                    slides.append(f"## 幻灯片 {i}\n" + "\n".join(bits))
            text = "\n\n".join(slides).strip()
            if text:
                return text[:max_chars], f"材料来自 PPT：`{p.name}`。"
        except Exception as e:
            raise ValueError(f"无法解析 PPT「{p.name}」：{e}") from e
        raise ValueError(f"PPT「{p.name}」未提取到文字。")
    # 纯文本类
    raw = p.read_bytes()
    if raw[:4] == b"%PDF" or suf == ".pdf":
        return (
            _read_pdf_text(p, max_chars=max_chars),
            f"材料来自 PDF：`{p.name}`（已抽取正文）。",
        )
    from services.codec_fix import read_text_fallback

    text = read_text_fallback(p, max_chars=max_chars).strip()
    if _looks_like_pdf_garbage(text):
        return (
            _read_pdf_text(p, max_chars=max_chars),
            f"材料来自 PDF：`{p.name}`（已抽取正文）。",
        )
    return text[:max_chars], f"材料来自文件：`{p.name}`。"


def _read_zip_project_text(zip_path: Path, *, max_chars: int = 28000) -> str:
    """从项目 ZIP 抽取目录树 + 关键源码/文档文本，供项目分析。"""
    from services.codec_fix import open_zip

    text_ext = {
        ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".cpp", ".h",
        ".cs", ".php", ".rb", ".kt", ".swift", ".m", ".mm", ".scala",
        ".vue", ".svelte", ".html", ".css", ".scss", ".less",
        ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".env.example",
        ".md", ".txt", ".rst", ".sql", ".sh", ".bat", ".ps1", ".dockerfile",
        ".xml", ".gradle", ".properties",
    }
    skip_parts = (
        "node_modules/", ".git/", "__pycache__/", ".venv/", "venv/", "dist/", "build/",
        ".idea/", ".vscode/", "vendor/", "target/", ".next/", "coverage/",
    )
    priority_names = (
        "readme", "package.json", "pyproject.toml", "requirements.txt", "pom.xml",
        "cargo.toml", "go.mod", "dockerfile", "docker-compose", "main.py", "app.py",
        "index.js", "index.ts", "settings.py", "application.yml",
    )

    with open_zip(zip_path, "r") as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        names = [n for n in names if not any(s in n.replace("\\", "/").lower() for s in skip_parts)]
        tree_lines = [f"# 项目包：{zip_path.name}", f"# 文件数（过滤后）：{len(names)}", "", "## 目录树（最多 200）"]
        for n in names[:200]:
            tree_lines.append("- " + n.replace("\\", "/"))
        if len(names) > 200:
            tree_lines.append(f"- …其余 {len(names) - 200} 个文件略")

        scored: List[tuple] = []
        for n in names:
            low = n.replace("\\", "/").lower()
            base = Path(low).name
            ext = Path(low).suffix
            if ext not in text_ext and base not in ("dockerfile", "makefile", "cmakelists.txt"):
                continue
            score = 0
            for i, key in enumerate(priority_names):
                if key in base or key in low:
                    score += 100 - i
            if "/src/" in low or "/app/" in low or "/lib/" in low:
                score += 5
            scored.append((score, n))
        scored.sort(key=lambda x: (-x[0], x[1]))

        chunks = ["\n".join(tree_lines), "", "## 关键文件摘录"]
        used = 0
        budget = max_chars - sum(len(c) for c in chunks)
        for _, n in scored[:80]:
            if budget <= 500:
                break
            try:
                raw = zf.read(n)
            except Exception:
                continue
            if b"\x00" in raw[:2048]:
                continue
            body = ""
            for enc in ("utf-8-sig", "utf-8", "gbk", "gb2312", "latin-1"):
                try:
                    body = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if not body:
                body = raw.decode("utf-8", errors="ignore")
            body = body.strip()
            if not body:
                continue
            # 单文件上限，优先读头部
            piece = body[:4000]
            block = f"\n### {n.replace(chr(92), '/')}\n```\n{piece}\n```\n"
            if len(block) > budget:
                continue
            chunks.append(block)
            used += 1
            budget -= len(block)
        chunks.append(f"\n（已摘录 {used} 个文本文件）\n")
        return "\n".join(chunks)[:max_chars]


def analyze_project_or_resume(
    content: str = "",
    file_path: str = "",
    analysis_type: str = "project",
    *,
    title_hint: str = "",
    output_stem: str = "",
    question_count: int = 8,
    interview_mode: str = "",
    **_extra,
) -> dict:
    """
    AI 分析：project=项目分析，resume=简历优化，resume_review=简历分析，interview=面试题。
    支持 .zip 项目包（自动解压摘录源码/文档）。
    """
    analysis_type = (analysis_type or "project").strip().lower()
    _aliases = {
        "resume_analyze": "resume_review",
        "resume_analyse": "resume_review",
        "resume_review": "resume_review",
        "resume_optimize": "resume",
        "resume_rewrite": "resume",
        "optimize_resume": "resume",
    }
    analysis_type = _aliases.get(analysis_type, analysis_type)
    if analysis_type not in ("project", "resume", "resume_review", "interview"):
        raise ValueError("analysis_type 应为 project|resume|resume_review|interview")

    text = (content or "").strip()
    src_note = ""

    # 简历改写：优先原位保版式（.docx 直接改；PDF→DOCX 后原位改，含双栏尽力保骨架）
    pdf_source_used = False
    if analysis_type == "resume":
        if file_path:
            try:
                src = _resolve_resume_inplace_source(file_path)
                if src is not None and src.is_file():
                    result = _optimize_resume_on_uploaded_docx(
                        src,
                        instructions=(content or "").strip(),
                    )
                    # PDF→DOCX 转出版式稿：标记来源，提醒完美还原请传原 .docx
                    try:
                        p_chk = resolve_local_path(file_path)
                        if (
                            p_chk.is_file()
                            and p_chk.suffix.lower() == ".pdf"
                            and "_版式" in (src.stem or "")
                        ):
                            tip = (
                                "材料来自 PDF→Word 转版（已尽量保留表格/照片/分栏）；"
                                "若需与原模板像素级一致，请上传原 .docx。"
                            )
                            msg = (result.get("message") or "").strip()
                            if tip not in msg:
                                result["message"] = f"{msg}（{tip}）".strip()
                            result["pdf_layout_approx"] = True
                    except Exception:
                        pass
                    return result
                try:
                    p_chk = resolve_local_path(file_path)
                    if p_chk.is_file() and p_chk.suffix.lower() == ".pdf":
                        pdf_source_used = True
                except Exception:
                    pass
            except Exception:
                pass
        elif not text:
            latest = _find_latest_uploaded_docx()
            if latest is not None:
                return _optimize_resume_on_uploaded_docx(
                    latest,
                    instructions=(content or "").strip(),
                )
            raise ValueError(
                "请上传简历文件（推荐 .docx 原位保留模板；仅 PDF 时会转版后尽量保版式）或粘贴正文"
            )

    # 简历分析：读取材料出报告，不改写模板
    if analysis_type == "resume_review" and not text and not file_path:
        latest = _find_latest_uploaded_docx()
        if latest is not None:
            file_path = str(latest)

    if file_path:
        p = resolve_local_path(file_path)
        extracted, file_note = _extract_upload_text(p)
        if text and extracted:
            # 粘贴内容 + 上传文件一并交给模型；若粘贴区其实是 PDF 乱码则丢弃
            if _looks_like_pdf_garbage(text):
                text = extracted
                src_note = file_note
            else:
                text = (text.strip() + "\n\n---\n\n" + extracted).strip()
                src_note = (src_note + " " if src_note else "") + file_note
        elif extracted:
            text = extracted
            src_note = file_note
        elif not text:
            raise ValueError(f"未能从文件 `{p.name}` 提取到可读文字")

    if text and _looks_like_pdf_garbage(text) and not file_path:
        raise ValueError(
            "检测到内容为 PDF 二进制流而非可读文本。请上传 PDF 文件（系统会自动抽字），"
            "或粘贴简历正文 / 改用 .docx。"
        )

    if not text:
        raise ValueError("请提供 content 或 file_path（支持 .zip / .pdf / .docx 等）")
    # 简历优化：来源备注不要拼进材料，否则模型会写进简历正文
    if src_note and analysis_type != "resume":
        text = src_note + "\n\n" + text

    prompts = {
        "project": (
            "你是资深项目评审与实训导师。必须基于用户材料写一份「尽量详细」的中文 Markdown 报告。\n"
            "硬性要求：\n"
            "- 全文不少于 2200 字（越多越好，可到 4000 字），禁止缩成提纲或几条 bullet 应付。\n"
            "- 禁止空话套话；每条结论尽量引用材料中的具体模块/类名/接口/配置/现象。\n"
            "- 材料不足处明确写「材料未体现」，并给出可验证的补充采集问题。\n"
            "- 不要用空的代码块；示例代码必须非空。\n\n"
            "结构必须齐全（二级标题按序出现，不可合并/省略）：\n\n"
            "## 1. 总体评分\n"
            "- 总分 0–100；分项打分表（Markdown 表格）：完成度、代码/文档质量、架构合理性、工程规范、创新与亮点（每项 0–20）。\n"
            "- 用 5–8 句写评分理由，点名材料关键事实；再写「若补齐 X/Y 预计可提到的分数区间」。\n\n"
            "## 2. 项目速览\n"
            "- 一句话定位（做什么、给谁用、核心价值）。\n"
            "- 技术栈与关键模块/目录清单（表格：模块 | 职责 | 成熟度）。\n"
            "- 数据流/调用链简述（用户操作 → 关键处理 → 落盘/输出）。\n"
            "- 当前阶段判断（原型/可用/可演示/可上线）及依据 3 条。\n\n"
            "## 3. 能力雷达建议（≥8 维）\n"
            "- 维度至少覆盖：需求分析、后端、前端/交互、数据与存储、测试、部署运维、文档协作、安全合规。\n"
            "- 每个维度用小节，写清：现状（引用材料）→ 缺口 → 可执行补强动作（工具/练习/验收点）。\n\n"
            "## 4. 亮点（≥5 条）\n"
            "- 每条三段：亮点描述 / 为什么加分 / 答辩一句话话术。\n\n"
            "## 5. 风险与问题（≥8 条，按严重度排序）\n"
            "- 每条用小标题或加粗问题名，并包含：现象、根因假设、影响范围、优先级（高/中/低）、短期规避、中期根治。\n"
            "- 至少覆盖：代码脆弱、维护债务、测试缺失、硬编码配置、日志/异常、安全隐私、性能与可观测性。\n\n"
            "## 6. 改进路线图（6 步迭代）\n"
            "- 有序列表 1.–6.；每步必须包含：目标、改动清单（≥4 条）、验收标准、预估工时（小时）、实训产出物、依赖上一步的什么。\n\n"
            "## 7. 详细行动项与实训建议\n"
            "- 今日可做（3）、本周可做（5）、两周可做（5）；每项写「动作 + 产出物 + 完成定义」。\n"
            "- 答辩/演示检查清单（≥8 项，可勾选句式）。\n"
            "- 常见追问 5 题及简答要点。\n"
            "- 推荐练习用通用名称，勿编造无效外链。\n\n"
            "## 8. 六维能力 JSON（必须）\n"
            "- 报告末尾单独一行输出（便于系统入库），格式严格如下，勿加代码围栏：\n"
            'SCORES_JSON: {"技术深度":70,"工程规范":65,"业务表达":68,"创新亮点":60,"文档完整度":55,"可落地性":66}\n'
            "- 六个键名必须完全一致，值为 0–100 整数。\n"
        ),
        "resume_review": (
            "你是资深 HR 与计算机行业简历评审专家。用户要的是「简历分析报告」，不是改写后的整份简历。\n"
            "硬性要求：\n"
            "- 只输出最终报告正文，禁止输出思考过程、推理步骤、材料复述提纲。\n"
            "- 时间线以系统提供的「当前日期」为准，禁止臆测当前年份（例如误当成 2025）。\n"
            "- 若项目时间重叠：指出重叠现象与改法，勿仅因「未到某年」就断定「都在未来」。\n"
            "- 全文不少于 1200 字；禁止空话；结论尽量引用简历中的真实条目。\n"
            "- 不要输出完整优化版简历正文；可给少量「示例改写句」作对照。\n"
            "- 勿编造用户未提供的公司、项目、时间、证书或技能。\n"
            "- 不要用空的代码块。\n\n"
            "结构必须齐全（二级标题按序出现）：\n\n"
            "## 1. 总体评价与评分\n"
            "- 总分 0–100；分项表：结构完整度、项目表达、技能匹配、量化程度、可读性（每项 0–20）。\n"
            "- 3–6 句总体评语。\n\n"
            "## 2. 简历速览\n"
            "- 求职方向判断、学历/经历时间线、核心技能关键词。\n\n"
            "## 3. 亮点（≥4 条）\n"
            "- 每条：亮点 / 为何加分 / 可如何在面试中展开。\n\n"
            "## 4. 问题与风险（≥6 条）\n"
            "- 每条：现象、影响、优先级、改法。\n\n"
            "## 5. 分模块改进建议\n"
            "- 按 个人信息/教育/项目或实习/技能/其它 给出可执行修改建议。\n\n"
            "## 6. 示例改写（≥3 条）\n"
            "- 「原文 → 建议表述」对照，勿虚构经历。\n"
        ),
        "resume": (
            "你是资深 HR 与计算机行业简历撰写专家。"
            "用户要的是「可直接投递的优化后完整简历」，不是分析报告，也不是思考过程。\n"
            "只输出一个 JSON 对象，不要 markdown 围栏，不要任何前言/后记/推理：\n"
            "{\n"
            '  "title": "简短标题，如 张三-后端开发-优化版",\n'
            '  "resume_text": "优化后的完整简历正文（Markdown；章节/项目必须换行分隔）",\n'
            '  "change_summary": "用 Markdown 列表写 3-6 条本次主要优化点"\n'
            "}\n"
            "硬性要求：\n"
            "- 禁止输出思考过程、原始材料分析、优化策略说明；这些不得出现在 resume_text\n"
            "- resume_text 只含可投递简历正文：不要写文首大标题（如「姓名-岗位-实习版」），"
            "直接从个人信息/求职意向等章节开始；禁止写入「本次主要优化点」\n"
            "- change_summary 单独写优化说明，不要重复塞进 resume_text\n"
            "- resume_text 必须是完整简历正文，可直接复制投递\n"
            "- 保留真实信息：勿编造用户未提供的公司、项目、时间、证书、学历或技能\n"
            "- 时间线以系统提供的「当前日期」为准；勿臆测年份\n"
            "- 若项目时间重叠：在不编造经历的前提下，保留原时间并在表述上区分主次/并行，"
            "或把进行中的项目标注「进行中」；不要因为模型误判「未来」而删除项目\n"
            "- 统一修正明显笔误（如 FlasTAPI→FastAPI），技能名与正文一致\n"
            "- 结构必须用 Markdown 二级标题，且按此顺序（可缺省无内容的章节，不可自创花哨标题）：\n"
            "  ## 个人信息\n  ## 求职意向\n  ## 教育经历\n  ## 荣誉证书\n  ## 项目经历\n  ## 专业技能\n  ## 自我评价\n"
            "- 【版式强制】每个 ## 章节标题单独成行；章节与章节之间空一行；"
            "禁止把多个章节粘成一大段\n"
            "- 【项目强制】每个项目单独成块：第一行必须是「项目名 | 起止时间」"
            "或「起止时间 + 项目名」（不要加 - 列表符、不要用点线粘在上一条职责后面），"
            "其下 3–5 条以「- 」开头的短句（每条尽量不超过 40 字，一句一事）；"
            "项目与项目之间必须空一行；禁止把下一项目的时间行粘在上一条 bullet 末尾\n"
            "- 个人信息一行一项或「姓名 / 电话 / 邮箱 / 城市」紧凑排列，勿输出 HYPERLINK 等域代码\n"
            "- 项目经历用 STAR，尽量量化；技能与岗位关键词对齐\n"
        ),
        "interview": (
            "你是技术面试官/答辩评委。仅依据用户材料出题：每题须在材料中有依据，"
            "禁止泛化空题，禁止复述或改写本系统提示词。\n"
            "只输出一个 JSON 对象，不要 markdown 围栏，不要前言/思考过程：\n"
            "{\n"
            '  "session_title": "简短场次标题",\n'
            '  "questions": [\n'
            '    {"id": 1, "type": "项目深挖", "question": "一句完整题干", '
            '"focus": "考察点", "follow_ups": ["可选追问"]}\n'
            "  ]\n"
            "}\n"
            "硬性要求：questions 数组恰好 N 道；question 必须是可直接对考生朗读的题干；"
            "禁止把「生成面试题」「Markdown」「不要输出思考」等指令写进 question。"
        ),
    }
    max_tokens = (
        8000 if analysis_type == "project"
        else (4500 if analysis_type in ("resume", "resume_review") else 2800)
    )
    # 分析类调用更耗时，单独加长超时，避免 Connection/network error
    analyze_timeout = max(LLM_TIMEOUT, 300)
    client = OpenAI(api_key=(DASHSCOPE_API_KEY or "").strip(), base_url=LLM_BASE_URL, timeout=analyze_timeout)
    if not (DASHSCOPE_API_KEY or "").strip():
        raise RuntimeError("需要配置大模型 API Key（DSZ_KEY / DASHSCOPE_API_KEY）")

    from datetime import date

    today = date.today()
    date_note = (
        f"【系统当前日期】{today.isoformat()}（公历 {today.year} 年 {today.month} 月）。"
        f"时间线判断必须以此为准，禁止把当前年份误当成其它年份。\n\n"
    )

    if analysis_type == "resume":
        user_payload = (
            date_note
            + "请基于以下简历材料，只输出优化后完整简历 JSON"
            "（字段：title、resume_text、change_summary）。"
            "不要输出思考过程或材料分析：\n\n"
            + text[:28000]
        )
    elif analysis_type == "resume_review":
        user_payload = (
            date_note
            + "请对以下简历做详细分析报告（不要输出完整改写版简历，不要输出思考过程）：\n\n"
            + text[:28000]
        )
    elif analysis_type == "interview":
        n = max(5, min(int(question_count or 8), 10))
        if n not in (5, 8, 10):
            n = 8 if n < 8 else 10
        mode = (interview_mode or "").strip().lower()
        if mode not in ("interview", "defense"):
            # 兼容调用方把模式写在 content/title 里
            blob = f"{title_hint}\n{text[:400]}"
            mode = "defense" if ("答辩" in blob or "【模拟答辩】" in blob) else "interview"
        role_label = "答辩评委" if mode == "defense" else "技术面试官"
        kind_label = "答辩题" if mode == "defense" else "面试题"
        # 把 N 与场景写进 system，避免模型固定出 8 题或串场景
        prompts["interview"] = (
            prompts["interview"]
            .replace("技术面试官/答辩评委", role_label)
            .replace("恰好 N 道", f"恰好 {n} 道{kind_label}")
        )
        if mode == "defense":
            prompts["interview"] += (
                "\n场景为毕业/课题答辩：侧重创新点、实现细节、实验对比、局限与展望；"
                "语气为评委提问，勿写成 HR 行为面试。"
            )
        user_payload = (
            date_note
            + f"请基于以下材料生成恰好 {n} 道{kind_label}，只输出 JSON"
            "（session_title + questions）。题干要对考生可直接朗读：\n\n"
            + text[:28000]
        )
    else:
        user_payload = (
            date_note
            + "请对以下材料做尽量详细的完整分析报告，章节齐全、条目写满，不要摘要版，不要输出思考过程：\n\n"
            + text[:28000]
        )

    def _call():
        from vendor.openai_compat import analysis_completion_kwargs

        kw = analysis_completion_kwargs(LLM_TEMPERATURE)
        return client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": prompts[analysis_type]},
                {"role": "user", "content": user_payload},
            ],
            max_tokens=max_tokens,
            **kw,
        )

    from services.llm_retry import call_with_retry
    from vendor.openai_compat import extract_json_object_text, message_text

    resp = call_with_retry(_call, retries=2, base_delay=2.0)
    msg = resp.choices[0].message
    # 简历改写：优先 content；若只有 reasoning，尝试从中抽 JSON，绝不整段思考落盘
    if analysis_type == "resume":
        raw_out = message_text(msg, allow_reasoning_fallback=False)
        if not raw_out:
            reasoning = getattr(msg, "reasoning_content", None) or ""
            raw_out = extract_json_object_text(str(reasoning))
        if not raw_out:
            raw_out = message_text(msg, allow_reasoning_fallback=True)
            raw_out = extract_json_object_text(raw_out) or raw_out
    elif analysis_type == "interview":
        raw_out = message_text(msg, allow_reasoning_fallback=False)
        if not extract_json_object_text(raw_out or ""):
            # content 可能是空或复述指令，再从 reasoning / 全文抽 JSON
            reasoning = getattr(msg, "reasoning_content", None) or ""
            raw_out = (
                extract_json_object_text(raw_out or "")
                or extract_json_object_text(str(reasoning))
                or message_text(msg, allow_reasoning_fallback=True)
            )
    else:
        raw_out = message_text(msg)
    if not raw_out:
        raise RuntimeError(
            "模型未返回分析正文（content 为空）。请重试一次；若持续失败可缩短材料或更换模型。"
        )

    # —— 简历优化：主产物是「优化后完整简历」——
    if analysis_type == "resume":
        result = _finalize_resume_optimize(
            raw_out,
            file_path=file_path,
            content=content,
            fallback_text=text,
            title_hint=title_hint,
            output_stem=output_stem,
        )
        if pdf_source_used:
            tip = (
                "未能从 PDF 转出版式 Word，已按清晰单栏重排。"
                "若要保留原模板（照片/分栏/字体），请上传原 .docx。"
            )
            summary = (result.get("change_summary") or "").strip()
            result["change_summary"] = (
                f"- {tip}\n{summary}" if summary else f"- {tip}"
            )
            msg = (result.get("message") or "").strip()
            result["message"] = f"{tip} {msg}".strip()
            result["format_preserved"] = False
            result["pdf_layout_fallback"] = True
        return result

    report = raw_out
    stem = f"ai_{analysis_type}_report"
    result: dict = {"analysis_type": analysis_type, "report": report, "ok": True}

    if analysis_type == "interview":
        import json
        import re

        blob = extract_json_object_text(raw_out) or raw_out
        questions: list = []
        try:
            obj = json.loads(blob)
            raw_qs = obj.get("questions") if isinstance(obj, dict) else None
            if isinstance(raw_qs, list):
                for i, q in enumerate(raw_qs):
                    if isinstance(q, str):
                        stem_q = q.strip()
                        focus = ""
                        detail = stem_q
                    elif isinstance(q, dict):
                        stem_q = (
                            (q.get("question") or q.get("text") or q.get("title") or "")
                            .strip()
                        )
                        focus = (q.get("focus") or "").strip()
                        fus = q.get("follow_ups") or []
                        extra = []
                        if focus:
                            extra.append(f"考察点：{focus}")
                        if isinstance(fus, list) and fus:
                            extra.append("追问：" + "；".join(str(x) for x in fus[:2]))
                        detail = stem_q + (("\n" + "\n".join(extra)) if extra else "")
                    else:
                        continue
                    if len(stem_q) < 8:
                        continue
                    # 过滤把出题指令当成题干的情况
                    bad = (
                        "生成" in stem_q
                        and ("面试题" in stem_q or "答辩题" in stem_q)
                    ) or ("不要输出思考" in stem_q) or ("Markdown" in stem_q)
                    if bad:
                        continue
                    questions.append(
                        {
                            "id": int(q.get("id") or i + 1) if isinstance(q, dict) else i + 1,
                            "text": stem_q,
                            "detail": detail,
                            "focus": focus,
                            "type": (q.get("type") if isinstance(q, dict) else "") or "",
                        }
                    )
            if isinstance(obj, dict) and obj.get("session_title"):
                result["title"] = str(obj.get("session_title")).strip()[:120]
        except Exception:
            questions = []

        if not questions:
            # Markdown 有序列表兜底
            parts = re.split(r"\n(?=\s*(?:\d+[\.、\)]|#{1,3}\s*\d+))", report)
            for p in parts:
                p = p.strip()
                if not p:
                    continue
                title = re.sub(
                    r"^\s*(?:\d+[\.、\)]|#{1,3}\s*\d+[.\s]*)\s*",
                    "",
                    p.split("\n", 1)[0],
                ).strip()
                if len(title) < 8:
                    continue
                if ("生成" in title and "题" in title) or "不要输出思考" in title:
                    continue
                questions.append({"id": len(questions) + 1, "text": title, "detail": p})
                if len(questions) >= max(1, int(question_count or 8)):
                    break

        if not questions:
            raise RuntimeError("模型未返回可用面试题，请重试「生成题目」。")

        md_lines = [f"## {result.get('title') or '面试题'}", ""]
        for q in questions:
            md_lines.append(f"{q['id']}. {q['text']}")
            if q.get("focus"):
                md_lines.append(f"   - 考察点：{q['focus']}")
            md_lines.append("")
        report = "\n".join(md_lines).strip()
        result["report"] = report
        result["questions"] = questions
        result["message"] = f"已生成 {len(questions)} 道题目。"

    docx_name = ""
    # 默认只落盘并返回 Word；除非用户明确要 md，否则不附带 .md 下载
    if report and analysis_type != "interview":
        try:
            from tools.md_docx import markdown_to_docx_bytes

            docx_bytes = markdown_to_docx_bytes(report, title=stem)
            docx_path = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(stem)}.docx")
            docx_path.write_bytes(docx_bytes)
            docx_name = docx_path.name
            result.update(public_result(docx_path))
            result["docx_filename"] = docx_path.name
            result["docx_path"] = str(docx_path.resolve())
            result["message"] = (
                f"分析完成（{analysis_type}，约 {len(report)} 字）。"
                f"完整内容见 Word 报告。"
            )
            # 登记为 analysis，避免项目分析收尾误挂上一轮简历 Word
            if analysis_type in ("project", "resume_review"):
                try:
                    from services import deliverables

                    deliverables.register(
                        docx_path,
                        kind="analysis",
                        format_preserved=False,
                        source="analyze_project_or_resume",
                    )
                except Exception:
                    pass
        except Exception:
            out = save_bytes(report.encode("utf-8"), f"{stem}.md", default_ext=".md")
            result.update(public_result(out))
            result["message"] = (
                f"分析完成（{analysis_type}，约 {len(report)} 字）。"
                f"完整内容见下载文件。"
            )
            docx_name = ""
    if not result.get("message"):
        result["message"] = f"分析完成（{analysis_type}）。"
    # 项目分析计入个人能力雷达（本地 workspace）
    if analysis_type == "project" and report:
        from pathlib import Path as _Path

        from services import profile_radar

        title = ""
        source_file = ""
        if file_path:
            try:
                p = resolve_local_path(file_path)
                title = p.stem
                source_file = p.name
            except Exception:
                title = _Path(str(file_path)).stem
                source_file = _Path(str(file_path)).name
        if not title:
            title = (content or "")[:40] or "项目分析"
        try:
            recorded = profile_radar.record_project_analysis(
                report=report,
                title=title,
                report_path=docx_name or result.get("filename") or "",
                source_file=source_file,
                material_hint=(content or source_file or title)[:500],
            )
            result["scores"] = recorded.get("scores")
            result["radar_entry"] = recorded.get("entry")
            result["message"] = (result.get("message") or "") + " 已计入个人能力雷达。"
        except Exception as e:
            # 二次抽取失败时仍写入启发式分数，保证均分/雷达可用
            scores = profile_radar._heuristic_scores(report)
            entry = profile_radar.append_entry(
                title=title or "项目分析",
                scores=scores,
                report_path=docx_name or result.get("filename") or "",
                report_excerpt=(report or "")[:400],
                source_file=source_file,
            )
            result["scores"] = scores
            result["radar_entry"] = entry
            result["message"] = (result.get("message") or "") + f" 已计入能力雷达（启发式，{e.__class__.__name__}）。"
    return result


def dataset_guidance(topic: str = "") -> dict:
    """数据集制作引导：说明本智能体已具备制作能力。"""
    topic = (topic or "图片分类").strip()
    steps = [
        "在「处理制作」对话中直接说：帮我做数据集，关键词猫,狗，数量50",
        "智能体会调用 make_image_dataset（抓取并清洗）生成 ZIP",
        "完成后点击回复中的 workspace/downloads 路径下载",
        "下载后可用 LabelImg 标注，再划分 train/val 用于实训",
    ]
    return {
        "ok": True,
        "topic": topic,
        "pipeline": steps,
        "tools": ["make_image_dataset", "check_dataset_task"],
        "note": "数据集制作已是本智能体内置对话能力，无需女娲或社区模块。",
    }


def list_workspace_files(kind: str = "all") -> dict:
    """列出 workspace 下 uploads/downloads，以及当前打开的项目文件夹。kind=uploads|downloads|project|all"""
    from config import DOWNLOAD_DIR, UPLOAD_DIR, current_request_project_id, current_request_user_id
    from services.user_project import list_project_files

    kind = (kind or "all").lower()
    uid = current_request_user_id()
    pid = current_request_project_id()
    if kind == "project":
        if uid is None or not pid:
            return {"ok": False, "error": "当前没有打开的工作区", "files": [], "count": 0}
        files = []
        for f in list_project_files(int(uid), pid, limit=300):
            files.append(
                {
                    "area": "project",
                    "name": f.get("name"),
                    "path": f.get("abs_path") or f.get("path"),
                    "size": f.get("size"),
                }
            )
        return {"ok": True, "count": len(files), "files": files}

    files = []
    dirs = []
    if kind in ("all", "uploads"):
        dirs.append(("uploads", UPLOAD_DIR))
    if kind in ("all", "downloads"):
        dirs.append(("downloads", DOWNLOAD_DIR))
    for label, d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file():
                files.append(
                    {
                        "area": label,
                        "name": p.name,
                        "path": str(p.resolve()),
                        "size": p.stat().st_size,
                    }
                )
    if kind in ("all",) and uid is not None and pid:
        for f in list_project_files(int(uid), pid, limit=200):
            files.append(
                {
                    "area": "project",
                    "name": f.get("name"),
                    "path": f.get("abs_path") or f.get("path"),
                    "size": f.get("size"),
                }
            )
    return {"ok": True, "count": len(files), "files": files[:200]}


def read_uploaded_file(path: str = "", max_chars: int = 60000) -> dict:
    """读取**已上传文件**的真实内容（uploads/downloads/workspace 内任意路径）。

    与 read_workspace_file 的区别：后者只对「创作空间内项目」的相对路径生效，
    读不到用户从对话上传的文件（会报「当前没有打开的工作区」）。

    支持：文本 / 代码 / CSV / JSON / Word(.docx) / Excel(.xlsx) / PPT(.pptx) /
    PDF / ZIP（列清单 + 抽取内部文本）/ 图片（视觉描述或提示走 OCR）。
    """
    from services.attachment_context import read_attachment

    raw = (path or "").strip()
    if not raw:
        return {"ok": False, "error": "缺少 path"}
    info = read_attachment(raw)
    if not info.get("ok"):
        return {
            "ok": False,
            "error": info.get("note") or "读取失败",
            "path": info.get("path"),
        }
    text = (info.get("text") or "").strip()
    try:
        lim = int(max_chars or 60000)
    except (TypeError, ValueError):
        lim = 60000
    lim = max(1000, min(lim, 200000))
    truncated = False
    if len(text) > lim:
        text = text[:lim]
        truncated = True
    return {
        "ok": True,
        "path": info.get("path"),
        "name": info.get("name"),
        "size": info.get("size"),
        "kind": info.get("kind"),
        "content": text,
        "truncated": truncated or bool(info.get("truncated")),
        "note": info.get("note") or "",
    }
