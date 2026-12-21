# -*- coding: utf-8 -*-
"""分析类长报告 Markdown 美化：拆粘连评分、规范标题、雷达表可读。"""
from __future__ import annotations

import re
from typing import List, Tuple

_DIM5 = (
    "完成度",
    "代码/文档质量",
    "代码文档质量",
    "架构合理性",
    "工程规范",
    "创新与亮点",
    "创新亮点",
)

_RADAR6 = (
    "技术深度",
    "工程规范",
    "业务表达",
    "创新亮点",
    "文档完整度",
    "可落地性",
)

_DIM_ALT = "|".join(re.escape(d) for d in sorted(set(_DIM5) | set(_RADAR6), key=len, reverse=True))
_DIM_SCORE_RE = re.compile(rf"({_DIM_ALT})\s*[：:＝=]?\s*(\d{{1,3}})")
_HEADING_RE = re.compile(r"(?m)^(#{1,6})\s*")
_SECTION_STUCK_RE = re.compile(
    r"([^\n#])(#{1,3}\s*(?:\d+[\.、．]?\s*)?[^\n]{2,40})"
)
_SCORES_JSON_RE = re.compile(r"SCORES_JSON\s*:\s*(\{[^}]+\})", re.I)


def looks_like_analysis_report(text: str) -> bool:
    t = text or ""
    if len(t) < 400:
        return False
    hits = 0
    for k in ("总体评分", "项目速览", "能力雷达", "改进路线", "SCORES_JSON", "分项"):
        if k in t:
            hits += 1
    return hits >= 2


def beautify_analysis_report(text: str) -> str:
    """把模型产出的分析报告整理成更易读的 Markdown（幂等）。"""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""
    if not looks_like_analysis_report(raw):
        return raw.strip()

    t = raw
    t = _ensure_heading_breaks(t)
    t = _expand_stuck_dim_scores(t)
    t = _scores_json_to_table(t)
    t = _ensure_blank_around_tables(t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _ensure_heading_breaks(text: str) -> str:
    """行中出现 ## / ### 时拆到新行。"""
    lines: List[str] = []
    for line in text.split("\n"):
        if line.lstrip().startswith("#") or "```" in line:
            lines.append(line)
            continue
        # 「……。## 2. 项目速览」——必须整段匹配 #{1,3}，避免把 ## 拆成 # + #
        parts = re.split(r"(?=(?<![#])#{1,3}\s+\S)", line)
        if len(parts) <= 1:
            lines.append(line)
            continue
        for i, p in enumerate(parts):
            p = p.strip()
            if not p:
                continue
            if i == 0 and not p.startswith("#"):
                lines.append(p)
            else:
                if lines and lines[-1].strip():
                    lines.append("")
                lines.append(p)
    out = "\n".join(lines)
    # 标题前补空行
    out = re.sub(r"([^\n])\n(#{1,3}\s+\S)", r"\1\n\n\2", out)
    return out


def _expand_stuck_dim_scores(text: str) -> str:
    """把「完成度 16架构合理性 14…」拆成标准 Markdown 表。"""

    def _rebuild(chunk: str) -> str:
        pairs = _DIM_SCORE_RE.findall(chunk)
        if len(pairs) < 3:
            return chunk
        # 去重保序
        seen = set()
        rows: List[Tuple[str, str]] = []
        for name, score in pairs:
            key = name.replace("/", "")
            if key in seen:
                continue
            seen.add(key)
            # 统一「代码文档质量」写法
            if name in ("代码文档质量",):
                name = "代码/文档质量"
            if name == "创新亮点" and "创新与亮点" not in seen:
                # 五维表里用「创新与亮点」
                pass
            rows.append((name, score))
        if len(rows) < 3:
            return chunk
        lines = [
            "",
            "| 维度 | 得分 |",
            "| --- | ---: |",
        ]
        for name, score in rows:
            lines.append(f"| {name} | {score} |")
        lines.append("")
        return "\n".join(lines)

    # 整行粘连
    out_lines: List[str] = []
    for line in text.split("\n"):
        if line.strip().startswith("|") or line.strip().startswith("#"):
            out_lines.append(line)
            continue
        hits = _DIM_SCORE_RE.findall(line)
        if len(hits) >= 3:
            out_lines.append(_rebuild(line).rstrip("\n"))
        else:
            # 无空格粘连：完成度16架构合理性14
            jammed = re.sub(
                rf"({_DIM_ALT})(\d{{1,3}})(?={_DIM_ALT}|\d|$)",
                r"\1 \2 ",
                line,
            )
            hits2 = _DIM_SCORE_RE.findall(jammed)
            if len(hits2) >= 3:
                out_lines.append(_rebuild(jammed).rstrip("\n"))
            else:
                out_lines.append(line)
    return "\n".join(out_lines)


def _scores_json_to_table(text: str) -> str:
    """SCORES_JSON 旁补一张可读雷达表（保留原行供入库）。"""
    m = _SCORES_JSON_RE.search(text)
    if not m:
        return text
    blob = m.group(1)
    pairs = re.findall(r'"([^"]+)"\s*:\s*(\d+)', blob)
    if len(pairs) < 3:
        return text
    # 已有「能力雷达」表则不重复插
    window = text[max(0, m.start() - 400) : m.start()]
    if "| 维度 | 得分 |" in window or "六维能力" in window and "| --- |" in window:
        return text
    lines = [
        "",
        "### 六维能力得分",
        "",
        "| 维度 | 得分 |",
        "| --- | ---: |",
    ]
    for name, score in pairs:
        lines.append(f"| {name} | {score} |")
    lines.append("")
    insert = "\n".join(lines)
    return text[: m.start()] + insert + text[m.start() :]


def _ensure_blank_around_tables(text: str) -> str:
    t = re.sub(r"([^\n])\n(\| [^\n]+\|)", r"\1\n\n\2", text)
    t = re.sub(r"(\| [^\n]+\|)\n([^\n|])", r"\1\n\n\2", t)
    return t
