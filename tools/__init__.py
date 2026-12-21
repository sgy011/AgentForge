# -*- coding: utf-8 -*-
"""Register all agent tools (no community)."""
from __future__ import annotations

from core.registry import ToolSpec, registry
from tools import (
    audio_convert,
    batch_zip,
    dataset_make,
    dataset_split,
    deep_search_tool,
    document_scan,
    image_convert,
    image_generate,
    knowledge_organize,
    model_convert,
    research,
    template_fill,
    text_process,
    web_search,
    word_merge,
    workspace_files,
)


def _schema(props: dict, required=None) -> dict:
    return {
        "type": "object",
        "properties": props,
        "required": required or [],
    }


def _export_word_pdf(file_path: str = "", output_name: str = "") -> dict:
    from services.doc_gateway import export_pdf

    return export_pdf(file_path=file_path, output_name=output_name)


def register_all_tools() -> None:
    registry.register(
        ToolSpec(
            name="list_workspace_files",
            description=(
                "List files. In creation space use kind=project to list the open folder. "
                "Otherwise lists uploads/downloads."
            ),
            parameters=_schema(
                {
                    "kind": {
                        "type": "string",
                        "enum": ["all", "uploads", "downloads", "project"],
                        "description": "Area to list; use project for creation space",
                    }
                }
            ),
            handler=research.list_workspace_files,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="read_uploaded_file",
            description=(
                "读取用户已上传文件的**真实内容**（绝对路径，uploads/downloads/workspace 内）。"
                "支持 txt/md/csv/json/代码/Word/Excel/PPT/PDF/ZIP/图片。"
                "用户消息里出现「文件路径: …」时，若上下文未给出内容或需要看更多，调用本工具；"
                "注意：read_workspace_file 只能读创作空间内相对路径，读上传文件请用本工具。"
                "ZIP 会返回条目清单与内部文本；图片返回视觉描述，要提取图中文字请用 scan_document。"
            ),
            parameters=_schema(
                {
                    "path": {
                        "type": "string",
                        "description": "文件的绝对路径（来自「文件路径: …」）",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "最多返回多少字符，默认 60000",
                    },
                },
                ["path"],
            ),
            handler=research.read_uploaded_file,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="read_workspace_file",
            description=(
                "Read a text file inside the current creation-space folder. "
                "path is relative to the open project, e.g. SKILL.md or src/main.py."
            ),
            parameters=_schema(
                {
                    "path": {"type": "string", "description": "Relative path in the open folder"},
                    "start_line": {"type": "integer", "description": "Optional 0-based start line"},
                    "end_line": {"type": "integer", "description": "Optional exclusive end line"},
                },
                ["path"],
            ),
            handler=workspace_files.read_workspace_file,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="write_workspace_file",
            description=(
                "Create or overwrite a text file in the current creation-space folder. "
                "Use this to add new files or edit existing ones. mode=overwrite|append. "
                "Overwriting an existing file returns need_confirm; wait for the user to "
                "confirm in the UI, or call again with confirmed=true and the same confirm_id. "
                "If path/scope is unclear, ask the user first — do not guess."
            ),
            parameters=_schema(
                {
                    "path": {"type": "string", "description": "Relative path, e.g. notes/plan.md"},
                    "content": {"type": "string", "description": "Full file content to write"},
                    "mode": {
                        "type": "string",
                        "enum": ["overwrite", "append"],
                        "description": "overwrite (default) or append",
                    },
                    "confirmed": {
                        "type": "boolean",
                        "description": "Set true only after user confirmed overwrite (with confirm_id)",
                    },
                    "confirm_id": {
                        "type": "string",
                        "description": "confirm_id from a prior need_confirm response",
                    },
                },
                ["path", "content"],
            ),
            handler=workspace_files.write_workspace_file,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="delete_workspace_file",
            description=(
                "Delete a file (or empty directory) inside the current creation-space folder. "
                "First call returns need_confirm without deleting; the UI asks the user. "
                "After confirmation the server executes, or call again with confirmed=true "
                "and confirm_id. If the user did not name a clear path, ask before calling."
            ),
            parameters=_schema(
                {
                    "path": {"type": "string", "description": "Relative path to delete"},
                    "confirmed": {
                        "type": "boolean",
                        "description": "Set true only after user confirmed (with confirm_id)",
                    },
                    "confirm_id": {
                        "type": "string",
                        "description": "confirm_id from a prior need_confirm response",
                    },
                },
                ["path"],
            ),
            handler=workspace_files.delete_workspace_file,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="delete_workspace_files",
            description=(
                "Delete multiple files in the creation-space folder in one confirmed batch. "
                "Pass paths as a list. First call returns need_confirm with the full list; "
                "the UI shows the checklist. Prefer this over many single deletes."
            ),
            parameters=_schema(
                {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Relative paths to delete",
                    },
                    "confirmed": {"type": "boolean"},
                    "confirm_id": {"type": "string"},
                },
                ["paths"],
            ),
            handler=workspace_files.delete_workspace_files,
            category="system",
        )
    )
    # 创作空间「运行代码」尚未开放 → 不注册该工具，避免模型调用后拿到「功能未开放」，
    # 也避免在对外接口暴露一个可执行任意命令的能力。上线时设 STUDIO_CODE_RUN_ENABLED=1。
    from config import STUDIO_CODE_RUN_ENABLED

    if STUDIO_CODE_RUN_ENABLED:
        registry.register(
            ToolSpec(
                name="run_workspace_command",
                description=(
                    "Run a program inside the open creation-space folder (cwd=project root) "
                    "and return stdout/stderr/exit_code. Use to verify code works. "
                    "Prefer file= for scripts (e.g. main.py); or command like 'python main.py'. "
                    "No pipes/shell chaining. Allowed: python/node/java/php/ruby/lua/tsc/pytest."
                ),
                parameters=_schema(
                    {
                        "command": {
                            "type": "string",
                            "description": "Simple command, e.g. python main.py",
                        },
                        "file": {
                            "type": "string",
                            "description": "Relative script path to run, e.g. src/demo.py",
                        },
                        "args": {
                            "type": "string",
                            "description": "Extra args as a string, e.g. --limit 3",
                        },
                        "timeout": {
                            "type": "number",
                            "description": "Seconds, default 30, max 120",
                        },
                    }
                ),
                handler=workspace_files.run_workspace_command,
                category="system",
            )
        )
    registry.register(
        ToolSpec(
            name="convert_image",
            description=(
                "Image convert/repair/augment. Supports single image or .zip. "
                "Modes: convert (转成jpg/png), repair (修复), augment (数据增强: flip/rotate/brightness/crop). "
                "requirement e.g. 转成jpg / 数据增强每张5份. "
                "NOT for project source-zip analysis or dataset crawl."
            ),
            parameters=_schema(
                {
                    "file_path": {
                        "type": "string",
                        "description": "Image path or .zip path (workspace uploads/downloads)",
                    },
                    "output_format": {
                        "type": "string",
                        "description": "Target format; for zip/augment default jpg",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["convert", "repair", "augment"],
                    },
                    "quality": {"type": "integer"},
                    "requirement": {"type": "string"},
                },
                ["file_path"],
            ),
            handler=image_convert.convert_image,
            category="media",
        )
    )
    registry.register(
        ToolSpec(
            name="generate_image",
            description=(
                "【文生图】根据文字描述生成配图（默认 qwen-image-3.0 @ 千问兼容端点）。"
                "用户说「生成图片 / 画一张 / 配图 / 示意图帮理解」时调用；"
                "整理学习资料需要帮助理解的示意图时也可调用。"
                "prompt 写清画面内容与风格；结果落盘 downloads。"
            ),
            parameters=_schema(
                {
                    "prompt": {
                        "type": "string",
                        "description": "画面描述（中英文均可）",
                    },
                    "requirement": {
                        "type": "string",
                        "description": "同 prompt，可选",
                    },
                    "output_name": {
                        "type": "string",
                        "description": "输出文件名（可选）",
                    },
                    "size": {
                        "type": "string",
                        "description": "如 1328x1328 / 1024x1024",
                    },
                    "n": {
                        "type": "integer",
                        "description": "张数 1–4，默认 1",
                    },
                }
            ),
            handler=image_generate.generate_image,
            category="media",
        )
    )
    registry.register(
        ToolSpec(
            name="scan_document",
            description=(
                "【文档扫描·扫描全能王风格】把拍照/截图的纸质文档、证书、证件、票据、表格等扫描成可下载文件。"
                "流程：透视裁边/纠偏去歪 → 增强（证书彩色保真）→ 可选 OCR → 导出。"
                "证书/证件：必须调用本工具，默认保存为清晰证书图片（jpg/png），不做黑白二值化。"
                "图片表格整理成 Excel：必须调用本工具，output_format=xlsx（OCR 后出 .xlsx），禁止只出 PDF/图。"
                "也可导出 Word/PDF/Markdown/TXT/HTML。"
                "用户说：扫描成文档、保存为证书图、导出图片、拍照转Word、OCR、证件扫描、"
                "表格扫描成excel、整理成excel表格 时必须调用。"
                "仅处理图片/照片；不要用于把 PDF 模板转 Word——模板填表请用 fill_word_template。"
                "requirement 可写：保存为证书图片 / 转成word / 只要pdf / 整理成excel / png。"
            ),
            parameters=_schema(
                {
                    "file_path": {
                        "type": "string",
                        "description": (
                            "图片路径、图片 zip，或多张图（换行/|/;分隔）。"
                            "多图会按顺序合成多页 Word/PDF/Excel。"
                        ),
                    },
                    "output_format": {
                        "type": "string",
                        "enum": ["docx", "pdf", "md", "txt", "html", "image", "xlsx", "both", "all"],
                        "description": "默认 both(Word+PDF)；证书默认 image；表格→Excel 用 xlsx",
                    },
                    "requirement": {
                        "type": "string",
                        "description": "如 保存为证书图片、转成Word、整理成excel、全部格式、png",
                    },
                    "enhance_mode": {
                        "type": "string",
                        "enum": ["document", "photo", "certificate"],
                        "description": "document=白底；photo=彩色；certificate=证书保真",
                    },
                    "ocr": {
                        "type": "boolean",
                        "description": "是否 OCR；导出图片/证书可不做；xlsx 必须 OCR",
                    },
                },
                ["file_path"],
            ),
            handler=document_scan.scan_document,
            category="media",
        )
    )
    registry.register(
        ToolSpec(
            name="convert_audio",
            description=(
                "Convert audio OR a .zip of audio via ffmpeg. "
                "ONLY when user asks media convert (e.g. 转成mp3). "
                "NOT for project zip analysis or pack-only. "
                "requirement e.g. 转成mp3."
            ),
            parameters=_schema(
                {
                    "file_path": {
                        "type": "string",
                        "description": "Audio path or .zip path",
                    },
                    "output_format": {"type": "string"},
                    "bitrate": {"type": "string"},
                    "requirement": {"type": "string"},
                },
                ["file_path"],
            ),
            handler=audio_convert.convert_audio,
            category="media",
        )
    )
    registry.register(
        ToolSpec(
            name="convert_model",
            description=(
                "Convert ML model files: .pt/.pth (YOLO/PyTorch) → onnx/tflite etc. "
                "Call when user asks 转成ONNX / export onnx / YOLOE.pt to onnx. "
                "file_path optional if model already in uploads. "
                "Do NOT answer with pip install tutorials — call this tool. "
                "If no file: short reply 请先上传模型文件."
            ),
            parameters=_schema(
                {
                    "file_path": {
                        "type": "string",
                        "description": "Model path under workspace; optional if uploads has it",
                    },
                    "output_format": {
                        "type": "string",
                        "description": "onnx|tflite|pt|pth，默认 onnx",
                    },
                    "requirement": {
                        "type": "string",
                        "description": "e.g. 转成 onnx / YOLOE-11s.pt 转换成 ONNX",
                    },
                    "input_shape": {
                        "type": "string",
                        "description": "Optional e.g. 1,3,640,640",
                    },
                    "opset_version": {"type": "integer"},
                }
            ),
            handler=model_convert.convert_model,
            category="media",
        )
    )
    registry.register(
        ToolSpec(
            name="make_batch_zip",
            description=(
                "Pack multiple workspace files into one ZIP for batch processing. "
                "Call when user multi-selects files / asks 打包成zip / 批量处理. "
                "file_paths: list or comma/newline separated paths under workspace."
            ),
            parameters=_schema(
                {
                    "file_paths": {
                        "description": "Path list, or comma / newline separated string",
                    },
                    "zip_name": {"type": "string", "description": "Output zip name, optional"},
                },
                ["file_paths"],
            ),
            handler=batch_zip.make_batch_zip,
            category="files",
        )
    )
    registry.register(
        ToolSpec(
            name="merge_word_docs",
            description="Merge multiple local .docx files in order.",
            parameters=_schema(
                {
                    "file_paths": {"description": "Path list or | / newline / ; separated string"},
                    "output_name": {"type": "string"},
                },
                ["file_paths"],
            ),
            handler=word_merge.merge_word_docs,
            category="docs",
        )
    )
    registry.register(
        ToolSpec(
            name="fill_word_template",
            description=(
                "按模板版式填写内容稿。source_path=已写好内容的文档（通常 .docx）；"
                "template_path=模板（.docx，文件名常含「模板」）。"
                "Also accepts file_paths=[源, 模板]. "
                "PDF 模板会自动经 Aspose 转 Word 后填写（产出可能带评估版水印，属正常）。"
                "禁止对 PDF 模板调用 scan_document。"
            ),
            parameters=_schema(
                {
                    "source_path": {
                        "type": "string",
                        "description": "源文档路径（已写内容，非模板；通常 .docx）",
                    },
                    "template_path": {
                        "type": "string",
                        "description": "模板路径（.docx；版式/书签，常含「模板」）",
                    },
                    "file_paths": {
                        "description": "可选 [源, 模板] 路径列表或逗号分隔",
                    },
                    "output_name": {"type": "string"},
                    "use_llm": {"type": "boolean", "description": "默认 true，语义匹配未命中槽位"},
                },
            ),
            handler=template_fill.fill_template,
            category="docs",
        )
    )
    registry.register(
        ToolSpec(
            name="export_word_pdf",
            description=(
                "Convert a local .docx to PDF via doc gateway. "
                "Backend auto-selected: licensed Aspose > LibreOffice > evaluation Aspose."
            ),
            parameters=_schema(
                {
                    "file_path": {"type": "string", "description": "本地 .docx 路径"},
                    "output_name": {"type": "string", "description": "可选输出名"},
                },
                ["file_path"],
            ),
            handler=_export_word_pdf,
            category="docs",
        )
    )
    registry.register(
        ToolSpec(
            name="organize_knowledge",
            description=(
                "【知识整理·一键交付】根据用户上传的历年考试试卷及相关学习文件，"
                "整理成小白也能看懂、学完能应试的系统学习讲义"
                "（含知识地图、考点精讲、例题、速记与冲刺计划）。"
                "自行读取上传文件并导出：HTML（左侧目录:右侧正文≈1:10）与/或 Word。"
                "用户提到「系统学习讲义 / 知识地图 / 考点精讲 / 速记与冲刺 / 左目录 HTML / 整理试卷」时优先调用；"
                "禁止先 extract_document_content，禁止 execute_code 手写 HTML。"
                "file_path/file_paths 可空（自动取最近上传）；requirement 建议传用户原话。"
            ),
            parameters=_schema(
                {
                    "file_path": {
                        "type": "string",
                        "description": "单个学习文件路径（PDF/Word/TXT/MD/PPT/ZIP）",
                    },
                    "file_paths": {
                        "description": "多个文件路径列表，或逗号/换行分隔字符串",
                    },
                    "requirement": {
                        "type": "string",
                        "description": "整理侧重，如：按章节讲透 + 例题 + 冲刺计划",
                    },
                    "output_format": {
                        "type": "string",
                        "description": "both|word|html|docx，默认 both（Word+HTML）",
                    },
                    "output_name": {"type": "string", "description": "输出文件名（可选）"},
                    "title": {"type": "string", "description": "讲义标题（可选）"},
                }
            ),
            handler=knowledge_organize.organize_knowledge,
            category="docs",
        )
    )
    registry.register(
        ToolSpec(
            name="process_text",
            description=(
                "文稿处理：clean/summary/rewrite/outline；"
                "Markdown/报告 转 Word（真实表格）用 mode=to_word 或 output_format=docx。"
                "用户说「转成word / md转docx / 导出word / 表格正确」时必须调用本工具。"
                "禁止在「按模板编写」任务中调用本工具（尤其 outline）：模板填表请用 fill_word_template，交付 .docx。"
            ),
            parameters=_schema(
                {
                    "text": {"type": "string"},
                    "file_path": {"type": "string"},
                    "mode": {
                        "type": "string",
                        "enum": ["clean", "summary", "rewrite", "outline", "to_word"],
                    },
                    "save_output": {"type": "boolean"},
                    "output_name": {"type": "string"},
                    "output_format": {
                        "type": "string",
                        "description": "auto|md|docx|txt；要 Word 时用 docx",
                    },
                    "requirement": {
                        "type": "string",
                        "description": "如 转成word、保留表格",
                    },
                }
            ),
            handler=text_process.process_text,
            category="docs",
        )
    )
    registry.register(
        ToolSpec(
            name="web_search",
            description=(
                "【联网搜索】DeepSeek Search：按关键词检索实时网页，返回标题/链接/摘要。"
                "用户要查最新资讯、事实、产品动态、政策时优先调用；"
                "需要某条链接全文时再调用 fetch_webpage。"
            ),
            parameters=_schema(
                {
                    "query": {"type": "string", "description": "搜索关键词或问题"},
                    "count": {
                        "type": "integer",
                        "description": "返回条数，默认 8，最大 20",
                    },
                    "need_content": {
                        "type": "boolean",
                        "description": "是否尝试附带正文，默认 false",
                    },
                },
                ["query"],
            ),
            handler=web_search.web_search,
            category="search",
        )
    )
    registry.register(
        ToolSpec(
            name="fetch_webpage",
            description=(
                "【网页抓取】DeepSeek Fetch：抓取单个公开网页并转为 Markdown。"
                "适合在 web_search 得到链接后深入阅读；勿用于需登录页面。"
            ),
            parameters=_schema(
                {
                    "url": {"type": "string", "description": "完整 http(s) 链接"},
                },
                ["url"],
            ),
            handler=web_search.fetch_webpage,
            category="search",
        )
    )
    registry.register(
        ToolSpec(
            name="deep_search",
            description=(
                "【深度搜索·仅多智能体】联网深度检索：搜索→筛选→读网页→总结。"
                "仅在多智能体模式且用户开启「深度搜索」时调用；单智能体模式不可用。"
                "query 为检索问题；返回 summary/report，整理后直接回复用户。"
                "底层检索优先 Tavily，不可用时自动用 DeepSeek Search。"
            ),
            parameters=_schema(
                {
                    "query": {"type": "string", "description": "要深度检索的问题"},
                    "question": {"type": "string", "description": "同 query，可选别名"},
                }
            ),
            handler=deep_search_tool.deep_search,
            category="search",
        )
    )
    registry.register(
        ToolSpec(
            name="get_today_news",
            description=(
                "【默认资讯源·多源聚合】拉取 GitHub ai-news-daily，并在简报模式下用深度搜索+"
                "中文媒体+钛媒体补齐（每条含独立原文 URL），按信源轮询取 limit 篇（默认8，简报至少10）。"
                "用户问今日资讯/AI新闻/新闻简报时必须立刻调用；默认 topic=ai_news_daily。"
                "可选 topic=tmtpost 走钛媒体快报（同页汇总、无分条原文）。"
                "返回 digest/report 全文（每条含原文链接与 source），须原样发给用户，不要压成标题列表；"
                "默认不要导出 Word/HTML/md 文件，除非用户明确要求导出。"
            ),
            parameters=_schema(
                {
                    "limit": {"type": "integer", "description": "条数，默认 8；新闻简报建议 10"},
                    "use_ai_summary": {
                        "type": "boolean",
                        "description": "是否再用 AI 改写摘要；ai_news_daily 默认 false（已有详情）",
                    },
                    "topic": {
                        "type": "string",
                        "enum": ["ai_news_daily", "tmtpost"],
                        "description": "默认 ai_news_daily；tmtpost=钛媒体快报",
                    },
                    "page_url": {
                        "type": "string",
                        "description": "可选：tmtpost 覆盖快报页 URL；ai_news_daily 可传 YYYY-MM-DD 指定日期",
                    },
                }
            ),
            handler=research.get_today_news,
            category="news",
        )
    )
    registry.register(
        ToolSpec(
            name="monitor_ai_knowledge",
            description=(
                "监测并入库 AI 专业知识信源到 workspace/zsk（信源可扩展，当前含 arXiv、"
                "HF Papers/Blog、DeepMind、Google Research、BAIR、GitHub AI README 等）。"
                "GitHub 只存 md 说明不拉源码；过滤营销资讯；不调用部署模型嵌入 API。"
                "用户要求更新专业知识库、监测论文/实验室/GitHub 说明入库时调用。"
            ),
            parameters=_schema(
                {
                    "limit_per_source": {
                        "type": "integer",
                        "description": "每个信源最多入库条数，默认 6",
                    },
                }
            ),
            handler=research.monitor_ai_knowledge,
            category="knowledge",
        )
    )
    registry.register(
        ToolSpec(
            name="lint_ai_knowledge",
            description="质检本地 Wiki 知识库：过薄摘要、缺 frontmatter、重复 URL、过期条目；写 lint-report。",
            parameters=_schema({}),
            handler=research.lint_ai_knowledge,
            category="knowledge",
        )
    )
    registry.register(
        ToolSpec(
            name="eval_ai_knowledge",
            description="金标问答评测：检查混合检索是否命中期望 Wiki 路径。",
            parameters=_schema(
                {"top_k": {"type": "integer", "description": "召回条数，默认 5"}}
            ),
            handler=research.eval_ai_knowledge,
            category="knowledge",
        )
    )
    registry.register(
        ToolSpec(
            name="condense_ai_knowledge",
            description=(
                "浓缩过薄 Wiki 页为「浓缩要点（自动）」；可传 path 单篇，或 limit 批量。"
                "用户要求加深知识库、补全要点卡时调用。"
            ),
            parameters=_schema(
                {
                    "path": {"type": "string", "description": "可选，单篇 wiki 相对/绝对路径"},
                    "limit": {"type": "integer", "description": "批量浓缩条数，默认 5"},
                    "force": {"type": "boolean", "description": "是否覆盖已有浓缩块"},
                }
            ),
            handler=research.condense_ai_knowledge,
            category="knowledge",
        )
    )
    registry.register(
        ToolSpec(
            name="feedback_ai_knowledge",
            description="记录知识库问答是否有用（useful=true/false），供自我迭代。",
            parameters=_schema(
                {
                    "question": {"type": "string"},
                    "useful": {"type": "boolean"},
                    "source_path": {"type": "string"},
                    "note": {"type": "string"},
                },
                ["question"],
            ),
            handler=research.feedback_ai_knowledge,
            category="knowledge",
        )
    )
    registry.register(
        ToolSpec(
            name="ai_tutor_answer",
            description="Tutor Q&A: search knowledge base first, then answer.",
            parameters=_schema(
                {
                    "question": {"type": "string"},
                    "context": {"type": "string"},
                },
                ["question"],
            ),
            handler=research.ai_tutor_answer,
            category="tutor",
        )
    )
    registry.register(
        ToolSpec(
            name="analyze_project_or_resume",
            description=(
                "项目分析 / 简历分析 / 简历优化 / 面试·答辩出题。"
                "analysis_type=resume_review：评分+润色诊断报告（五维分、ATS、可选 JD 匹配），不改写原模板；"
                "analysis_type=resume：润色并可选按 JD 岗位定制；file_path 优先传 .docx 原位保版式"
                "（有 Word 时勿传 PDF，否则会丢表格/照片）；"
                "analysis_type=project：项目分析（证据优先、阶段判定、架构风险、六维雷达+Word 报告；可传 zip/源码）；"
                "analysis_type=interview：基于项目材料出模拟面试或答辩题（弱点优先、可追问）。"
                "用户说「分析简历」必须用 resume_review，禁止当成 resume 优化。"
                "若用户粘贴职位描述/岗位要求/JD，放入 content，与简历一并做匹配定制（勿虚构经历）。"
                "出题时在 content 开头加【模拟答辩】或【模拟面试】以区分模式。"
            ),
            parameters=_schema(
                {
                    "content": {
                        "type": "string",
                        "description": "粘贴正文、额外要求或职位描述(JD)；可与 file_path 同时用",
                    },
                    "file_path": {
                        "type": "string",
                        "description": "本地路径；简历相关请传上传的 .docx",
                    },
                    "analysis_type": {
                        "type": "string",
                        "enum": ["project", "resume", "resume_review", "interview"],
                    },
                }
            ),
            handler=research.analyze_project_or_resume,
            category="analysis",
        )
    )
    registry.register(
        ToolSpec(
            name="split_dataset",
            description=(
                "Split an annotated or image-only dataset ZIP into train/val/test and return a new ZIP. "
                "Call when user asks 划分数据集 / train val test split / 8:2. "
                "file_path optional if zip already in uploads. "
                "Default ratios train=0.8 val=0.2 test=0. Do NOT only explain — call this tool."
            ),
            parameters=_schema(
                {
                    "file_path": {
                        "type": "string",
                        "description": "Dataset .zip path; optional if uploads has one",
                    },
                    "train": {"type": "number", "description": "Default 0.8"},
                    "val": {"type": "number", "description": "Default 0.2"},
                    "test": {"type": "number", "description": "Default 0"},
                    "seed": {"type": "integer"},
                    "in_format": {
                        "type": "string",
                        "enum": ["auto", "yolo", "coco", "voc"],
                    },
                    "out_format": {
                        "type": "string",
                        "enum": ["yolo", "coco", "voc"],
                    },
                    "requirement": {
                        "type": "string",
                        "description": "e.g. 8:2 or 0.8/0.1/0.1",
                    },
                    "name": {"type": "string", "description": "Output zip base name"},
                }
            ),
            handler=dataset_split.split_dataset,
            category="dataset",
        )
    )
    registry.register(
        ToolSpec(
            name="make_image_dataset",
            description=(
                "制作图片数据集：按关键词抓取，本地去重/尺寸过滤/去广告条，按数量打包 ZIP。"
                "默认不用多模态（省成本）。多关键词均分数量，如 猫,狗 + count=500 → 约各250。"
                "用户说制作数据集/爬图清洗时调用。"
            ),
            parameters=_schema(
                {
                    "query": {"type": "string", "description": "关键词，如 猫,狗"},
                    "count": {"type": "integer", "description": "目标总张数"},
                    "min_width": {"type": "integer"},
                    "min_height": {"type": "integer"},
                    "mm_model": {
                        "type": "string",
                        "enum": ["off", "local", "qwen3.6-flash", "qwen3.6-plus"],
                        "description": "默认 off=本地清洗；qwen 仅在需要时使用",
                    },
                    "name": {"type": "string"},
                    "wait_seconds": {"type": "integer"},
                },
                ["query"],
            ),
            handler=dataset_make.make_image_dataset,
            category="dataset",
        )
    )
    registry.register(
        ToolSpec(
            name="check_dataset_task",
            description="Check background dataset task progress by task_id.",
            parameters=_schema(
                {"task_id": {"type": "string"}},
                ["task_id"],
            ),
            handler=dataset_make.check_dataset_task,
            category="dataset",
        )
    )
    registry.register(
        ToolSpec(
            name="dataset_guidance",
            description="Dataset pipeline guidance; prefer make_image_dataset via chat.",
            parameters=_schema({"topic": {"type": "string"}}),
            handler=research.dataset_guidance,
            category="dataset",
        )
    )
    from tools.user_mcp_tool import user_mcp_call

    registry.register(
        ToolSpec(
            name="user_mcp_call",
            description=(
                "调用当前用户在设置中启用的 MCP 工具。"
                "server_id 为 MCP 的 id 或名称；tool_name=__list__ 时列出该服务器工具；"
                "arguments 为工具参数对象。"
            ),
            parameters=_schema(
                {
                    "server_id": {"type": "string", "description": "MCP id 或名称"},
                    "tool_name": {"type": "string", "description": "工具名，或 __list__"},
                    "arguments": {
                        "type": "object",
                        "description": "传给 MCP 工具的参数",
                    },
                },
                ["tool_name"],
            ),
            handler=user_mcp_call,
            category="mcp",
        )
    )


register_all_tools()
