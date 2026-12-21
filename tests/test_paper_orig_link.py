# -*- coding: utf-8 -*-
from services.ai_kb_monitor import _inject_orig_link, repair_paper_kb_docs


def test_inject_orig_link_after_published():
    md = (
        "# T\n\n"
        "**来源**：[arXiv AI](https://arxiv.org/abs/1)\n"
        "**信源 ID**：`arxiv_ai`\n"
        "**摄入日期**：2026-10-02\n"
        "**发布信息**：2026-10-01\n\n"
        "## 核心摘要\nhello.\n"
    )
    out = _inject_orig_link(md, "https://arxiv.org/abs/2501.00001")
    assert "**原文链接**：[https://arxiv.org/abs/2501.00001]" in out
    # idempotent
    assert _inject_orig_link(out, "https://arxiv.org/abs/2501.00001") == out


def test_repair_adds_orig_link(tmp_path):
    wiki = tmp_path / "wiki" / "03_papers"
    wiki.mkdir(parents=True)
    md = (
        "---\n"
        'title: "KaliBench"\n'
        "kind: papers\n"
        "source_id: arxiv_ai\n"
        "url: https://arxiv.org/abs/2501.99999\n"
        "---\n\n"
        "# KaliBench\n\n"
        "**来源**：[arXiv AI](https://arxiv.org/abs/2501.99999)\n"
        "**发布信息**：2026-10-01\n\n"
        "## 核心摘要\n"
        "This is a complete abstract sentence.\n\n"
        "## 关键要点\n- **问题 / 背景**：x\n\n"
        "## 标签\nAI\n"
    )
    p = wiki / "kali.md"
    p.write_text(md, encoding="utf-8")
    rep = repair_paper_kb_docs(tmp_path)
    assert rep["fixed_orig_link"] >= 1
    text = p.read_text(encoding="utf-8")
    assert "原文链接" in text
    assert "https://arxiv.org/abs/2501.99999" in text
