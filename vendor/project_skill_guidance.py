# -*- coding: utf-8 -*-
"""项目分析技能指引（吸收开源项目评审 / 架构审查要点）。

参考：
- https://github.com/StarXFJ/AI_X_Project_Review_Agent_Generic_V3_1 （证据优先 / 阶段判定 / 降级规则）
- architecture-review / arch-review 类技能（结构、依赖、测试、可观测、性能、DX）
- 本平台既有八章报告结构与六维雷达（profile_radar.RADAR_DIMENSIONS）
"""
from __future__ import annotations

import re
from typing import Tuple

# 与 services.profile_radar.RADAR_DIMENSIONS 保持一致
RADAR_KEYS = (
    "技术深度",
    "工程规范",
    "业务表达",
    "创新亮点",
    "文档完整度",
    "可落地性",
)

HONESTY_RULES = """
证据优先（reward evidence, not polish）：
- 每条结论尽量引用材料中的模块/类名/接口/配置/文件路径；材料不足写「材料未体现」
- 勿把 PPT/概念当成可运行产品；勿把一次 demo 当成真实用户证据
- 勿编造用户数、性能数字、测试覆盖率、仓库链接；缺口给可验证的补充采集问题
- 计划/设想不得按「已完成」打高分
""".strip()

STAGE_RULES = """
项目阶段判定（写进「总体评分」与「项目速览」，并约束上限分）。
用户未必熟悉英文阶段名，报告里必须用「中文全称 + 英文代号」并附一行白话解释，禁止只写 MVP/Idea 等缩写。

| 阶段写法（报告必须用此格式） | 白话含义 | 材料信号 | 评分约束 |
| 创意方案（Idea） | 还在想清楚做什么 | 仅问题/方案/PPT | 总分一般 ≤70；可落地性不宜过高 |
| 原型演示（Prototype） | 能演示，但主流程不稳 | 可演示但未稳 | 无真实用户证据时总分不宜冲高 |
| 最小可用（MVP） | 已能独立跑通一件核心事 | 能完成一个核心任务 | 可给较高分，仍查测试/文档 |
| 可上线（Launch-ready） | 具备上线与真实使用条件 | 部署+测试+安全+用户证据 | 才可冲击高档「可落地性」 |

在「总体评分」开头固定输出：
- **当前阶段**：最小可用（MVP）——白话一句（针对本项目改写，勿照抄表格）
- **阶段速查**（四档各一行，帮助读者对照）：创意方案 / 原型演示 / 最小可用 / 可上线
- **为何判此阶段**：≥3 条材料依据；**升到下一阶段还缺什么**：2–4 条可验证缺口
缺代码/项目文件：工程相关维度按材料折扣；缺 README/运行说明：扣文档完整度与可复现性。
""".strip()

ARCH_LENSES = """
架构与工程透镜（风险节至少覆盖）：
- 模块边界与耦合、依赖健康、入口与数据流
- 测试覆盖与关键路径、错误处理与日志/可观测性
- 性能与扩展点、配置/密钥硬编码、安全与隐私
- 开发体验：README、.env.example、本地启动成本
发现按 高/中/低 排序；每条给现象→影响→短期规避→中期根治。
""".strip()

PLATFORM_TOOLS = """
平台能力（行动项中可具体引用，勿编造未列出的功能）：
图片修复与转换、图片数据增强、数据集制作；音频修复与转换；
文档文稿处理、按模板整理、文档合并；数据标注划分、模型转换；
云智学习、AI 社区；知识库问答；简历/面试答辩工具。
""".strip()

REPORT_FIVE_DIMS = ("完成度", "代码/文档质量", "架构合理性", "工程规范", "创新与亮点")

TRANSFORMATION_PATHS = """
转化路径（在行动项末选 1–2 条最贴切，勿强行创业叙事）：
毕业设计/课程优秀作品、作品集/实习证据、学科竞赛、校园试点、
企业交付、创业孵化、研究延伸、切片重做后再评。
""".strip()

_FOCUS_MARKERS = re.compile(
    r"(?i)(重点关注|分析重点|侧重|请重点|red\s*team|红队|"
    r"答辩准备|工程审查|代码审查|创业|孵化)"
)


def split_material_and_focus(material: str, instructions: str = "") -> Tuple[str, str]:
    """分离项目材料与用户额外关注点。"""
    mat = (material or "").strip()
    extra = (instructions or "").strip()
    focus = ""
    if extra and (_FOCUS_MARKERS.search(extra) or len(extra) < 120):
        focus = extra
    elif extra and len(extra) >= 120 and _FOCUS_MARKERS.search(extra[:200]):
        focus = extra[:500]
    return mat, focus


def build_project_system() -> str:
    """项目分析 system prompt（替换 research 内联薄/旧串）。"""
    radar_example = ",".join(f'"{k}":70' for k in RADAR_KEYS)
    five = "、".join(REPORT_FIVE_DIMS)
    return (
        "你是资深项目评审与实训导师。必须基于用户材料写一份「尽量详细」的中文 Markdown 报告。\n"
        f"{HONESTY_RULES}\n\n"
        f"{STAGE_RULES}\n\n"
        f"{ARCH_LENSES}\n\n"
        f"{PLATFORM_TOOLS}\n\n"
        "硬性要求：\n"
        "- 全文不少于 2200 字（可到 4000 字），禁止缩成提纲应付。\n"
        "- 禁止空话；结论引用具体模块/类名/接口/配置/现象。\n"
        "- 材料不足写「材料未体现」+ 可验证补充问题。\n"
        "- 不要用空的代码块；示例代码必须非空。\n"
        "- 风险按严重度排序；改进项带验收标准与预估工时。\n\n"
        "结构必须齐全（二级标题按序出现，不可合并/省略）：\n\n"
        "## 1. 总体评分\n"
        "- 总分 0–100；先写「当前阶段」中文全称+英文代号+白话一句，再写是否证据降级；\n"
        "  必须附「阶段速查」四档各一行，以及「为何判此阶段 / 升到下一阶段还缺什么」。\n"
        f"- 分项必须用 Markdown 表格（每项 0–20），禁止把多维分数粘在同一行：\n"
        "| 维度 | 得分 |\n| --- | ---: |\n"
        f"| {REPORT_FIVE_DIMS[0]} | 16 |\n"
        f"| {REPORT_FIVE_DIMS[1]} | 14 |\n"
        f"| {REPORT_FIVE_DIMS[2]} | 14 |\n"
        f"| {REPORT_FIVE_DIMS[3]} | 12 |\n"
        f"| {REPORT_FIVE_DIMS[4]} | 16 |\n"
        f"| 合计 | 72 |\n"
        f"（维度固定为：{five}）\n"
        "- 5–8 句评分理由（点名材料事实）；写「若补齐 X/Y 预计分数区间」。\n"
        "- 每个二级标题单独成行，标题前后空一行。\n\n"
        "## 2. 项目速览\n"
        "- 一句话定位；技术栈与模块表（模块|职责|成熟度）；数据流/调用链；\n"
        "  阶段依据可与第 1 节呼应，勿再只甩英文代号。\n\n"
        "## 3. 能力雷达建议（≥8 维）\n"
        "- 至少覆盖：需求分析、后端、前端/交互、数据与存储、测试、部署运维、文档协作、安全合规。\n"
        "- 每维：现状（引用材料）→ 缺口 → 补强动作（工具/练习/验收点）。\n\n"
        "## 4. 亮点（≥5 条）\n"
        "- 每条：亮点 / 为何加分 / 答辩一句话话术。\n\n"
        "## 5. 风险与问题（≥8 条，按严重度）\n"
        "- 每条：现象、根因假设、影响、优先级（高/中/低）、短期规避、中期根治。\n"
        "- 覆盖：脆弱代码、维护债务、测试缺失、硬编码、日志/异常、安全隐私、性能与可观测性。\n\n"
        "## 6. 改进路线图（6 步迭代）\n"
        "- 每步：目标、改动清单（≥4）、验收标准、预估工时、实训产出物、对上一步依赖。\n\n"
        "## 7. 详细行动项与实训建议\n"
        "- 今日可做（3）、本周可做（5）、两周可做（5）：动作+产出物+完成定义。\n"
        "- 答辩/演示检查清单（≥8）；常见追问 5 题及简答要点。\n"
        f"- {TRANSFORMATION_PATHS}\n"
        "- 推荐练习用通用名称，勿编造无效外链。\n\n"
        "## 8. 六维能力 JSON（必须）\n"
        "- 报告末尾单独一行，勿加代码围栏：\n"
        f"SCORES_JSON: {{{radar_example}}}\n"
        "- 六个键名必须完全一致，值为 0–100 整数；与正文评分口径一致（证据不足勿虚高）。\n"
    )


def build_project_user_addon(*, focus: str = "", title_hint: str = "") -> str:
    chunks = [
        "请对以下材料做尽量详细的完整分析报告，章节齐全、条目写满，"
        "不要摘要版，不要输出思考过程。先判定阶段与证据完整度，再评分。\n"
    ]
    if (title_hint or "").strip():
        chunks.append(f"【项目标题提示】{(title_hint or '').strip()}\n")
    if (focus or "").strip():
        chunks.append(
            f"【额外关注】{(focus or '').strip()[:2000]}\n"
            "请在风险与行动项中优先回应上述关注点。\n"
        )
    return "\n".join(chunks) + "\n"
