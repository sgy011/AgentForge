# -*- coding: utf-8 -*-
"""面试/答辩质量闸门：拒脏报告、最小回合 rubric（不依赖在线 LLM）。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


def is_dirty_question_stem(text: str) -> bool:
    s = (text or "").strip()
    if len(s) < 8:
        return True
    if "不要输出思考" in s or "Markdown 有序" in s or "只输出题目正文" in s:
        return True
    if ("生成" in s and ("面试题" in s or "答辩题" in s)) and len(s) < 180:
        return True
    if s.startswith("用户要求我作为") or (
        "基于提供的" in s and "生成" in s and "题" in s
    ):
        return True
    return False


def is_dirty_report(report_md: str) -> Tuple[bool, str]:
    """评分报告是否脏（出题腔 / 过短 / 空）。返回 (is_dirty, reason)。"""
    report = (report_md or "").strip()
    if not report:
        return True, "empty"
    head = report[:240]
    if "用户要求我作为" in head:
        return True, "instruction_leak"
    if report.lstrip().startswith("## 面试题") and "生成" in report[:200]:
        return True, "question_list_as_report"
    if "恰好" in report[:120] and "面试题" in report[:120]:
        return True, "question_generation_echo"
    if report.count("\n") < 3 and "题" in report:
        return True, "too_short_questiony"
    # 双通道：几乎全是编号题干
    numbered = re.findall(r"(?m)^\s*\d+[\.、]\s+\S+", report)
    if len(numbered) >= 5 and len(report) < 800 and "改进" not in report and "评分" not in report:
        return True, "looks_like_question_bank"
    return False, ""


def min_turn_rubric(
    *,
    question: str = "",
    answer: str = "",
    action: str = "",
) -> Dict[str, Any]:
    """回合最小量表（机读）：长度、是否空洞套话、是否点题。

    分数 0–1；不替代真人/模型终评，只拦明显无效回合。
    """
    q = (question or "").strip()
    a = (answer or "").strip()
    act = (action or "").strip().lower()
    reasons: List[str] = []
    score = 1.0

    if len(a) < 8:
        score -= 0.55
        reasons.append("answer_too_short")
    if re.fullmatch(r"(好的?|嗯+|是的?|对|ok|OK|知道了)[.。!！]*", a):
        score -= 0.4
        reasons.append("filler_only")
    fluff = ("请再具体一点", "关键步骤", "结合项目实现", "没什么", "不会", "不知道")
    if any(x in a for x in fluff) and len(a) < 40:
        score -= 0.25
        reasons.append("vague_stock")
    # 点题：答案与题目共享 1 个实质词（中文双字或英文词）
    q_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}|\w{3,}", q.lower()))
    a_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}|\w{3,}", a.lower()))
    overlap = q_tokens & a_tokens
    if q and a and len(a) >= 12 and not overlap:
        score -= 0.15
        reasons.append("low_topic_overlap")
    if act and act not in ("follow_up", "next_question", "end", ""):
        score -= 0.1
        reasons.append("unknown_action")

    score = max(0.0, min(1.0, round(score, 4)))
    return {
        "ok": score >= 0.45,
        "score": score,
        "reasons": reasons,
        "overlap_terms": sorted(overlap)[:8],
    }


def filter_clean_questions(items: List[Any], *, want: int = 8) -> List[Any]:
    out: List[Any] = []
    for q in items or []:
        if isinstance(q, str):
            stem = q.strip()
            if is_dirty_question_stem(stem):
                continue
            out.append(stem)
        elif isinstance(q, dict):
            stem = (q.get("question") or q.get("text") or "").strip()
            if is_dirty_question_stem(stem):
                continue
            out.append(q)
        if len(out) >= max(1, want):
            break
    return out
