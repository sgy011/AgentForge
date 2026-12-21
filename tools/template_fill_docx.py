# -*- coding: utf-8 -*-
"""无 Aspose 时的 python-docx 模板填表回退（对齐 nw_znt 规则+LLM 写回）。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from vendor.openai_compat import analysis_completion_kwargs, message_text


def _nw_mod():
    import vendor.template_fill_nw as mod
    return mod


def _llm_map_with_client(
    client: Any,
    model: str,
    remaining: List[dict],
    sections: List[dict],
    structured_excerpt: str,
) -> List[dict]:
    if not remaining or client is None:
        return []
    slot_lines = "\n".join(
        f"- {s['slot_id']} | {s['label']} ({s.get('kind') or ''})"
        for s in remaining[:60]
    )
    sec_lines = "\n".join(
        f"- {s['key']}: {(s.get('title') or s['key'])[:40]} → {(s.get('body') or '')[:500]}"
        for s in sections[:40]
    )
    excerpt = (structured_excerpt or "")[:60000]
    user_msg = (
        f"【待填槽位】\n{slot_lines}\n\n"
        f"【源文档章节】\n{sec_lines}\n\n"
        f"【源文档结构化摘录（节选）】\n{excerpt}\n\n请输出 JSON 数组："
    )
    sys_msg = (
        "你是 Word 模板填表助手。根据模板槽位与源文档内容，为待填槽位选择最合适正文。"
        "只输出 JSON 数组，每项:"
        '{"slot_id":"...","value":"...","confidence":0.0-1.0,"source_key":"..."}。'
        "无合适内容时 value 为空、confidence 低于 0.3；勿编造。"
    )
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
        # 关键：reasoning 类模型（deepseek-flash / kimi-k2.6 等）默认开思考，
        # 输出槽位映射这种 JSON 会把 token 全烧在 reasoning 上，
        # finish_reason=length 而 content 为空 → 槽位一个都填不上。
        # 统一走 analysis_completion_kwargs：关思考 + 给足额度。
        max_tokens=int(os.getenv("TEMPLATE_FILL_MAX_TOKENS", "8192")),
        **analysis_completion_kwargs(1.0),
    )
    raw = message_text(resp.choices[0].message) if resp.choices else ""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
    start, end = text.find("["), text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    by_id = {s["slot_id"]: s for s in remaining}
    out: List[dict] = []
    for it in data:
        if not isinstance(it, dict):
            continue
        sid = (it.get("slot_id") or "").strip()
        s = by_id.get(sid)
        if not s:
            continue
        val = (it.get("value") or "").strip()
        conf = float(it.get("confidence") or 0.72)
        if not val:
            continue
        out.append(
            {
                "slot_id": sid,
                "label": s.get("label") or "",
                "value": val,
                "confidence": conf,
                "method": "llm",
                "raw": s.get("raw") or "",
                "kind": s.get("kind") or "",
                "table_index": s.get("table_index") or 0,
                "row": s.get("row") or 0,
                "col": s.get("col") or 0,
                "context": s.get("context") or "",
            }
        )
    return out


def run_template_fill(
    source_bytes: bytes,
    template_bytes: bytes,
    *,
    use_ai: bool = True,
    client: Any = None,
    model: str = "",
) -> Tuple[bytes, Dict[str, Any]]:
    mod = _nw_mod()
    mod._ensure_docx()
    sections = mod.extract_source_sections(source_bytes)
    slots = mod.scan_template_slots(template_bytes)
    rule_maps, remaining = mod.map_slots_with_rules(slots, sections)
    llm_maps: List[dict] = []
    llm_error = ""
    if use_ai and remaining and client is not None:
        try:
            excerpt = mod._source_plain_excerpt(sections)
            llm_maps = _llm_map_with_client(
                client, model or "kimi-k2.6", remaining, sections, excerpt
            )
        except Exception as e:
            llm_error = str(e)
    all_maps = rule_maps + llm_maps
    out_bytes, filled = mod.apply_mappings_to_template(template_bytes, all_maps)
    stats = {
        "slot_total": len(slots),
        "rule_count": len(rule_maps),
        "llm_count": len(llm_maps),
        "filled": filled,
        "llm_error": llm_error,
        "engine": "python-docx+vendor",
    }
    return out_bytes, stats


def fill_template_docx(
    source_path: str = "",
    template_path: str = "",
    output_name: str = "",
    use_llm: bool = True,
) -> dict:
    """工具入口：无 Aspose 时的 python-docx 模板填表。"""
    from openai import OpenAI

    from config import (
        DASHSCOPE_API_KEY,
        DOWNLOAD_DIR,
        LLM_BASE_URL,
        LLM_MODEL,
        LLM_TIMEOUT,
    )
    from tools.file_utils import ensure_unique, public_result, resolve_local_path

    src = resolve_local_path(source_path)
    tpl = resolve_local_path(template_path)
    client = None
    if use_llm and (DASHSCOPE_API_KEY or "").strip():
        client = OpenAI(
            api_key=DASHSCOPE_API_KEY.strip(),
            base_url=LLM_BASE_URL,
            timeout=LLM_TIMEOUT,
        )
    out_bytes, stats = run_template_fill(
        src.read_bytes(),
        tpl.read_bytes(),
        use_ai=bool(use_llm and client),
        client=client,
        model=LLM_MODEL,
    )
    filled = int(stats.get("filled") or 0)
    if filled <= 0:
        raise RuntimeError(
            f"模板填表未写入任何正文（槽位 {stats.get('slot_total', 0)}）。"
            f"已识别源「{src.name}」、模板「{tpl.name}」。"
        )
    stem = (output_name or "").strip() or f"{src.stem}_按模板编写"
    stem = re.sub(r"[^\w.\u4e00-\u9fff\-]+", "_", Path(stem).stem) or "filled"
    out = ensure_unique(DOWNLOAD_DIR / f"{stem}.docx")
    out.write_bytes(out_bytes)
    result = public_result(out)
    result.update(
        {
            "ok": True,
            "source": str(src),
            "template": str(tpl),
            "filled_count": filled,
            "slot_count": stats.get("slot_total", 0),
            "stats": stats,
            "use_llm": bool(use_llm and client),
            "engine": stats.get("engine") or "python-docx+vendor",
            "message": (
                f"已按模板填表：源「{src.name}」→ 模板「{tpl.name}」，"
                f"成功写入 {filled}/{stats.get('slot_total', 0)} 处"
            ),
        }
    )
    return result
