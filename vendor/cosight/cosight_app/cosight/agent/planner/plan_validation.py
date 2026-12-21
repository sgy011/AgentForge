# -*- coding: utf-8 -*-
"""计划质量闸门：在 create_plan / update_plan 落库前拦掉不可执行的计划。

背景
----
Planner 通过 function calling 直接调 `PlanToolkit.create_plan`，原先**零校验**：
空步骤、重复步骤、步骤过短、步骤数超限、依赖越界/自环全部原样落库。
一旦落库，下游 `get_ready_steps()` 会因非法依赖永久返回空集，
或因为空/重复步骤让 `Plan.step_statuses` 字典键碰撞（`mark_step` 抛
`Cannot complete step N before its dependencies are completed`），
整条多智能体链路直接卡死或空转。

因此所有「让模型重新规划」的判断都集中在这里，返回**可读的中文原因**，
由 `PlanToolkit` 拼成工具返回值回灌给 Planner，而不是抛异常中断整轮任务。
"""
from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple

MAX_PLAN_STEPS = int(os.environ.get("COSIGHT_PLAN_MAX_STEPS", "12") or 12)
# 注意：这里是「明显不成话」的下限（如单个字母、空壳词），不是质量门槛。
# 设太高会误杀「写报告」这类短但合法的中文步骤；步骤数量的下限交给系统提示词把关。
MIN_STEP_CHARS = int(os.environ.get("COSIGHT_PLAN_MIN_STEP_CHARS", "4") or 4)
MAX_STEP_CHARS = int(os.environ.get("COSIGHT_PLAN_MAX_STEP_CHARS", "160") or 160)

# 步骤里出现这些词说明写的是「过程/工具」而不是「交付物」
_PROCESS_HINT_RE = re.compile(
    r"(调用|使用工具|tool[_ ]?call|函数调用|\bmark_step\b|\bcreate_plan\b|\bupdate_plan\b)",
    re.I,
)

# 步骤文本里这些形态基本都是「复述计划 / 占位」
_PLACEHOLDER_RE = re.compile(r"^(待定|待补充|tbd|todo|步骤\s*\d+|step\s*\d+)[.。:：]?$", re.I)


def _normalize_step_text(text: str) -> str:
    """用于查重的归一化：去编号、去空白、去尾部标点、转小写。"""
    s = (text or "").strip()
    # 去掉 "1." / "1、" / "- " / "* " 之类前缀
    s = re.sub(r"^\s*(?:[-*•]|\d+\s*[.、)）:：])\s*", "", s)
    s = re.sub(r"[\s\u3000]+", "", s)
    s = s.strip("。.；;，,")
    return s.lower()


def _is_news_brief_mode() -> bool:
    return (os.environ.get("COSIGHT_NEWS_BRIEF") or "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
        "enabled",
    )


def _is_model_convert_mode() -> bool:
    return (os.environ.get("COSIGHT_MODEL_CONVERT") or "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
        "enabled",
    )


def validate_plan_steps(steps) -> Tuple[Optional[List[str]], Optional[str]]:
    """校验步骤列表。

    Returns:
        (clean_steps, None)  校验通过，返回清洗后的步骤（去首尾空白）
        (None, reason)       校验失败，reason 是给 Planner 看的中文原因
    """
    if steps is None:
        return None, "步骤列表为空。请用 create_plan 提供至少 1 个步骤。"

    if isinstance(steps, str):
        raw = [seg for seg in re.split(r"[\n]+", steps)]
    elif isinstance(steps, (list, tuple)):
        raw = list(steps)
    else:
        return None, f"步骤列表类型不正确（收到 {type(steps).__name__}），应为字符串数组。"

    cleaned: List[str] = []
    for item in raw:
        if item is None:
            continue
        text = str(item).strip()
        if not text:
            continue
        cleaned.append(text)

    if not cleaned:
        return None, "步骤列表为空（全部是空白项）。请提供至少 1 个可交付的步骤。"

    # 新闻简报：硬拦多步，避免「对话正文」+「成品」强制拆分
    if _is_news_brief_mode() and len(cleaned) > 1:
        return None, (
            f"新闻简报只允许 1 步（收到 {len(cleaned)} 步）。"
            "请合并为单步「今日 AI 新闻简报（含独立原文链接）」，"
            "不要拆成对话正文与成品两步。"
        )

    # 模型转换：单步 convert_model，禁止掺新闻/检索
    if _is_model_convert_mode() and len(cleaned) > 1:
        return None, (
            f"模型转换只允许 1 步（收到 {len(cleaned)} 步）。"
            "请合并为单步「调用 convert_model 导出目标格式」，"
            "不要拆成检索/教程/转换多步。"
        )

    if len(cleaned) > MAX_PLAN_STEPS:
        return None, (
            f"步骤过多（{len(cleaned)} 步，上限 {MAX_PLAN_STEPS} 步）。"
            "请合并同质步骤，只保留真正必要的交付环节。"
        )

    # 按「从具体到笼统」排序检查，避免最短的那条规则先把其他问题盖掉。
    # 1) 占位文本：最明确的坏计划信号
    placeholders = [s for s in cleaned if _PLACEHOLDER_RE.match(s)]
    if placeholders:
        return None, (
            "以下步骤是占位文本，不是真实交付物："
            + "；".join(repr(s) for s in placeholders[:3])
            + "。请写出具体的交付内容。"
        )

    # 2) 查重（归一化后）
    seen: Dict[str, int] = {}
    dups: List[str] = []
    for s in cleaned:
        key = _normalize_step_text(s)
        if not key:
            continue
        if key in seen:
            dups.append(s)
        else:
            seen[key] = 1
    if dups:
        return None, (
            "存在重复步骤："
            + "；".join(repr(s) for s in dups[:3])
            + "。请删除重复项或把重复内容合并成一步。"
        )

    # 3) 过程性描述（写了工具名/检索动作而不是交付物）
    processy = [s for s in cleaned if _PROCESS_HINT_RE.search(s)]
    if processy:
        return None, (
            "以下步骤写的是「过程/工具」而不是「用户将拿到的交付物」："
            + "；".join(repr(s) for s in processy[:3])
            + "。请改写为交付物描述（例如「含来源链接的今日 AI 简报」）。"
        )

    # 4) 长度：最后兜底，只拦「明显不成话」的条目
    too_short = [s for s in cleaned if len(s) < MIN_STEP_CHARS]
    if too_short:
        return None, (
            "以下步骤描述过短，无法确定要交付什么："
            + "；".join(repr(s) for s in too_short[:3])
            + f"。请把每步写成 ≥{MIN_STEP_CHARS} 字的明确交付物描述。"
        )

    too_long = [s for s in cleaned if len(s) > MAX_STEP_CHARS]
    if too_long:
        return None, (
            f"以下步骤描述过长（>{MAX_STEP_CHARS} 字），像是把整段说明塞进了步骤："
            + "；".join(repr(s[:40] + "…") for s in too_long[:2])
            + "。请压缩为一句话交付物。"
        )

    return cleaned, None


def validate_dependencies(
    dependencies, n_steps: int
) -> Tuple[Optional[Dict[int, List[int]]], Optional[str]]:
    """校验依赖关系。

    Returns:
        (deps, None)   校验通过（可能是 None，表示让 Plan 自行生成顺序依赖）
        (None, reason) 校验失败
    """
    if dependencies is None:
        return None, None

    if not isinstance(dependencies, dict):
        return None, (
            f"依赖关系类型不正确（收到 {type(dependencies).__name__}），"
            "应为 {步骤索引: [前置步骤索引]} 形式的对象。"
        )

    normalized: Dict[int, List[int]] = {}

    for raw_key, raw_vals in dependencies.items():
        try:
            key = int(raw_key)
        except (TypeError, ValueError):
            return None, f"依赖关系的键必须是整数索引，收到 {raw_key!r}。"

        if key < 0 or key >= n_steps:
            return None, (
                f"依赖关系里出现了越界步骤索引 {key}（合法范围 0～{n_steps - 1}）。"
                "请重新核对步骤索引，索引从 0 开始。"
            )

        vals: List[int] = []
        if raw_vals is None:
            vals = []
        elif isinstance(raw_vals, (list, tuple, set)):
            vals = list(raw_vals)
        else:
            vals = [raw_vals]

        int_vals: List[int] = []
        for v in vals:
            try:
                iv = int(v)
            except (TypeError, ValueError):
                return None, f"步骤 {key} 的依赖项必须是整数索引，收到 {v!r}。"
            if iv < 0 or iv >= n_steps:
                return None, (
                    f"步骤 {key} 依赖了越界索引 {iv}（合法范围 0～{n_steps - 1}）。"
                )
            int_vals.append(iv)

        # 自环
        if key in int_vals:
            return None, f"步骤 {key} 依赖了自己，请移除该自依赖。"

        # 去重保序
        dedup: List[int] = []
        for iv in int_vals:
            if iv not in dedup:
                dedup.append(iv)

        if dedup:
            normalized[key] = dedup

    cycles = _find_cycle(normalized, n_steps)
    if cycles:
        chain = " → ".join(str(i) for i in cycles)
        return None, (
            f"依赖关系存在循环（{chain}），计划无法形成有向无环图。"
            "请打破其中一条依赖。"
        )

    return (normalized or None), None


def _find_cycle(deps: Dict[int, List[int]], n_steps: int) -> Optional[List[int]]:
    """在依赖图上找环，返回环路径；无环返回 None。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {i: WHITE for i in range(n_steps)}
    stack: List[int] = []

    def dfs(node: int) -> Optional[List[int]]:
        color[node] = GRAY
        stack.append(node)
        for nxt in deps.get(node, []):
            if nxt not in color:
                continue
            if color[nxt] == GRAY:
                # 找到环：截取栈中从 nxt 开始的部分
                if nxt in stack:
                    return stack[stack.index(nxt):] + [nxt]
                return [nxt, node, nxt]
            if color[nxt] == WHITE:
                found = dfs(nxt)
                if found:
                    return found
        stack.pop()
        color[node] = BLACK
        return None

    for i in range(n_steps):
        if color[i] == WHITE:
            found = dfs(i)
            if found:
                return found
    return None


def validate_plan_payload(
    steps, dependencies, *, n_steps_hint: Optional[int] = None
) -> Tuple[Optional[List[str]], Optional[Dict[int, List[int]]], Optional[str]]:
    """一次性校验 steps + dependencies。

    Returns:
        (clean_steps, clean_deps, None) 通过
        (None, None, reason)            不通过
    """
    clean_steps, err = validate_plan_steps(steps)
    if err:
        return None, None, err

    n = len(clean_steps) if n_steps_hint is None else n_steps_hint
    clean_deps, derr = validate_dependencies(dependencies, n)
    if derr:
        return None, None, derr

    return clean_steps, clean_deps, None
