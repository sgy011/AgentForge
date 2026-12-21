# -*- coding: utf-8 -*-
"""GitHub README → 核心摘要：跳过语言条/警告头，句末收尾不硬截。"""
from services.ai_kb_monitor import extract_readme_summary


def test_skips_language_bar_and_warning():
    md = """
# ECC

Language: English | Português (Brasil) | 简体中文 | 日本語

[!WARNING]
Official sources only. Install ECC only from verified channels.

Sponsor ECC Fund the open-source project Community Discord · Q&A

ECC is a Claude Code plugin that packages skills, agents, and hooks
for production agent workflows. It helps teams standardize reviews,
security checks, and deployment guardrails without rewriting prompts.

The project ships as `ecc-universal` on npm and a GitHub App for private repos.
"""
    out = extract_readme_summary(md)
    assert "Language:" not in out
    assert "Official sources only" not in out
    assert "Discord" not in out
    assert "Claude Code plugin" in out
    assert "npm" in out or "GitHub App" in out
    assert not out.endswith("Q&")


def test_sentence_boundary_not_hard_cut():
    body = "这是第一句完整说明项目用途。" * 40 + "这是不应被拦腰截断的结尾句。"
    out = extract_readme_summary("# T\n\n" + body, limit=200)
    assert out.endswith(("。", "…"))
    assert "拦腰" not in out or out.endswith("。")
