# -*- coding: utf-8 -*-
"""mark_step(blocked) 过早拦截：加框任务「暂标 blocked」不得卡死整单。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vendor.cosight.cosight_app.cosight.tool.act_toolkit import (  # noqa: E402
    ActToolkit,
    is_premature_blocked,
)


def test_premature_block_progress_notes():
    notes = (
        "【进度】方案已跑通但成品图未产出，故本步暂标 blocked，"
        "待执行逐图标注后即可置为 completed。已解压 27 张图。"
    )
    assert is_premature_blocked("blocked", notes) is True


def test_real_hard_block_still_allowed():
    notes = "FileNotFoundError: No such file and 无法绕过，沙箱不可用"
    assert is_premature_blocked("blocked", notes) is False


def test_completed_never_premature_blocked():
    # completed 走另一套「假完成」拦截，不归 premature_blocked
    assert is_premature_blocked("completed", "随便") is False


def test_inventory_completed_is_premature():
    from vendor.cosight.cosight_app.cosight.tool.act_toolkit import is_premature_completed

    notes = (
        "\u5df2\u89e3\u538b 2.zip\uff0c\u5f90\u653f\u5174\u76f8\u5173\u6750\u6599"
        "\u6e05\u5355\u5df2\u5217\u51fa\uff0c\u6837\u56fe\u6837\u5f0f\u5df2\u89e3\u6790\u3002"
    )
    assert is_premature_completed("completed", notes) is True


def test_toolkit_rejects_premature_without_mutating_plan():
    class _FakePlan:
        def __init__(self):
            self.called = False

        def mark_step(self, *a, **k):
            self.called = True

    plan = _FakePlan()
    toolkit = ActToolkit(plan=plan)
    out = toolkit.mark_step(
        0,
        "blocked",
        "方案已跑通但成品图未产出，故本步暂标 blocked，待执行后即可置为 completed",
    )
    assert "已拒绝" in out
    assert plan.called is False
