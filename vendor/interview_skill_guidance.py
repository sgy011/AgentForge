# -*- coding: utf-8 -*-
"""面试/答辩技能指引（吸收开源技能包要点，供出题·追问·评分共用）。

参考：
- https://github.com/Tang-hz/thesis-defense-expert （答辩稿结构 / 高频 Q&A / 应对策略）
- https://github.com/w1163222589-coder/thesis-defense-guide （弱点优先出题 / 不夸大 / 升级追问）
- https://github.com/fenlili0108-source/interview-coach （结论+案例+数据 / 不杜撰指标 / 复盘）
"""
from __future__ import annotations

import re
from typing import Literal

Mode = Literal["interview", "defense"]

HONESTY_RULES = """
诚信红线：
- 题干与追问只能锚定材料中的模块/类/接口/技术/指标；材料未体现处标「材料未体现」，勿编造
- 评分时勿把「计划/设想」当成已完成；勿把仿真当实测、相关当因果
- 考生夸大时在报告中点名「过声称」，而非默认采信
""".strip()

# —— 出题侧 ——
DEFENSE_QUESTION_MIX = """
【答辩出题侧重 — 评委视角】
题型尽量覆盖（可合并，但整体比例接近）：
1. 选题背景与问题定义（为何做、要解决什么）
2. 技术选型与对比（为何选 A 而非 B）
3. 系统设计与核心模块（架构、数据流、关键类/接口名须来自材料）
4. 难点与创新 / 个人贡献（工作量边界）
5. 实验/效果/局限与改进（无数据则问验证计划，勿编数字）
6. 弱点追问：材料缺口、未闭环工程项、过声称风险（weakness-first）

每题：question 可直接朗读；focus 写考察点；follow_ups 给 1 条升级追问（答浅时用）。
禁止空泛题：「谈谈你的项目」「你做了什么」等无材料锚点的题。
""".strip()

INTERVIEW_QUESTION_MIX = """
【面试出题侧重 — 招聘官视角】
题型尽量覆盖：
1. 项目深挖（职责边界、你独立完成的部分）
2. 实现细节（关键路径、数据结构、错误处理）
3. 工程落地（测试、部署、观测、排障）
4. 性能/稳定性（有指标用指标；无则问如何度量）
5. Trade-off 与复盘（若重做会改什么）
6. 协作/抗压（仅当材料有团队/上线经历时）

每题锚定材料实体名；用「结论→证据→细节」考察表达；follow_ups 1 条针对漏项。
禁止八股空题与材料未出现的技术名。
""".strip()

QUESTION_QUALITY_BAR = """
出题质量条：
- 恰好 N 道；type 用简短中文标签（如 选型理由 / 实现深挖 / 工程落地 / 弱点追问）
- 至少 1 道「弱点/缺口」向题（材料不足、未测、未上线、创新点证据弱等）
- 难度递进：前 1/3 确认事实，中段深挖，末段局限/改进或压力题
- tips 可给 0–3 条「考生备考提示」（非题干）
""".strip()

# —— 追问侧（模拟通话）——
TURN_DEFENSE_HINTS = """
答辩追问：偏架构、选型理由、创新边界、个人贡献、已知局限；
可要求「10 秒结论 → 30 秒展开」；考生过声称时请其给出材料内证据位置。
""".strip()

TURN_INTERVIEW_HINTS = """
面试追问：偏实现细节、失败案例、测试与上线、指标来源；
要求具体到模块/接口；空话时追问「你亲手改过哪一段」。
""".strip()

# —— 评分侧 ——
SCORE_RUBRIC_SHARED = """
六维评分校准（每维 0–100 整数，overall 为加权观感分亦可独立给）：
| 维度 | 看什么 |
| 专业知识 | 概念准确、能点名材料中的技术与模块 |
| 表达逻辑 | 结构清晰；面试偏好结论+案例+数据；答辩偏好问题→方案→证据 |
| 项目匹配 | 回答与题目/材料一致；有无答非所问 |
| 体态仪态 | 仅依据过程观察；无观察则给中性分并注明 |
| 表情管理 | 同上 |
| 抗压反应 | 被追问时是否补充证据、是否承认缺口而非编造 |

降分：irrelevant/敷衍、复述题干无实质、虚构指标、前后矛盾。
加分：主动划清个人贡献、承认局限并给改进、用材料内具体名/数据。
""".strip()

REPORT_DEFENSE_EXTRA = """
答辩报告额外要求：
- 点明 Top 暴露点（最多 3 条）：最危险的未闭环问题
- 改进建议按「今日可补 / 答辩前必补」分层
- 勿给录用结论；可用「建议加强…后具备答辩通过潜力」类表述
""".strip()

REPORT_INTERVIEW_EXTRA = """
面试报告额外要求：
- 用人风险与亮点分开写；总结给招聘倾向（下一轮/待定/不建议）+ 一句理由
- 薄弱点诊断要可练：缺哪类证据、建议补哪段 STAR
- 禁止答辩/学业评语口吻
""".strip()

_MODE_TAG = re.compile(r"【模拟(答辩|面试)】")


def detect_mode(text: str = "", *, explicit: str = "") -> Mode:
    """从显式参数或材料标签推断 interview | defense。"""
    e = (explicit or "").strip().lower()
    if e in ("defense", "defence") or "答辩" in (explicit or ""):
        return "defense"
    if e in ("interview",) or (
        "面试" in (explicit or "") and "答辩" not in (explicit or "")
    ):
        return "interview"
    m = _MODE_TAG.search(text or "")
    if m and m.group(1) == "答辩":
        return "defense"
    if "答辩" in (text or "")[:80]:
        return "defense"
    return "interview"


def build_questions_system(*, mode: Mode, n: int) -> str:
    """出题 system prompt（替换 research 内联薄提示）。"""
    mix = DEFENSE_QUESTION_MIX if mode == "defense" else INTERVIEW_QUESTION_MIX
    role = "答辩评委" if mode == "defense" else "技术面试官"
    return (
        f"你是{role}。仅依据用户材料出题。\n"
        f"{HONESTY_RULES}\n\n"
        f"{mix}\n\n"
        f"{QUESTION_QUALITY_BAR.replace('恰好 N 道', f'恰好 {n} 道')}\n\n"
        "只输出一个 JSON 对象，不要 markdown 围栏，不要前言/思考过程：\n"
        "{\n"
        '  "session_title": "简短场次标题",\n'
        '  "questions": [\n'
        '    {"id": 1, "type": "题型标签", "question": "一句完整题干", '
        '"focus": "考察点", "follow_ups": ["一条升级追问"]}\n'
        "  ],\n"
        '  "tips": ["可选备考提示"]\n'
        "}\n"
        f"硬性要求：questions 恰好 {n} 道；question 可直接对考生朗读；"
        "禁止把出题指令、Markdown、思考过程写进 question。"
    )


def build_questions_user_addon(*, mode: Mode, n: int) -> str:
    label = "答辩" if mode == "defense" else "面试"
    return (
        f"【场次】模拟{label}；请生成恰好 {n} 道题。\n"
        "优先从材料弱点与核心模块出题；每题 follow_ups 给 1 条升级追问。\n\n"
    )


def build_turn_system_addon(*, mode: Mode) -> str:
    hint = TURN_DEFENSE_HINTS if mode == "defense" else TURN_INTERVIEW_HINTS
    return f"{hint}\n保持攻击强度：答得虚则追问证据，勿因态度好而放水。"


def build_report_user_addon(*, mode: Mode) -> str:
    extra = REPORT_DEFENSE_EXTRA if mode == "defense" else REPORT_INTERVIEW_EXTRA
    return f"{SCORE_RUBRIC_SHARED}\n\n{extra}\n"
