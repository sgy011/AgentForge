# -*- coding: utf-8 -*-
"""简历分析/优化技能指引（吸收开源 resume-assistant 与岗位匹配简历技能的要点）。

参考：
- https://github.com/NanjingHJLP/hjlp-skills/tree/main/skills/resume-assistant
- https://github.com/wubin1836/ai-hive-agent-skills/tree/main/skills/ai-hive-life-job-match-resume
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

# 强动词（润色时优先替换空话）
STRONG_VERBS_HINT = (
    "领导/管理/发起/协调；实现/交付/创造；开发/设计/实施/部署/自动化/优化；"
    "改进/简化/加速/降低。量化方向：增长%、效率/耗时、规模/用户量、可用率/错误率。"
)

# 推荐工作流（写入系统提示，便于模型自检）
RESUME_WORKFLOW = "推荐闭环：评分(score) → 润色(polish) → 岗位定制(customize，若有 JD) → 导出 → 再评分验证。"

ATS_RULES = """
ATS / 可检索友好：
- 使用标准章节标题（个人信息、求职意向、教育经历、工作/实习经历、项目经历、专业技能、自我评价）
- 避免依赖复杂分栏/文本框传递关键信息；关键词应自然出现在正文
- 无人称代词堆砌；主动语态 + 成果导向；联系方式完整且专业
""".strip()

HONESTY_RULES = """
诚信红线（两份技能共通）：
- 不虚构公司、项目、时间、证书、学历、技能或数字
- 资料不足时写「材料未体现 / 缺口」，不要编造补空白
- 岗位定制时只重排与强化已有证据，弱化无关经历但不凭空新增
""".strip()

POLISH_CHECKLIST = """
润色检查（对照执行，不必逐条输出 ✅/❌，但必须在改写中落实）：
- 联系信息：姓名/邮箱/电话/城市齐全，无多余隐私堆砌
- 简介/求职意向：2–4 句，对准目标岗位，含核心资质与关键词，无套话
- 经历：倒序、日期一致、强动词开头、尽量量化、成果导向、无空白期悬空
- 教育：学位+专业+学校+日期；GPA 仅突出时保留
- 技能：分类、与岗位相关、无「精通 100%」式自评分
- 语法与格式：零明显笔误、时态一致、中英文混排空格、标题层次清晰
""".strip()

SCORE_RUBRIC = """
五维评分（总分 100，须给出整数分与简短理由）：
| 维度 | 分值 | 评估 |
| 内容质量 | 30 | 成就量化、动词强度、相关性、完整性、差异化 |
| 结构格式 | 25 | 布局、一致性、长度、章节顺序、留白/可读性 |
| 语言语法 | 20 | 语法、拼写、语气、清晰度 |
| ATS 优化 | 15 | 关键词、标准标题、格式兼容 |
| 影响力 | 10 | 6 秒可读性、职业故事、专业度 |
等级参考：A+ 95–100 / A 90–94 / B+ 85–89 / B 80–84 / C+ 75–79 / C 70–74 / D 60–69 / F <60
""".strip()

CUSTOMIZE_RULES = """
若用户提供了职位描述（JD）或明确目标岗位，必须做岗位匹配定制：
1. 提取：必备技能、优先技能、核心职责、行业关键词、经验水平
2. 差距：每条要求映射到简历证据 → 强匹配 / 部分匹配 / 缺口；估算匹配分
3. 定制：重写简介以镜像 JD 语言；相关经历要点前移；技能按相关性重排并统一术语
4. 交付说明中包含：岗位关键词、经历证据要点、仍缺失项、投递前检查（1 页/联系方式/关键词自然出现）
""".strip()

_JD_MARKERS = re.compile(
    r"(?i)("
    r"职位描述|岗位要求|岗位职责|任职要求|招聘要求|job\s*description|\bJD\b|"
    r"目标岗位|应聘岗位|针对(?:以下)?岗位|匹配(?:以下)?职位"
    r")"
)


def split_resume_and_jd(
    material: str,
    instructions: str = "",
) -> Tuple[str, str, str]:
    """从材料/附加说明中分离简历正文与 JD。

    返回 (resume_text, jd_text, target_role_hint)。
    """
    mat = (material or "").strip()
    extra = (instructions or "").strip()
    jd = ""
    role = ""

    # 附加说明整段像 JD（looks_like_jd 在模块加载后可用；此处内联避免前向引用困扰）
    if extra and _JD_MARKERS.search(extra) and len(extra) >= 24:
        jd = extra
        m = re.search(
            r"(?:目标岗位|应聘岗位|职位)[：:\s]*([^\n。；]{2,40})",
            extra,
        )
        if m:
            role = m.group(1).strip()
    elif extra and len(extra) < 80 and not _JD_MARKERS.search(extra):
        # 短说明可能是「优化成 Java 后端」
        role = extra
    # 材料内用分隔标记切开（JD 在前或在后都支持）
    if mat:
        parts = re.split(
            r"\n\s*[-=]{3,}\s*\n|\n#{1,3}\s*(?:职位描述|岗位要求|JD)\s*\n",
            mat,
            maxsplit=1,
            flags=re.I,
        )
        if len(parts) == 2:
            a, b = parts[0].strip(), parts[1].strip()
            a_jd, b_jd = looks_like_jd(a), looks_like_jd(b)
            if a_jd and not b_jd:
                # JD --- 简历
                if len(a) > len(jd):
                    jd = a
                mat = b
            elif b_jd and not a_jd:
                # 简历 --- JD
                if len(b) > len(jd):
                    jd = b
                mat = a
            elif a_jd and b_jd:
                # 两段都像：取更长的当 JD，较短当简历材料
                if len(a) >= len(b):
                    jd, mat = (a if len(a) > len(jd) else jd), b
                else:
                    jd, mat = (b if len(b) > len(jd) else jd), a
        elif not jd:
            m = _JD_MARKERS.search(mat)
            if m and m.start() > 80 and len(mat) > 400:
                head, tail = mat[: m.start()].strip(), mat[m.start() :].strip()
                if len(tail) >= 60:
                    mat, jd = head, tail
            elif m and m.start() <= 80 and len(mat) > 400:
                # JD 写在材料开头、后面接简历正文（无分隔线）
                # 尝试在第一个「个人信息/教育/项目」类标题处切开
                sec = re.search(
                    r"\n(?:个人信息|教育经历|工作经历|项目经历|专业技能|求职意向)\s*[:：]?\s*\n",
                    mat,
                )
                if sec and sec.start() > 40:
                    jd_cand, rest = mat[: sec.start()].strip(), mat[sec.start() :].strip()
                    if looks_like_jd(jd_cand) and len(rest) >= 80:
                        jd, mat = jd_cand, rest

    # instr 已作 JD 且材料里又混入同一段时，避免简历被吃掉
    if jd and mat and jd in mat and len(mat) > len(jd) + 40:
        mat = mat.replace(jd, "", 1).strip()
        mat = re.sub(r"\n\s*[-=]{3,}\s*\n", "\n", mat).strip()

    return mat, jd, role


def build_resume_user_addon(*, jd: str = "", target_role: str = "") -> str:
    """拼到 user 消息前的岗位定制附加段。"""
    chunks = []
    if (target_role or "").strip():
        chunks.append(f"【目标岗位】{(target_role or '').strip()}")
    if (jd or "").strip():
        chunks.append("【职位描述 JD】\n" + (jd or "").strip()[:12000])
        chunks.append(
            "请按岗位匹配定制：提取关键词、做差距分析，并在优化说明中给出"
            "「已匹配关键词 / 仍缺口 / 投递检查」。"
            "另写「面试预判」≥8 条（题干/考察点/作答要点，至少 2 条升级追问）。"
            "勿虚构经历填缺口。"
        )
    return ("\n\n".join(chunks) + "\n\n") if chunks else ""


def looks_like_jd(text: str) -> bool:
    t = (text or "").strip()
    if not t or not _JD_MARKERS.search(t):
        return False
    # 短 JD 片段也认（分隔线切开后的一侧可能只有几十字）
    return len(t) >= 24