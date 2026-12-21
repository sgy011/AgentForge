# -*- coding: utf-8 -*-
"""长分析报告 → 对话短摘要 + 最终文档下载入口。

项目/简历分析报告动辄数千字，不宜整篇塞进聊天；完整内容落在 Word，
对话只保留评分要点与可点下载。
"""
from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote


def _html_score_table(headers: List[str], rows: List[List[str]]) -> str:
    """对话内直接出 HTML 表，避免前端 Markdown 管道表偶发不渲染。"""
    if not headers or not rows:
        return ""
    th = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body = []
    for row in rows:
        tds = "".join(f"<td>{html.escape(c)}</td>" for c in row)
        body.append(f"<tr>{tds}</tr>")
    return (
        "<table>\n<thead><tr>"
        + th
        + "</tr></thead>\n<tbody>\n"
        + "\n".join(body)
        + "\n</tbody>\n</table>\n"
    )


def _clean_msg(msg: str) -> str:
    """去掉 message 里嵌的 downloads 路径与「完整报告如下」类催更全文的句子。"""
    t = (msg or "").strip()
    if not t:
        return ""
    t = re.sub(r"`(?:workspace[/\\])?downloads[/\\][^`]+`", "", t, flags=re.I)
    t = re.sub(r"(?i)完整报告如下[。．!]?", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ，,。.;；")
    return t


def _extract_overall_score(report: str) -> Optional[str]:
    text = report or ""
    patterns = (
        r"(?:综合评分|总体评分|总分|综合得分)\s*[:：]?\s*[*]*\s*(\d{1,3})\s*(?:/\s*100)?",
        r"(\d{1,3})\s*/\s*100",
        r"得分\s*[:：]\s*(\d{1,3})",
    )
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            n = int(m.group(1))
            if 0 <= n <= 100:
                return str(n)
    return None


def _extract_score_table_rows(report: str, limit: int = 6) -> List[str]:
    """抽出分项打分表前几行（类别 | 得分）。"""
    rows: List[str] = []
    in_table = False
    for line in (report or "").splitlines():
        s = line.strip()
        if not s.startswith("|"):
            if in_table and rows:
                break
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not cells or len(cells) < 2:
            continue
        # 跳过分隔行
        if all(re.fullmatch(r":?-{3,}:?", c or "") for c in cells):
            in_table = True
            continue
        # 表头含「得分/分数/分」才认作评分表
        head = "".join(cells).lower()
        if not in_table:
            if any(k in head for k in ("得分", "分数", "分值", "score")):
                in_table = True
            continue
        name = cells[0]
        score = cells[1] if len(cells) > 1 else ""
        # 第三列可能是要点，截短
        tip = cells[2] if len(cells) > 2 else ""
        tip = re.sub(r"\s+", " ", tip).strip()
        if len(tip) > 36:
            tip = tip[:36] + "…"
        if tip:
            rows.append(f"| {name} | {score} | {tip} |")
        else:
            rows.append(f"| {name} | {score} |")
        if len(rows) >= limit:
            break
    return rows


def _section_bullets(report: str, headings: tuple, limit: int = 3) -> List[str]:
    lines = (report or "").splitlines()
    start = -1
    for i, line in enumerate(lines):
        h = line.strip().lstrip("#").strip()
        if any(k in h for k in headings):
            start = i + 1
            break
    if start < 0:
        return []
    out: List[str] = []
    for line in lines[start:]:
        s = line.strip()
        if s.startswith("#"):
            break
        m = re.match(r"^(?:[-*•]|\d+[.)、])\s+(.+)$", s)
        if not m:
            # 「**问题名**」小节标题也算一条
            m2 = re.match(r"^\*\*(.+?)\*\*", s)
            if m2:
                item = m2.group(1).strip()
            else:
                continue
        else:
            item = m.group(1).strip()
        item = re.sub(r"\s+", " ", item)
        if len(item) < 4:
            continue
        if len(item) > 72:
            item = item[:72] + "…"
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _docx_name(data: Dict[str, Any]) -> str:
    return (
        (data.get("docx_filename") or "")
        or (data.get("resume_docx") or "")
        or (data.get("filename") or "")
        or ""
    ).strip()


def build_analyze_chat_reply(data: Dict[str, Any]) -> str:
    """把 analyze_project_or_resume 的结果压成对话摘要 + 最终文档链接。

    - project / resume_review：短摘要 + Word
    - resume（优化）：优化说明 + Word（不贴整份简历）
    - interview：仍返回题目列表（对话出题场景）
    """
    atype = (data.get("analysis_type") or "").strip().lower()
    report = (data.get("report") or "").strip()
    docx = _docx_name(data)
    msg = _clean_msg(str(data.get("message") or ""))

    # 面试：题目本身就是对话交付物
    if atype == "interview" or data.get("questions"):
        body = report or msg or "已生成题目。"
        if docx:
            body = body.rstrip() + (
                f"\n\n## 最终文档\n\n已生成可直接下载的最终文件：\n\n"
                f"- [{docx}](/api/download/{quote(docx)})\n"
            )
        return body.strip()

    # 简历优化：只给优化说明，不贴整份简历正文
    if atype == "resume":
        summary = (data.get("change_summary") or "").strip()
        if not summary:
            # report 常以「## 本次主要优化点」开头
            bullets = _section_bullets(report, ("本次主要优化点", "优化点", "主要改动"), limit=6)
            summary = "\n".join(f"- {b}" for b in bullets) if bullets else ""
        if not summary:
            summary = "- 已按求职表达优化，详见 Word"
        if data.get("format_preserved"):
            head = msg or "简历优化已完成（保留原模板版式）。"
        else:
            head = msg or "简历优化已完成。"
        lines = [head, "", "## 本次主要优化点", "", summary.strip()]
        if docx:
            label = "查看优化简历（原版式）" if data.get("format_preserved") else docx
            lines += [
                "",
                "## 最终文档",
                "",
                "已生成可直接下载的最终文件：",
                "",
                f"- [{label}](/api/download/{quote(docx)})",
            ]
        return "\n".join(lines).strip() + "\n"

    # 项目分析 / 简历分析：短卡片
    title = (
        (data.get("title") or "")
        or ((data.get("radar_entry") or {}) if isinstance(data.get("radar_entry"), dict) else {}).get(
            "title"
        )
        or ""
    )
    title = str(title or "").strip()
    score = _extract_overall_score(report)
    scores = data.get("scores") if isinstance(data.get("scores"), dict) else None

    kind = "项目分析" if atype == "project" else ("简历分析" if atype == "resume_review" else "分析")
    head_bits = [f"{kind}已完成"]
    if title:
        head_bits.append(f"「{title}」")
    if score:
        head_bits.append(f"综合评分 **{score} / 100**")
    elif scores:
        try:
            avg = int(round(sum(int(v) for v in scores.values()) / max(1, len(scores))))
            head_bits.append(f"六维均分约 **{avg}**")
        except Exception:
            pass
    chars = len(report)
    if chars >= 500:
        head_bits.append(f"完整报告约 {chars} 字，已写入文档")
    if msg and "雷达" in msg:
        head_bits.append("已计入个人能力雷达")

    lines: List[str] = [" · ".join(head_bits) + "。", ""]

    table_rows = _extract_score_table_rows(report, limit=5)
    if table_rows:
        parsed: List[List[str]] = []
        for raw in table_rows:
            cells = [c.strip() for c in raw.strip().strip("|").split("|")]
            if len(cells) >= 3:
                parsed.append(cells[:3])
            elif len(cells) >= 2:
                parsed.append(cells[:2])
        if parsed and len(parsed[0]) >= 3:
            lines.append(_html_score_table(["分项", "得分", "要点"], parsed))
        elif parsed:
            lines.append(_html_score_table(["分项", "得分"], [r[:2] for r in parsed]))
        lines.append("")
    elif scores:
        rows = [[str(k), str(v)] for k, v in list(scores.items())[:6]]
        lines.append(_html_score_table(["维度", "得分"], rows))
        lines.append("")

    highlights = _section_bullets(report, ("亮点", "优势", "加分项"), limit=3)
    if highlights:
        lines.append("**亮点速览**")
        lines.extend(f"- {h}" for h in highlights)
        lines.append("")

    risks = _section_bullets(report, ("风险与问题", "问题与风险", "主要问题", "风险"), limit=3)
    if risks:
        lines.append("**待改进**")
        lines.extend(f"- {r}" for r in risks)
        lines.append("")

    lines.append("详细架构、技术栈、模块职责与改进路线请点击下方分析文档查看。")

    if docx:
        lines += [
            "",
            "## 最终文档",
            "",
            "已生成可直接下载的最终文件：",
            "",
            f"- [查看分析报告](/api/download/{quote(docx)})",
        ]
    elif report:
        # 无 Word 时仍不贴全文，给截断预览 + 说明
        preview = report[:480].rstrip() + ("…" if len(report) > 480 else "")
        lines += ["", "（未生成 Word，以下为节选）", "", preview]

    return "\n".join(lines).strip() + "\n"
