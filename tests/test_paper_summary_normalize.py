# -*- coding: utf-8 -*-
"""论文核心摘要：句末收尾，不硬截半句。"""
from services.ai_kb_monitor import normalize_paper_summary, repair_paper_kb_docs


def test_hard_cut_4000_rolls_back_to_sentence():
    head = (
        "Do the internal representations encode syntax? We find strong evidence. "
        "To our knowledge, this is the first structural probe study of a Chinese "
        "PLM family with a complete set of "
    )
    # 模拟旧逻辑硬截到 4000 的半截摘要
    pad = "x" * max(0, 4000 - len(head) - 20)
    mid = "Earlier results are solid. "
    blob = (mid + pad + " " + head).strip()
    assert len(blob) >= 3900
    out = normalize_paper_summary(blob[:4000], limit=4000)
    assert out.endswith((".", "。", "…", "!", "?"))
    assert "complete set of" not in out
    assert "strong evidence" in out or "Earlier results" in out


def test_short_complete_unchanged():
    s = "This paper studies Chinese syntax probes in PLMs."
    assert normalize_paper_summary(s) == s


def test_repair_paper_kb_docs(tmp_path):
    wiki = tmp_path / "wiki" / "03_papers" / "zh"
    wiki.mkdir(parents=True)
    body = (
        "We find clear geometric structure in Chinese PLMs. "
        "To our knowledge, this is the first study with a complete set of"
    )
    md = (
        "---\n"
        'title: "Geometry Paper"\n'
        "kind: papers\n"
        "source_id: openalex_zh\n"
        "---\n\n"
        "# Geometry Paper\n\n"
        f"## 核心摘要\n{body}\n\n"
        "## 关键要点\n- **问题 / 背景**：x\n\n"
        "## 标签\nAI, papers\n"
    )
    p = wiki / "demo.md"
    p.write_text(md, encoding="utf-8")
    rep = repair_paper_kb_docs(tmp_path)
    assert rep["fixed_summary"] >= 1
    text = p.read_text(encoding="utf-8")
    assert "complete set of" not in text
    assert "geometric structure" in text
