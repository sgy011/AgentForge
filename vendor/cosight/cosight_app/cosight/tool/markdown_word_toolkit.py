# Copyright 2025 ZTE Corporation.
# Markdown → Word 转换工具（供 Actor 注册调用）

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

from vendor.cosight.cosight_app.common.logger_util import logger


class MarkdownWordToolkit:
    """将 Markdown 报告转为 Word 可打开的 .html / .doc / .docx。"""

    def __init__(self, work_space_path: str | None = None):
        self.work_space_path = work_space_path or os.getenv("WORKSPACE_PATH") or os.getcwd()

    def markdown_to_word(
        self,
        file_path: str | None = None,
        content: str | None = None,
        output_name: str | None = None,
        formats: str = "html,docx",
    ) -> str:
        """
        将 Markdown 转为 Word 文档（表格/标题/列表正式渲染）。

        Args:
            file_path: 工作区内 .md 路径（与 content 二选一，可同时提供）
            content: Markdown 正文；若同时给 file_path 则先落盘再转换
            output_name: 输出基名（不含扩展名）；默认与 md 同名
            formats: 逗号分隔，支持 html / docx（可选 doc）；默认 html,docx

        Returns:
            转换结果说明（含生成路径）
        """
        from vendor.cosight.cosight_app.cosight.tool.md_report_formatter import (
            _clean_md_for_word,
            _html_looks_broken,
            convert_md_file_to_doc,
            convert_md_file_to_html,
            convert_md_to_docx,
        )

        wanted = {x.strip().lower() for x in (formats or "html,docx").split(",") if x.strip()}
        md_path = self._resolve_md_path(file_path, content, output_name)
        if not md_path:
            return "ERROR: 请提供 file_path（.md）或 content（Markdown 正文）"

        md_text = Path(md_path).read_text(encoding="utf-8")
        cleaned = _clean_md_for_word(md_text)
        if cleaned != md_text:
            Path(md_path).write_text(cleaned, encoding="utf-8")

        stem = os.path.splitext(md_path)[0]
        generated: list[str] = []
        try:
            if "html" in wanted:
                generated.append(convert_md_file_to_html(md_path, stem + ".html"))
            if "doc" in wanted:
                generated.append(convert_md_file_to_doc(md_path, stem + ".doc"))
            if "docx" in wanted:
                generated.append(convert_md_to_docx(md_path, stem + ".docx"))
        except Exception as e:
            logger.error(f"markdown_to_word failed: {e}", exc_info=True)
            return f"ERROR: Markdown 转 Word 失败: {e}"

        html_check = stem + ".html"
        if os.path.isfile(html_check):
            html = Path(html_check).read_text(encoding="utf-8")
            broken = bool(re.search(r"<p>[^<]*\|[-:\s|]+\|", html)) or _html_looks_broken(html_check)
            if broken:
                Path(md_path).write_text(
                    _clean_md_for_word(Path(md_path).read_text(encoding="utf-8")),
                    encoding="utf-8",
                )
                convert_md_file_to_html(md_path, html_check)
                if "doc" in wanted:
                    convert_md_file_to_doc(md_path, stem + ".doc")
                if "docx" in wanted:
                    convert_md_to_docx(md_path, stem + ".docx")

        msg = "Markdown 已转为 Word：" + "；".join(generated)
        logger.info(msg)
        return msg

    def _resolve_md_path(
        self,
        file_path: str | None,
        content: str | None,
        output_name: str | None,
    ) -> Optional[str]:
        if file_path:
            path = file_path
            if not os.path.isabs(path):
                path = os.path.join(self.work_space_path, os.path.basename(path))
            if not path.lower().endswith(".md"):
                path = os.path.splitext(path)[0] + ".md"
            if content is not None and str(content).strip():
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text(str(content), encoding="utf-8")
            if os.path.isfile(path):
                return path
            return None

        if content is not None and str(content).strip():
            name = (output_name or "报告").strip()
            name = re.sub(r'[\\/:*?"<>|]+', "_", name)
            # 去掉 .docx/.pdf 等后再加 .md，避免 TripAgent_报告.docx.md → 转 Word 成 .docx.docx
            try:
                from tools.file_utils import strip_known_suffixes

                name = strip_known_suffixes(name) or name
            except Exception:
                while True:
                    low = name.lower()
                    cut = False
                    for suf in (".docx", ".doc", ".pdf", ".html", ".htm", ".md", ".txt"):
                        if low.endswith(suf) and len(name) > len(suf):
                            name = name[: -len(suf)]
                            cut = True
                            break
                    if not cut:
                        break
            if not name.lower().endswith(".md"):
                name += ".md"
            path = os.path.join(self.work_space_path, name)
            Path(path).write_text(str(content), encoding="utf-8")
            return path
        return None
