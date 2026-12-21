"""Word 多文档合并：经 doc_gateway 分层双栈（python-docx / Aspose）。"""
from __future__ import annotations

from typing import List, Union


def merge_word_docs(
    file_paths: Union[str, List[str]],
    output_name: str = "merged.docx",
) -> dict:
    """按顺序合并多个 Word（.docx）为一个文档。"""
    from services.doc_gateway import merge_word_docs as _merge

    return _merge(file_paths=file_paths, output_name=output_name)
