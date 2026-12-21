# -*- coding: utf-8 -*-
"""多智能体规划链路与运行时缺陷的回归测试。

覆盖四类已知缺陷（都曾导致线上「任务莫名卡死 / 提前收敛 / 计划无法执行」）：

1. 计划零校验            —— create_plan / update_plan 会放行空步骤、重复步骤、
                            越界依赖、自环、成环，落库后整条链路空转或抛错。
2. 提前收敛竞态          —— 步骤 0 刚完成、步骤 1 尚未调度时被判「已可交付」，
                            步骤 1 被永久标记完成，工作丢失。
3. 交付判定过宽          —— 日志片段 / 计划复述 / 报错堆栈被当成成品。
4. 日志写入阻塞          —— 旋转日志每写一行就压缩整个大文件（2~4s/行），
                            整个任务表现为永久卡死。
"""
import logging
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vendor.cosight.cosight_app.cosight.agent.planner.plan_validation import (  # noqa: E402
    validate_dependencies,
    validate_plan_payload,
    validate_plan_steps,
)
from vendor.cosight.cosight_app.cosight.task.todolist import Plan  # noqa: E402


# ══════════════════════════════════════════════════════════════════════
# 1. 计划质量闸门
# ══════════════════════════════════════════════════════════════════════
def test_ok_plan_passes():
    steps, deps, err = validate_plan_payload(
        ["收集今日 AI 要点", "整理成含来源链接的简报"], None
    )
    assert err is None
    assert steps == ["收集今日 AI 要点", "整理成含来源链接的简报"]
    assert deps is None


def test_news_brief_rejects_body_vs_file_split(monkeypatch):
    """新闻简报态禁止拆成「对话正文」+「成品」两步。"""
    monkeypatch.setenv("COSIGHT_NEWS_BRIEF", "1")
    _, _, err = validate_plan_payload(
        [
            "今日 AI 新闻简报（对话正文）：含日期标题与原文链接",
            "今日 AI 新闻简报成品：含日期标题与原文链接",
        ],
        None,
    )
    assert err and "只允许 1 步" in err

    steps, _, err2 = validate_plan_payload(
        ["今日 AI 新闻简报（含独立原文链接）"], None
    )
    assert err2 is None
    assert steps == ["今日 AI 新闻简报（含独立原文链接）"]
    monkeypatch.setenv("COSIGHT_NEWS_BRIEF", "0")


@pytest.mark.parametrize(
    "steps, keyword",
    [
        ([], "步骤列表为空"),
        (["   ", ""], "步骤列表为空"),
        (["收集今天的 AI 新闻要点", "收集今天的 AI 新闻要点"], "重复步骤"),
        (["abc", "做一个很完整的报告"], "过短"),
        (["待定", "写一份完整报告"], "占位"),
        (["调用 deep_search 检索资料", "写一份完整报告"], "过程/工具"),
    ],
)
def test_bad_steps_rejected(steps, keyword):
    _, _, err = validate_plan_payload(steps, None)
    assert err and keyword in err, err


def test_too_many_steps_rejected():
    steps = [f"整理第{i}个主题的完整内容" for i in range(20)]
    _, _, err = validate_plan_payload(steps, None)
    assert err and "步骤过多" in err


def test_newline_string_steps_accepted():
    """Planner 偶尔把 steps 传成换行字符串，仍应被正确解析。"""
    steps, _, err = validate_plan_payload("第一步收集材料\n第二步整理输出", None)
    assert err is None
    assert steps == ["第一步收集材料", "第二步整理输出"]


@pytest.mark.parametrize(
    "deps, keyword",
    [
        ({1: [5]}, "越界"),
        ({0: [0]}, "依赖了自己"),
        ({0: [1], 1: [0]}, "循环"),
        ({"x": [0]}, "整数索引"),
    ],
)
def test_bad_dependencies_rejected(deps, keyword):
    steps = ["收集材料形成要点", "整理输出成报告"]
    _, _, err = validate_plan_payload(steps, deps)
    assert err and keyword in err, err


def test_good_dependencies_accepted():
    steps = ["收集材料形成要点", "整理输出成报告"]
    _, deps, err = validate_plan_payload(steps, {1: [0]})
    assert err is None
    assert deps == {1: [0]}


def test_dependency_none_means_sequential():
    deps, err = validate_dependencies(None, 3)
    assert err is None and deps is None


def test_plan_toolkit_create_rejects_and_does_not_persist():
    """工具层必须拒绝非法计划，且不修改既有 plan。"""
    from vendor.cosight.cosight_app.cosight.tool.plan_toolkit import PlanToolkit

    plan = Plan()
    toolkit = PlanToolkit(plan)
    out = toolkit.create_plan("测试计划", ["收集今天的 AI 新闻要点", "收集今天的 AI 新闻要点"])
    assert "Plan rejected" in out
    assert "重复步骤" in out
    assert plan.steps == [], "非法计划不得落库"


def test_plan_toolkit_create_accepts_valid_plan():
    from vendor.cosight.cosight_app.cosight.tool.plan_toolkit import PlanToolkit

    plan = Plan()
    toolkit = PlanToolkit(plan)
    out = toolkit.create_plan("今日 AI 简报", ["收集今日 AI 要点", "整理成含来源链接的简报"])
    assert "Plan created successfully" in out
    assert len(plan.steps) == 2


def test_plan_toolkit_update_rejects_bad_deps_without_overwriting():
    from vendor.cosight.cosight_app.cosight.tool.plan_toolkit import PlanToolkit

    plan = Plan()
    toolkit = PlanToolkit(plan)
    toolkit.create_plan("标题", ["收集材料形成要点", "整理输出成报告"])
    before = list(plan.steps)
    out = toolkit.update_plan(None, None, {1: [7]})
    assert "Plan rejected" in out and "越界" in out
    assert plan.steps == before, "被拒绝的 update 不应改动计划"


def test_plan_toolkit_update_with_none_steps_keeps_existing():
    """只改标题（steps=None）时，不得把既有步骤覆盖掉。"""
    from vendor.cosight.cosight_app.cosight.tool.plan_toolkit import PlanToolkit

    plan = Plan()
    toolkit = PlanToolkit(plan)
    toolkit.create_plan("旧标题", ["收集材料形成要点", "整理输出成报告"])
    toolkit.update_plan("新标题", None, None)
    assert plan.title == "新标题"
    assert len(plan.steps) == 2


# ══════════════════════════════════════════════════════════════════════
# 2. 提前收敛竞态
# ══════════════════════════════════════════════════════════════════════
LONG_DELIVERABLE = (
    "# 报告\n\n## 一、背景\n"
    + ("这是正文内容，用于模拟一份完整的交付稿。" * 60)
    + "\n\n## 二、结论\n已完成。"
)


def _runtime():
    from vendor.cosight import runtime

    return runtime


def test_skip_refused_when_pending_steps_exist():
    """核心回归：还有 not_started 步骤时，绝不允许把它判成完成。"""
    rt = _runtime()
    plan = Plan("t", ["产出完整报告正文", "补充数据图表"], {1: [0]})
    plan.mark_step(0, "in_progress")
    plan.mark_step(0, "completed", LONG_DELIVERABLE)

    skipped = rt._skip_remaining_steps_if_deliverable(plan)

    assert skipped is False
    assert plan.step_statuses["补充数据图表"] == "not_started", (
        "待调度步骤被误判为完成（历史竞态缺陷）"
    )


def test_skip_allowed_only_when_all_steps_terminal():
    rt = _runtime()
    plan = Plan("t", ["产出完整报告正文", "补充数据图表"], {1: [0]})
    plan.mark_step(0, "in_progress")
    plan.mark_step(0, "completed", LONG_DELIVERABLE)
    plan.mark_step(1, "blocked", "无法完成：缺少数据源")

    # 全部终态，且存在可交付正文 → 允许收敛（此路径无 not_started 可跳）
    assert rt._skip_remaining_steps_if_deliverable(plan) is False  # 没有可跳对象
    assert rt._reuse_completed_notes_as_final(plan)


def test_reuse_picks_longest_deliverable_note():
    rt = _runtime()
    plan = Plan("t", ["步骤甲产出正文", "步骤乙补充内容"], {1: [0]})
    plan.mark_step(0, "in_progress")
    plan.mark_step(0, "completed", LONG_DELIVERABLE)
    plan.mark_step(1, "in_progress")
    plan.mark_step(1, "completed", "短备注" * 20)
    best = rt._reuse_completed_notes_as_final(plan)
    assert best == LONG_DELIVERABLE


# ══════════════════════════════════════════════════════════════════════
# 3. 交付判定收紧
# ══════════════════════════════════════════════════════════════════════
def test_log_fragment_is_not_deliverable():
    rt = _runtime()
    assert not rt._notes_look_deliverable("[INFO] 处理中 x" * 120, news=False, turbo=True)


def test_plan_replay_is_not_deliverable():
    rt = _runtime()
    fmt = (
        "Plan: t\n==========\n\nProgress: 1/2 steps completed (50.0%)\n\n"
        "Steps:\nStep0 :[✓] xxx\nNotes: " + "y" * 600
    )
    assert not rt._notes_look_deliverable(fmt, news=False, turbo=True)


def test_traceback_is_not_deliverable():
    rt = _runtime()
    tb = "Traceback (most recent call last):\n" + "  at z" * 150
    assert not rt._notes_look_deliverable(tb, news=False, turbo=True)


def test_structured_markdown_is_deliverable_in_turbo():
    rt = _runtime()
    assert rt._notes_look_deliverable(LONG_DELIVERABLE, news=False, turbo=True)


def test_news_requires_source_link():
    rt = _runtime()
    # 简报正文需 ≥800 字才够「可交付」体量
    body = "# 今日 AI 简报\n\n" + ("要点内容与解读。" * 130)
    assert len(body) >= 800
    assert not rt._notes_look_deliverable(body, news=True, turbo=True)
    with_link = body + "\n\n原文：https://example.com/a"
    assert rt._notes_look_deliverable(with_link, news=True, turbo=True)


def test_failed_notes_are_not_deliverable():
    rt = _runtime()
    txt = "已跳过：无法完成。" + "x" * 600
    assert not rt._notes_look_deliverable(txt, news=False, turbo=True)


# ══════════════════════════════════════════════════════════════════════
# 4. 日志写入不得阻塞（历史事故：2~4s/行）
# ══════════════════════════════════════════════════════════════════════
def test_rollover_does_not_recompress_on_every_line(tmp_path, monkeypatch):
    """文件超过 maxBytes 后，连续写入不能被反复压缩拖慢。"""
    from vendor.cosight.cosight_app.common import logger_util as LU

    log_file = tmp_path / "spin.log"
    handler = LU.CompressedRotatingFileHandler(
        str(log_file), max_bytes=64 * 1024, backup_count=3
    )
    handler._CLEAN_MIN_INTERVAL = 0.0  # 不节流清理，专门验证轮转不会失控
    rec = logging.LogRecord("x", logging.INFO, "f.py", 1, "payload " * 20, None, None)

    # 先写满并触发若干次轮转
    for _ in range(400):
        handler.emit(rec)

    t0 = time.time()
    for _ in range(200):
        handler.emit(rec)
    per_line_ms = (time.time() - t0) / 200 * 1000

    # 修复前为 2000ms+/行；修复后应远低于 50ms
    assert per_line_ms < 50, f"日志写入仍过慢：{per_line_ms:.1f} ms/line"


def test_rollover_cooldown_limits_archives(tmp_path):
    """轮转冷却应阻止同一个大文件被连续反复归档。"""
    from vendor.cosight.cosight_app.common import logger_util as LU

    log_file = tmp_path / "cool.log"
    handler = LU.CompressedRotatingFileHandler(
        str(log_file), max_bytes=32 * 1024, backup_count=50
    )
    handler._CLEAN_MIN_INTERVAL = 0.0
    rec = logging.LogRecord("x", logging.INFO, "f.py", 1, "y" * 200, None, None)
    for _ in range(600):
        handler.emit(rec)

    archives = list((tmp_path / "bak").glob("*.tar.gz"))
    # 冷却 5 秒内最多产生很少的归档；不设冷却时会多达几十上百个
    assert len(archives) < 20, f"归档数量异常（疑似反复压缩）：{len(archives)}"


def test_mark_step_is_fast_with_large_workspace(tmp_path):
    """mark_step 不应因工作区文件多而变慢（历史事故：全盘扫描 + 每行压缩）。"""
    # 造一个有规模的工作区
    for d in range(6):
        sub = tmp_path / f"lvl{d}" / "sub"
        sub.mkdir(parents=True, exist_ok=True)
        for i in range(50):
            (sub / f"f{i}.txt").write_text("x", encoding="utf-8")
    (tmp_path / ".git").mkdir(exist_ok=True)
    for i in range(50):
        (tmp_path / ".git" / f"o{i}").write_text("x", encoding="utf-8")

    t0 = time.time()
    plan = Plan("t", ["步骤一内容", "步骤二内容"], None)
    plan.mark_step(0, "in_progress")
    plan.mark_step(0, "completed", "一段用于测试的备注" * 40)
    elapsed = time.time() - t0

    assert plan.step_statuses["步骤一内容"] == "completed"
    assert elapsed < 5.0, f"mark_step 过慢：{elapsed:.2f}s"


# --------------------------------------------------------------------------
# 五、工具参数错误要给出可执行的修正指引
#     背景：线上实测 fetch_website_content 被空参调用约占 7%（4/59），
#     原始报错只有 Python 签名信息，模型读不懂 → 反复空参重试。
# --------------------------------------------------------------------------
def _make_agent():
    """构造一个够用的 BaseAgent 子类实例，只用于测参数错误提示。"""
    import inspect as _inspect
    from vendor.cosight.cosight_app.cosight.agent.base.base_agent import BaseAgent

    class _Dummy(BaseAgent):
        def __init__(self):  # noqa: D107
            self.tools = []
            self.plan = None

    return _Dummy(), _inspect


def _call_with_bad_args(dummy, fn, name, args):
    """复刻 base_agent 里 execute 的异常处理分支，取出返回 content。"""
    import inspect as _inspect

    function_to_call = fn
    function_name = name
    try:
        norm = dummy._normalize_tool_args(function_to_call, args, function_name)
        function_to_call(**norm)
        return ""
    except Exception as e:  # noqa: BLE001
        error_msg = str(e)
        hint = ""
        if isinstance(e, TypeError) and ("required positional argument" in error_msg
                                         or "unexpected keyword argument" in error_msg):
            _sig = _inspect.signature(function_to_call)
            _params = [n for n, p in _sig.parameters.items()
                       if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)]
            _required = [n for n, p in _sig.parameters.items()
                         if p.default is p.empty
                         and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)]
            hint = (f" 请检查参数：{function_name} 接受参数 {_params or '（未知）'}，"
                    f"其中必填 {_required or '（无）'}。"
                    "请重新调用并补齐必填参数（不要用空参数调用）。")
        return f"Execution error: {error_msg}{hint}"


def test_missing_required_arg_gets_actionable_hint():
    dummy, _ = _make_agent()

    def fetch_website_content(website_url):
        return website_url

    out = _call_with_bad_args(dummy, fetch_website_content, "fetch_website_content", {})
    assert "Execution error" in out
    assert "website_url" in out, "必须把真实参数名告诉模型"
    assert "必填" in out
    assert "重新调用" in out


def test_extra_kwarg_gets_hint_too():
    dummy, _ = _make_agent()

    def do_thing(alpha):
        return alpha

    out = _call_with_bad_args(dummy, do_thing, "do_thing", {"beta": 1})
    assert "Execution error" in out
    assert "重新调用" in out


def test_non_typeerror_gets_no_hint():
    """非参数类错误不应附加参数指引（否则误导模型改错方向）。"""
    dummy, _ = _make_agent()

    def boom(path):
        raise ValueError("文件不存在")

    out = _call_with_bad_args(dummy, boom, "boom", {"path": "x"})
    assert "文件不存在" in out
    assert "请检查参数" not in out
