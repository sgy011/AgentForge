# -*- coding: utf-8 -*-
"""学习页分类中文名的回归测试（`services/ai_wiki_browse.py`）。

背景：通用工程分类与 GitHub 项目分类（02_frameworks 下）用了同名 slug
（`serving` / `data-pipeline`），两份词表都被塞进同一个 `LABELS` 字面量，
Python 字典字面量遇到重复键**静默保留后一条**，于是两个分类的中文名同时出错，
而代码里完全看不出来。这里用 AST 把「重复键」这件事本身锁死。
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.ai_wiki_browse import GITHUB_DIR_NAME, LABELS, label_of  # noqa: E402


def _literal_duplicate_keys() -> set:
    """从源码字面量里找重复键（运行时 dict 已经合并了，看不出来）。"""
    tree = ast.parse((ROOT / "services" / "ai_wiki_browse.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "LABELS":
            keys = [k.value for k in node.value.keys]
            return {k for k in keys if keys.count(k) > 1}
    raise AssertionError("源码里找不到 LABELS 字面量，结构变了？")


def test_labels_literal_has_no_duplicate_keys():
    assert _literal_duplicate_keys() == set(), "LABELS 有重复键，后一条会静默覆盖前一条"


def test_same_slug_resolves_by_parent_directory():
    """同名 slug 必须按父目录区分含义。"""
    assert label_of("serving") == "模型服务"
    assert label_of("serving", parent=GITHUB_DIR_NAME) == "推理与服务"
    assert label_of("data-pipeline") == "数据流水线"
    assert label_of("data-pipeline", parent=GITHUB_DIR_NAME) == "数据与文档"


def test_unknown_slug_falls_back_cleanly():
    assert label_of("some-unknown-dir") == "some unknown dir"
    assert LABELS["llm-training"] == "模型训练与微调"
