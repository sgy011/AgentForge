# -*- coding: utf-8 -*-
"""多智能体「研究报告 vs 新闻简报」判定 + 伪造下载路径清洗。

线上真实故障（2026-10-10 用户截图反馈）：

1. **任务被降级**：用户问
   「帮我调查一下最近有关人工智能的新闻或者项目输出一份调查报告」，
   被 `_is_news_briefing_question` 命中关键词「AI 新闻」判成**今日新闻简报** →
   强制「计划只允许 1 步」「必须且只需 get_today_news」「禁止 deep_search」。
   用户开着深度搜索，却被压成单次日更聚合 → 投诉「任务完成过于简单，
   应该使用搜索相关信息和工具获取信息再整合」。

2. **假下载链接**：报告正文里出现
   `- 下载路径：workspace/downloads/2026-10-09.html` 与 `.../newsDetail.html`，
   但这两个文件在 downloads 里**根本不存在**（线上全盘核对过）—— 是模型抓网页时
   随手写下的源页面名。前端 `linkifyDownloadPaths` 无条件把任何
   `workspace/downloads/xxx` 渲染成下载按钮 → 用户点开必然 404，
   观感就是「输出空白文件」。

这里把两条口径锁死。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import cosight_bridge as B  # noqa: E402


# ================================================================ 1. 简报判定

#: (问题, 期望是否判为「新闻简报」)
_NEWS_CASES = [
    # —— 研究型：必须**不**判成简报，让 deep_search 正常参与 ——
    ("帮我调查一下最近有关人工智能的新闻或者项目输出一份调查报告", False),
    ("分析一下最近的AI新闻趋势", False),
    ("调研AI新闻，做一份深度报告", False),
    ("帮我调查最近的AI新闻", False),
    ("给我总结一下本周AI圈的动态", False),
    ("研究一下最近的AI新闻，写份综述", False),
    ("帮我盘点最近的AI新闻和项目", False),
    # —— 快讯型：应判成简报，走单步 get_today_news ——
    ("帮我整理一份今日AI新闻简报", True),
    ("今日AI新闻", True),
    ("要闻速览", True),
    ("最近AI领域有什么新闻", True),
    ("最近有什么AI新闻", True),
    ("今日新闻", True),
    ("详细简报", True),
    ("帮我获取今天的 AI 新闻并生成简报", True),
]


@pytest.mark.parametrize("q,expected", _NEWS_CASES)
def test_news_briefing_vs_research_report(q, expected):
    assert B._is_news_briefing_question(q) is expected, f"{q!r} 判定错误"


def test_research_intent_beats_news_keyword():
    """研究报告优先于新闻简报 —— 这是本次故障的核心口径。"""
    q = "帮我调查一下最近有关人工智能的新闻或者项目输出一份调查报告"
    # 该问句确实含「AI 新闻」形态的关键词机会
    assert "新闻" in q
    # 但带「调查/报告」研究意图 → 不按简报处理
    assert B._is_news_briefing_question(q) is False


def test_news_tool_strip_only_when_actually_briefing():
    """确认简报态才收窄搜索工具，研究态不收窄。"""
    briefing = "帮我整理一份今日AI新闻简报"
    research = "帮我调查最近的AI新闻，输出一份调查报告"
    assert B._is_news_briefing_question(briefing) is True
    assert B._is_news_briefing_question(research) is False
    # 新闻+项目调查：按「动态/项目」口径，不当快讯
    survey = "帮我调查一下最近有关人工智能的新闻或者项目输出一份调查报告"
    assert B._is_ai_news_project_survey_question(survey) is True
    assert B._is_news_briefing_question(survey) is False


# ================================================================ 2. 伪路径清洗

_FAKE_BODY = """## 2.1 开源生态

- 下载路径：`workspace/downloads/2026-10-09.html`

趋势洞察：d1 与 Decision-1 同日发布。

## 2.2 监管政策

- 下载路径：`workspace/downloads/newsDetail.html`

## 2.3 研究论文
学界对工程化科研有系统性反弹。
"""


def test_drop_nonexistent_download_paths_removes_fake_lines():
    """没有真实交付物时，正文里的伪造下载路径必须整行清掉。"""
    out = B._drop_nonexistent_download_paths(_FAKE_BODY, ())
    assert "2026-10-09.html" not in out
    assert "newsDetail.html" not in out
    # 正常正文段落要保留
    assert "趋势洞察" in out
    assert "学界对工程化科研有系统性反弹" in out


def test_drop_nonexistent_keeps_real_deliverable():
    """真实存在的交付物路径必须保留。"""
    real = "workspace/downloads/近期人工智能新闻与项目调查报告.docx"
    body = _FAKE_BODY + f"\n- `{real}`\n"
    out = B._drop_nonexistent_download_paths(body, [real])
    assert "近期人工智能新闻与项目调查报告.docx" in out
    assert "2026-10-09.html" not in out
    assert "newsDetail.html" not in out


def test_drop_nonexistent_matches_by_basename_and_case():
    """白名单按 basename 大小写不敏感比对（工作目录/downloads 可能各一份）。"""
    body = "- 下载路径：`workspace/downloads/Report.HTML`\n"
    out = B._drop_nonexistent_download_paths(body, ["/tmp/ws/run_x/report.html"])
    assert "Report.HTML" in out


def test_drop_nonexistent_partial_line_keeps_prose():
    """一行里既有伪造路径又有正文时，只摘掉路径、保留正文。"""
    line = "详见 - 下载路径：`workspace/downloads/ghost.html`，其余内容照常"
    out = B._drop_nonexistent_download_paths(line, ())
    assert "ghost.html" not in out
    assert "其余内容照常" in out


def test_drop_nonexistent_noop_when_clean():
    """正文没有下载路径时不应改动内容。"""
    body = "## 报告\n\n这是一段没有任何文件路径的正文。\n"
    assert B._drop_nonexistent_download_paths(body, ()) == body.strip()


def test_drop_nonexistent_handles_empty():
    assert B._drop_nonexistent_download_paths("", ()) == ""
    assert B._drop_nonexistent_download_paths(None, ()) == ""


def test_drop_nonexistent_handles_backslash_paths():
    """Windows 反斜杠路径同样要能识别。"""
    body = "- 下载路径：`workspace\\downloads\\fake.html`\n"
    out = B._drop_nonexistent_download_paths(body, ())
    assert "fake.html" not in out


# ================================================================ 3. 交付意图

#: 「输出一份报告」这类措辞必须被判成「用户要文件」。
#: 线上故障（2026-10-10）：`_EXPORT_KEYWORDS` 只认「出一份报告」，
#: 用户说「**输出**一份调查报告」→ want_files=False → prompt 要求「不要主动落盘」
#: → 一个字都没产出；而验收侧又按「要 .docx」判不合格 → 两头打架，
#: 任务必然失败（用户看到的就是「输出空白文件」）。
_WANT_TRUE = [
    "帮我调查一下最近有关人工智能的新闻或者项目输出一份调查报告",
    "输出一份行业分析报告",
    "给我一份AI综述",
    "来个报告",
    "生成一份月度总结文档",
    "写一份调研报告",
    "提供一份白皮书",
    "帮我出一份简报",  # 无新闻语境 → 当要文件
    "做一份研究报告",
    "把结果导出发我",
    "把今日AI新闻简报导出成Word",  # 简报但点名 Word → 要文件
]

_WANT_FALSE = [
    "帮我调研一下AI芯片",
    "最近AI有什么新闻",
    "帮我看看这段代码",
    "解释一下Transformer",
    "这个报告写得怎么样",
    "刚才那份报告的内容是什么",
    "帮我分析一下这份报告",
    # 「生成简报」会命中导出关键词里的「简报」，但今日新闻简报应对话交付，
    # 否则 Planner 会拆成「对话正文」+「成品」两步。
    "帮我获取今天的 AI 新闻并生成简报",
    "帮我整理一份今日AI新闻简报",
    "今日AI新闻",
]


@pytest.mark.parametrize("q", _WANT_TRUE)
def test_export_intent_detected(q):
    assert B._user_wants_export_files(q, []) is True, f"{q!r} 应判为「要文件」"


@pytest.mark.parametrize("q", _WANT_FALSE)
def test_export_intent_not_over_triggered(q):
    assert B._user_wants_export_files(q, []) is False, f"{q!r} 不应判为「要文件」"


def test_export_intent_consistent_when_history_present():
    """同一问句在「空历史」与「有产物历史」下必须得到**一致**结论。

    这是本次故障的核心：`want_files`（决定 prompt 是否要求落盘）与
    验收侧 `exts`（决定是否要求成品）曾经口径相反，导致流程自相矛盾。
    """
    q = "帮我调查一下最近有关人工智能的新闻或者项目输出一份调查报告"
    hist = [
        {"role": "user", "content": q},
        {
            "role": "assistant",
            "content": (
                "已生成。\n\n## 最终文档\n\n已生成可直接下载的最终文件：\n\n"
                "- `workspace/downloads/近期人工智能新闻与项目调查报告.docx`\n"
            ),
        },
    ]
    assert B._user_wants_export_files(q, []) is True
    assert B._user_wants_export_files(q, hist) is True
    # 两种情形下都要给出可验收的格式，否则验收无从判断
    assert B._export_formats_for_question(q, [])[1]
    assert B._export_formats_for_question(q, hist)[1]

