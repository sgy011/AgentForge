# -*- coding: utf-8 -*-
"""Co-Sight 交付验收（方案 B）的回归测试。

锁定三件事：
1. 正常交付不能被误杀（否则会白白触发一次昂贵的返工）；
2. 真出问题（空回复 / 缺文件 / 空壳文件 / 编排残留）必须拦住；
3. 自愈与降级告知的行为稳定。
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import cosight_verify as V  # noqa: E402


def _mk(path: Path, size: int = 4096, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if text:
        path.write_text(text, encoding="utf-8")
    else:
        path.write_bytes(b"x" * size)
    return path


def _codes(v):
    return [i["code"] for i in v["issues"]]


def _blocking_codes(v):
    return [i["code"] for i in v["blocking"]]


def test_normal_chat_reply_passes(tmp_path):
    """普通问答、用户没要文件：必须放行，不能触发返工。"""
    v = V.verify_delivery(
        question="用通俗的话讲讲 Transformer 的注意力机制",
        reply="注意力机制可以理解为「按相关性加权取信息」。给定 Query 与一组 Key，先算相似度再 softmax 归一化，用它对 Value 加权求和，得到当前位置的输出。",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[{"tool": "tavily_search", "ok": True}],
        want_files=False,
        exts=(),
    )
    assert v["ok"] is True
    assert v["level"] == "L0"


def test_empty_reply_is_blocking(tmp_path):
    v = V.verify_delivery(
        question="帮我整理一份学习资料",
        reply="",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=False,
    )
    assert v["ok"] is False
    assert "empty_reply" in _blocking_codes(v)


def test_placeholder_reply_is_blocking(tmp_path):
    v = V.verify_delivery(
        question="帮我整理一份学习资料",
        reply=V.EMPTY_PLACEHOLDERS[0],
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=False,
    )
    assert v["ok"] is False
    assert "empty_reply" in _blocking_codes(v)


def test_missing_export_file_is_blocking(tmp_path):
    v = V.verify_delivery(
        question="把这份资料整理成 Word 文档",
        reply="好的，已经整理完成，内容如下……（正文足够长，超过四十个字符的完整说明）",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=True,
        exts=(".docx",),
    )
    assert v["ok"] is False
    assert "no_export_file" in _blocking_codes(v)


def test_format_mismatch_is_blocking(tmp_path):
    html = _mk(tmp_path / "report.html", 20000)
    v = V.verify_delivery(
        question="整理成 Word 和 HTML",
        reply="已完成，正文如下……（一段足够长的交付说明，超过四十个字符）",
        workspace=tmp_path,
        new_files=[html],
        tool_trace=[],
        want_files=True,
        exts=(".docx", ".html"),
    )
    assert v["ok"] is False
    assert "format_mismatch" in _blocking_codes(v)


def test_media_zip_deliverable_passes_without_docx(tmp_path):
    z = _mk(tmp_path / "1_aug.zip", 8000)
    v = V.verify_delivery(
        question="对上传图片做数据增强，每张生成 5 份",
        reply="数据增强已完成，请下载压缩包……（一段足够长的交付说明，超过四十个字符）",
        workspace=tmp_path,
        new_files=[z],
        tool_trace=[],
        want_files=True,
        exts=(".zip",),
    )
    assert v["ok"] is True
    assert not _blocking_codes(v)


def test_media_expect_zip_rejects_docx_only(tmp_path):
    docx = _mk(tmp_path / "说明.docx", 40000)
    v = V.verify_delivery(
        question="对上传图片做数据增强",
        reply="已生成说明文档……（一段足够长的交付说明，超过四十个字符）",
        workspace=tmp_path,
        new_files=[docx],
        tool_trace=[],
        want_files=True,
        exts=(".zip",),
    )
    assert v["ok"] is False
    assert "format_mismatch" in _blocking_codes(v)


def test_scan_pdf_deliverable_passes(tmp_path):
    pdf = _mk(tmp_path / "cert_fixed_扫描.pdf", 12000)
    v = V.verify_delivery(
        question="把证书扫描成 PDF",
        reply="已将证书扫描为单页 PDF，请下载……（一段足够长的交付说明，超过四十个字符）",
        workspace=tmp_path,
        new_files=[pdf],
        tool_trace=[],
        want_files=True,
        exts=(".pdf",),
    )
    assert v["ok"] is True


def test_empty_shell_docx_is_blocking(tmp_path):
    docx = _mk(tmp_path / "报告.docx", 120)
    v = V.verify_delivery(
        question="生成一份 Word 报告",
        reply="报告已生成，请下载查看……（一段足够长的说明文字，超过四十个字符）",
        workspace=tmp_path,
        new_files=[docx],
        tool_trace=[],
        want_files=True,
        exts=(".docx",),
    )
    assert v["ok"] is False
    assert "file_too_small" in _blocking_codes(v)


def test_good_export_passes(tmp_path):
    docx = _mk(tmp_path / "报告.docx", 40000)
    v = V.verify_delivery(
        question="生成一份 Word 报告",
        reply="报告已生成，请下载查看……（一段足够长的说明文字，超过四十个字符）",
        workspace=tmp_path,
        new_files=[docx],
        tool_trace=[{"tool": "file_saver", "ok": True}],
        want_files=True,
        exts=(".docx",),
    )
    assert v["ok"] is True


def test_tool_failure_is_warn_only(tmp_path):
    """工具报错只提示：真没做成交付一定会在别处暴露，不能因此白白返工。"""
    v = V.verify_delivery(
        question="讲讲反向传播",
        reply="反向传播的核心是链式法则：从损失出发逐层回传梯度，先算输出层误差，再按权重回传到隐层，最后用梯度下降更新参数。",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[{"tool": "x", "ok": False}, {"tool": "y", "ok": False}, {"tool": "z", "ok": False}],
        want_files=False,
    )
    assert v["ok"] is True
    assert "tool_failed" in _codes(v)


def test_orchestration_leak_in_short_reply_is_blocking(tmp_path):
    v = V.verify_delivery(
        question="帮我查资料",
        reply="Step0: step_status is completed, step_notes is 已完成",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=False,
    )
    assert v["ok"] is False
    assert "orchestration_leak" in _blocking_codes(v)


def test_orchestration_leak_in_long_reply_is_warn(tmp_path):
    body = "正文" * 800 + "，末尾提到 Progress: 3/3"
    v = V.verify_delivery(
        question="帮我查资料",
        reply=body,
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=False,
    )
    assert v["ok"] is True
    assert "orchestration_leak" in _codes(v)


def test_path_outside_workspace_is_warn(tmp_path):
    v = V.verify_delivery(
        question="整理资料",
        reply="文件在 `/boot/SGY/ToolStack/other/报告.docx`，正文如下……（足够长的说明文字四十字以上）",
        workspace=tmp_path / "ws",
        new_files=[],
        tool_trace=[],
        want_files=False,
    )
    assert "path_outside" in _codes(v)


def test_too_few_rows_is_blocking(tmp_path):
    csv = _mk(tmp_path / "data.csv", text="姓名,成绩,班级,学期,科目,任课教师,平时分,期中分,期末分,总评\n")
    v = V.verify_delivery(
        question="导出成绩表",
        reply="已导出表格，见附件……（一段足够长的说明文字，超过四十个字符的完整描述）",
        workspace=tmp_path,
        new_files=[csv],
        tool_trace=[],
        want_files=True,
        exts=(".csv",),
    )
    assert v["ok"] is False
    assert "too_few_rows" in _blocking_codes(v)


def test_repair_generates_missing_docx(tmp_path):
    md = _mk(tmp_path / "report.md", text="# 标题\n\n" + "内容。" * 200)
    done = V.repair_delivery(
        workspace=tmp_path, new_files=[md], exts=(".docx",), question="整理成 Word"
    )
    assert done, "有 md 且期望 docx 时应能确定性自愈"
    assert (tmp_path / "report.docx").is_file()
    assert (tmp_path / "report.docx").stat().st_size >= V.MIN_BYTES[".docx"]


def test_repair_noop_when_docx_exists(tmp_path):
    md = _mk(tmp_path / "report.md", text="# 标题\n\n" + "内容。" * 200)
    _mk(tmp_path / "report.docx", 40000)
    assert V.repair_delivery(workspace=tmp_path, new_files=[md], exts=(".docx",)) == []


def test_repair_noop_when_docx_not_expected(tmp_path):
    md = _mk(tmp_path / "report.md", text="# 标题\n\n" + "内容。" * 200)
    assert V.repair_delivery(workspace=tmp_path, new_files=[md], exts=(".html",)) == []


def test_build_rework_question_contains_report(tmp_path):
    v = V.verify_delivery(
        question="整理成 Word",
        reply="",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=True,
        exts=(".docx",),
    )
    q = V.build_rework_question("整理成 Word", v["report"], ["a.md"])
    assert "定向返工" in q
    assert "整理成 Word" in q
    assert "empty_reply" in q or "no_export_file" in q
    assert "a.md" in q
    assert "禁止重做" in q


def test_degrade_note_lists_blocking_issues(tmp_path, monkeypatch):
    v = V.verify_delivery(
        question="整理成 Word",
        reply="",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=True,
        exts=(".docx",),
    )
    # 默认不对用户展示验收失败附注
    assert V.degrade_note(v) == ""
    monkeypatch.setenv("COSIGHT_VERIFY_SHOW_USER", "1")
    note = V.degrade_note(v)
    assert "未通过自动验收" in note
    assert "继续" in note
    assert V.degrade_note({"blocking": []}) == ""


def test_l1_semantic_miss_becomes_blocking(tmp_path):
    def judge(q, text, names):
        return False, "只讲了定义，没有给出用户要的清单"

    v = V.verify_delivery(
        question="给我一份 AI 学习路线清单",
        reply="人工智能是研究如何让机器具备感知、推理与学习能力的学科，涵盖机器学习、深度学习、自然语言处理等方向，应用十分广泛。",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=False,
        semantic_judge=judge,
    )
    assert v["ok"] is False
    assert v["level"] == "L1"
    assert "semantic_miss" in _blocking_codes(v)


def test_l1_judge_exception_does_not_block(tmp_path):
    def judge(q, text, names):
        raise RuntimeError("LLM down")

    v = V.verify_delivery(
        question="讲讲反向传播",
        reply="反向传播的核心是链式法则：从损失出发逐层回传梯度，先算输出层误差，再按权重回传到隐层，最后用梯度下降更新参数。",
        workspace=tmp_path,
        new_files=[],
        tool_trace=[],
        want_files=False,
        semantic_judge=judge,
    )
    assert v["ok"] is True, "验收器自己炸了不能影响正常交付"


def test_switches_default(monkeypatch):
    monkeypatch.delenv("COSIGHT_VERIFY_REWORK", raising=False)
    monkeypatch.delenv("COSIGHT_L1_VERIFY", raising=False)
    monkeypatch.delenv("COSIGHT_VERIFY_REWORK_MAX", raising=False)
    assert V.rework_enabled() is True
    assert V.l1_enabled() is False
    assert V.rework_max() == 1

    monkeypatch.setenv("COSIGHT_VERIFY_REWORK", "0")
    monkeypatch.setenv("COSIGHT_L1_VERIFY", "1")
    monkeypatch.setenv("COSIGHT_VERIFY_REWORK_MAX", "5")
    assert V.rework_enabled() is False
    assert V.l1_enabled() is True
    assert V.rework_max() == 3
