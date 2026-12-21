# -*- coding: utf-8 -*-
"""验收闭环：把 Co-Sight 执行层换成假实现，验证「验收 → 自愈/返工 → 降级」的事件序列。

目的不是测 Co-Sight 本身，而是锁住桥接层的编排顺序：
正常交付必须一次过；空交付必须先自愈、再定向返工（限次）、最后降级。

⚠️ 两条口径（2026-10-14 用户确认）：
1. 验收/返工/降级**事件照常上报**（供编排可观测与回归），但前端**不渲染**红字条
   —— 用户看不到任何验收失败提示；
2. 降级说明默认**不写进用户可见正文**（``COSIGHT_VERIFY_SHOW_USER=0``），
   仅显式打开该开关时才拼进 ``final.reply``。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import cosight_bridge as B  # noqa: E402
from services import cosight_verify as V  # noqa: E402


class _FakePlan:
    def __init__(self):
        self.result = ""
        self.steps = []
        self.step_notes = {}


class _FakeCosight:
    """按脚本返回执行结果；所有轮次收到的题目记在类级列表里。"""

    script: list = []
    calls: list = []
    last = None

    def __init__(self, work_space_path="", extra_functions=None, extra_tools=None,
                 enable_deep_search=False):
        self.work_space_path = work_space_path
        self.plan = _FakePlan()
        self.plan_id = f"fake-{id(self)}"

    def execute(self, question, output_format=""):
        _FakeCosight.calls.append(question)
        _FakeCosight.last = self
        return _FakeCosight.script.pop(0) if _FakeCosight.script else ""


@pytest.fixture
def fake_cosight(monkeypatch):
    monkeypatch.setattr(B, "is_cosight_available", lambda **kw: (True, ""))
    monkeypatch.setattr(B, "ProjectCoSight", _FakeCosight)
    monkeypatch.setenv("COSIGHT_VERIFY_REWORK_MAX", "1")
    monkeypatch.delenv("COSIGHT_L1_VERIFY", raising=False)
    monkeypatch.setenv("COSIGHT_VERIFY_REWORK", "1")
    # 默认静默：降级说明不写正文（需显式打开才写入）
    monkeypatch.delenv("COSIGHT_VERIFY_SHOW_USER", raising=False)
    _FakeCosight.script = []
    _FakeCosight.calls = []
    _FakeCosight.last = None
    return _FakeCosight


def _run(monkeypatch, question, script):
    _FakeCosight.script = list(script)
    return list(
        B.run_cosight_stream(
            question,
            work_space=None,
            user_id=999,
            history=[],
            enable_deep_search=False,
        )
    )


def test_good_delivery_passes_first_time(monkeypatch, fake_cosight, tmp_path):
    """正常交付：只跑一轮，事件里是 pass，正文不被追加降级说明。"""
    good = "Transformer 的核心是自注意力：先算 Query 与 Key 的相关性并归一化，" \
           "再用得到的权重对 Value 加权求和，从而捕捉序列内部的依赖。"
    events = _run(monkeypatch, "讲讲 Transformer 的自注意力", [good])
    kinds = [e.get("type") for e in events]
    assert "final" in kinds
    assert "error" not in kinds
    verify = [e for e in events if e.get("type") == "verify"]
    assert verify and verify[-1]["action"] == "pass"
    assert len(_FakeCosight.calls) == 1, "正常交付不应触发返工"
    final = [e for e in events if e["type"] == "final"][0]
    assert "未通过自动验收" not in final["reply"]


def test_eval_shadow_event_when_flag_on(monkeypatch, fake_cosight, tmp_path):
    """AGENT_EVAL_SHADOW=1 时在 final 前发出旁路 eval_shadow，且不改正文。"""
    monkeypatch.setenv("AGENT_EVAL_SHADOW", "1")
    good = "Transformer 的核心是自注意力：先算 Query 与 Key 的相关性并归一化，" \
           "再用得到的权重对 Value 加权求和，从而捕捉序列内部的依赖。"
    events = _run(monkeypatch, "讲讲 Transformer 的自注意力", [good])
    shadow = [e for e in events if e.get("type") == "eval_shadow"]
    assert len(shadow) == 1
    assert "score" in shadow[0]
    final = [e for e in events if e["type"] == "final"][0]
    assert "未通过自动验收" not in final["reply"]
    # 默认关：不应出现影子事件
    monkeypatch.delenv("AGENT_EVAL_SHADOW", raising=False)
    events2 = _run(monkeypatch, "讲讲 Transformer 的自注意力", [good])
    assert not [e for e in events2 if e.get("type") == "eval_shadow"]


def test_empty_delivery_triggers_rework_then_degrade(monkeypatch, fake_cosight, tmp_path):
    """两轮都空：先定向返工一次，仍失败则降级；降级说明默认静默、不写正文。"""
    events = _run(monkeypatch, "把资料整理成 Word 文档给我", ["", ""])
    verify = [e for e in events if e.get("type") == "verify"]
    actions = [e["action"] for e in verify]
    assert "rework" in actions
    assert actions[-1] == "degrade"
    assert len(_FakeCosight.calls) == 2, "最多返工 1 次（共 2 轮）"
    # 返工题目里必须带上验收报告与「只补缺口」的约束
    assert "定向返工" in _FakeCosight.calls[-1]
    final = [e for e in events if e["type"] == "final"][0]
    # 验收红字不对用户展示：默认（COSIGHT_VERIFY_SHOW_USER=0）不写进正文
    assert "未通过自动验收" not in final["reply"]


def test_degrade_note_only_when_show_user_flag_on(monkeypatch, fake_cosight, tmp_path):
    """显式打开 COSIGHT_VERIFY_SHOW_USER=1 时，降级说明才写入正文（守住默认静默）。"""
    monkeypatch.setenv("COSIGHT_VERIFY_SHOW_USER", "1")
    events = _run(monkeypatch, "把资料整理成 Word 文档给我", ["", ""])
    verify = [e for e in events if e.get("type") == "verify"]
    assert [e["action"] for e in verify][-1] == "degrade"
    final = [e for e in events if e["type"] == "final"][0]
    assert "未通过自动验收" in final["reply"]


def test_rework_recovers_on_second_pass(monkeypatch, fake_cosight, tmp_path):
    """第一轮空、第二轮补上：最终按正常交付出，不追加降级说明。"""
    good = "已整理完成，正文包含知识地图、考点精讲与例题，共三章。" \
           "文件已导出，可直接下载查看。"
    events = _run(monkeypatch, "整理成文档", ["", good])
    verify = [e for e in events if e.get("type") == "verify"]
    assert [e["action"] for e in verify][-1] == "pass"
    final = [e for e in events if e["type"] == "final"][0]
    assert "未通过自动验收" not in final["reply"]


def test_rework_disabled_degrades_immediately(monkeypatch, fake_cosight, tmp_path):
    """关掉返工开关：不重试，直接降级告知。"""
    monkeypatch.setenv("COSIGHT_VERIFY_REWORK", "0")
    events = _run(monkeypatch, "把资料整理成 Word 文档给我", [""])
    verify = [e for e in events if e.get("type") == "verify"]
    assert [e["action"] for e in verify] == ["degrade"]
    assert len(_FakeCosight.calls) == 1
