"""Word 模板填充：只读复用原项目 utils.docx_template_fill（书签/表格/占位符原位写入）。"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from openai import OpenAI

from config import (
    DASHSCOPE_API_KEY,
    DOWNLOAD_DIR,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
)
from tools.file_utils import ensure_unique, public_result, resolve_local_path




class _CompatCompletions:
    """Kimi 等模型只允许 temperature=1 时，覆盖原工具里的 0.2。"""

    def __init__(self, real: Any):
        self._real = real

    def create(self, **kwargs: Any):
        kwargs["temperature"] = LLM_TEMPERATURE
        return self._real.create(**kwargs)


class _CompatChat:
    def __init__(self, real: Any):
        self.completions = _CompatCompletions(real.completions)


class _CompatClient:
    def __init__(self, real: Any):
        self.chat = _CompatChat(real.chat)


def _llm_client() -> Optional[Any]:
    key = (DASHSCOPE_API_KEY or "").strip()
    if not key:
        return None
    raw = OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=LLM_TIMEOUT)
    return _CompatClient(raw)


def _guess_roles(path_a: Path, path_b: Path) -> tuple[Path, Path]:
    """
    若文件名含「模板/template」则判为模板，另一份为源。
    一份为 PDF、另一份为 Word 时，PDF 优先作模板。
    默认：先传源、后传模板（与工具参数一致）。
    """
    na = path_a.name.lower()
    nb = path_b.name.lower()
    a_tpl = any(k in na for k in ("模板", "template", "tpl"))
    b_tpl = any(k in nb for k in ("模板", "template", "tpl"))
    if a_tpl and not b_tpl:
        return path_b, path_a
    if b_tpl and not a_tpl:
        return path_a, path_b
    # 两份都「像模板」（例如内容版与格式版同名，都带「模板」字样）：
    # 拒绝按体积猜——猜错会把无槽位的内容版当模板，直接 0 槽位失败。
    # 此时**尊重调用方传入的顺序**（先源、后模板），便于脚本/接口显式指定。
    if a_tpl and b_tpl:
        return path_a, path_b
    a_pdf = path_a.suffix.lower() == ".pdf"
    b_pdf = path_b.suffix.lower() == ".pdf"
    if a_pdf and not b_pdf:
        return path_b, path_a
    if b_pdf and not a_pdf:
        return path_a, path_b
    # 体积更大的通常是源正文
    if path_a.stat().st_size >= path_b.stat().st_size:
        return path_a, path_b
    return path_b, path_a


def fill_template_impl(
    source_path: str = "",
    template_path: str = "",
    output_name: str = "",
    use_llm: bool = True,
    file_paths: Any = None,
) -> dict:
    """
    将源文档内容按模板版式原位填充（与云栈/原项目「模板填表」同源）。
    - source_path: 已写好内容的文档
    - template_path: 模板（可含书签、表格空位、{{占位符}}、下划线空栏等）
    - 也可传 file_paths=[源, 模板]
    由 doc_gateway 在 Aspose 路径下调用；外层请用 fill_template。
    """
    from vendor.aspose_docx_processor import ensure_aspose_installed
    from vendor.docx_template_fill import (
        preview_filled_text,
        run_template_fill_export,
    )

    paths: list[str] = []
    if file_paths:
        if isinstance(file_paths, str):
            text = file_paths.replace("，", ",").replace(";", ",").replace("\n", ",")
            paths = [x.strip() for x in re.split(r"[,|]", text) if x.strip()]
        elif isinstance(file_paths, (list, tuple)):
            paths = [str(x).strip() for x in file_paths if str(x).strip()]

    src_raw = (source_path or "").strip()
    tpl_raw = (template_path or "").strip()
    if (not src_raw or not tpl_raw) and len(paths) >= 2:
        src_raw, tpl_raw = paths[0], paths[1]
    if not src_raw or not tpl_raw:
        raise ValueError(
            "需要源文档与模板两个路径。source_path=已写内容的文档，"
            "template_path=模板文档（文件名常含「模板」）。"
        )

    src = resolve_local_path(src_raw)
    tpl = resolve_local_path(tpl_raw)
    src, tpl = _guess_roles(src, tpl)

    try:
        ensure_aspose_installed()
    except ImportError:
        from tools.template_fill_docx import fill_template_docx

        result = fill_template_docx(
            source_path=str(src),
            template_path=str(tpl),
            output_name=output_name,
            use_llm=use_llm,
        )
        result = dict(result)
        result["engine"] = result.get("engine") or "python_docx"
        result["engine_note"] = "Aspose 不可用，已回退开源填表"
        return result

    from services.doc_gateway import apply_aspose_license

    apply_aspose_license()

    client = _llm_client() if use_llm else None
    use_ai = bool(use_llm and client)
    payload, report = run_template_fill_export(
        src.read_bytes(),
        tpl.read_bytes(),
        client,
        LLM_MODEL,
        use_llm=use_ai,
        out_format="docx",
        min_confidence=0.0,
        source_name=src.name,
        template_name=tpl.name,
    )

    stats = getattr(report, "stats", None) or {}
    mappings = getattr(report, "mappings", None) or []
    filled_n = sum(
        1
        for m in mappings
        if (m.get("value") if isinstance(m, dict) else getattr(m, "value", "") or "").strip()
    )
    slots = getattr(report, "template_slots", None) or []

    if filled_n <= 0:
        raise RuntimeError(
            f"模板填表未写入任何正文（槽位 {len(slots)}）。"
            f"已识别源「{src.name}」、模板「{tpl.name}」。"
            "请确认源文档有章节内容，且两者未对调。"
        )

    stem = (output_name or "").strip() or f"{src.stem}_按模板编写"
    stem = re.sub(r"[^\w.\u4e00-\u9fff\-]+", "_", Path(stem).stem) or "filled"
    if "填写" in stem and "编写" not in stem:
        stem = f"{src.stem}_按模板编写"
    out = ensure_unique(DOWNLOAD_DIR / f"{stem}.docx")
    out.write_bytes(payload)

    preview = ""
    try:
        preview = preview_filled_text(payload, max_chars=1200)
    except Exception:
        preview = ""

    result = public_result(out)
    result.update(
        {
            "ok": True,
            "source": str(src),
            "template": str(tpl),
            "filled_count": filled_n,
            "slot_count": len(slots),
            "stats": stats,
            "use_llm": use_ai,
            "engine": "aspose",
            "preview": preview,
            "message": (
                f"已按模板填表处理：源「{src.name}」→ 模板「{tpl.name}」，"
                f"成功写入 {filled_n}/{len(slots)} 处"
            ),
        }
    )
    return result


def fill_template(
    source_path: str = "",
    template_path: str = "",
    output_name: str = "",
    use_llm: bool = True,
    file_paths: Any = None,
) -> dict:
    """对外入口：经 doc_gateway 按 DOC_ENGINE 分流。"""
    from services.doc_gateway import fill_word_template

    return fill_word_template(
        source_path=source_path,
        template_path=template_path,
        output_name=output_name,
        use_llm=use_llm,
        file_paths=file_paths,
    )
