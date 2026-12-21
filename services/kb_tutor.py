"""云智学习同款：知识库优先检索 + 回复规范化（内嵌 vendor，无外部项目依赖）。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def needs_example(user_text: str) -> bool:
    t = (user_text or "").strip().lower()
    if not t:
        return False
    # 中文短词可直接子串；英文短词用词边界，避免 encode/decode 误命中 code
    zh_keys = (
        "示例", "例子", "模板", "代码", "怎么写", "示范", "给我一段", "写一段",
    )
    if any(k in t for k in zh_keys):
        return True
    import re

    en_keys = ("sample", "example", "code", "template")
    return any(re.search(rf"(?<![a-z0-9_]){k}(?![a-z0-9_])", t) for k in en_keys)


def is_api_mcp_intent(user_text: str) -> bool:
    raw = user_text or ""
    t = raw.strip().lower()
    if not t:
        return False
    keys = (
        "mcp", "openapi", "restful", "curl", "endpoint", "rpc",
        "鉴权", "请求体", "请求头", "接口文档", "api文档",
        "怎么调", "如何调用", "调用示例", "/api/",
    )
    if any(k in t for k in keys):
        return True
    if "api" in t:
        return True
    if "接口" in raw:
        return True
    return False


def normalize_answer(text: str) -> str:
    """与云智学习一致的 Markdown / 代码块规范化，并去掉工具/检索过程元说明。"""
    raw = text or ""
    # 多智能体偶发把「打印聊天 JSON」的调试脚本当最终回复 — 先拆出助手正文
    try:
        from services.cosight_bridge import _unwrap_chat_history_dump

        raw = _unwrap_chat_history_dump(raw)
    except Exception:
        pass
    # 项目/简历分析长报告：拆粘连评分、补标题换行、雷达表可读
    try:
        from vendor.analysis_report_format import beautify_analysis_report

        raw = beautify_analysis_report(raw)
    except Exception:
        pass
    try:
        from vendor.ai_tutor_format import normalize_tutor_answer

        raw = normalize_tutor_answer(raw or "")
    except Exception:
        raw = (raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return _strip_process_meta(raw)


def _strip_process_meta(text: str) -> str:
    """去掉「故未调用搜索工具」等过程元说明，不改动正文知识内容。"""
    import re

    s = text or ""
    # 全角/半角括号内的过程说明
    s = re.sub(
        r"[（(]\s*说明[：:]\s*[^）)]*?"
        r"(?:未调用|无需(?:外部)?检索|常识性知识|搜索工具|检索工具)[^）)]*[）)]",
        "",
        s,
        flags=re.IGNORECASE,
    )
    # 独立成行/成段的开篇过程说明
    s = re.sub(
        r"(?m)^\s*(?:说明[：:]|开篇说明)\s*"
        r"[^\n]*(?:未调用|无需(?:外部)?检索|常识性知识|搜索工具)[^\n]*\n?",
        "",
        s,
    )
    s = re.sub(
        r"(?m)^\s*先说明一点[：:]?[^\n]*(?:检索|搜索工具)[^\n]*\n?",
        "",
        s,
    )
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def tutor_system_prompt(*, api_mcp: bool = False) -> str:
    try:
        from vendor.ai_tutor_prompt import (
            AI_TUTOR_API_MCP_APPENDIX,
            AI_TUTOR_SYSTEM_PROMPT,
        )

        base = (AI_TUTOR_SYSTEM_PROMPT or "").strip()
        if api_mcp:
            base = base + "\n" + (AI_TUTOR_API_MCP_APPENDIX or "").strip()
        return base
    except Exception:
        return (
            "你是云智学习助教。优先依据知识库片段回答；代码必须用 Markdown fenced code block；"
            "段落之间最多空一行；末尾给出 source_path + chunk_id 来源。"
        )


def search_knowledge(query: str, *, top_k: int = 6) -> Dict[str, Any]:
    """
    本地 Markdown 知识库企业级混合检索（分块 + 命中摘录 + 去重加权 + BM25/结构 RRF）。
    默认不调用云端嵌入 API；设 AGENT_KB_VECTOR=1 且本地 Chroma 可用时可选向量通道。
    AGENT_KB_CHAT=0 时对话侧不检索（直接跳过）。
    """
    try:
        from config import KB_CHAT_ENABLED

        if not KB_CHAT_ENABLED:
            return {
                "ok": True,
                "hits": 0,
                "sources": [],
                "kb_block": "",
                "skipped": "kb_chat_disabled",
                "format_hint": _format_hint(),
            }
    except Exception:
        pass

    q = (query or "").strip()
    if not q:
        return {"ok": False, "hits": 0, "sources": [], "kb_block": "", "error": "空查询"}

    if needs_example(q) and not is_api_mcp_intent(q):
        return {
            "ok": True,
            "hits": 0,
            "sources": [],
            "kb_block": "",
            "skipped": "example_mode",
            "format_hint": (
                "【格式提醒】你正在为用户生成示例代码，所有代码、命令、配置、输出必须用 "
                "Markdown fenced code block（```lang ... ```）包裹，禁止纯文本行内缩进输出。"
            ),
        }

    try:
        from services.kb_local_search import search_local_kb

        local = search_local_kb(q, top_k=top_k)
        if local.get("ok"):
            local["api_mcp"] = is_api_mcp_intent(q)
            if not local.get("format_hint"):
                local["format_hint"] = _format_hint()
            return local
        return {
            "ok": True,
            "hits": 0,
            "sources": [],
            "kb_block": "",
            "warning": local.get("error") or "本地知识库无命中",
            "api_mcp": is_api_mcp_intent(q),
            "format_hint": _format_hint(),
            "mode": "hybrid_local",
        }
    except Exception as e:
        logger.warning("知识库本地检索失败：%s", e)
        return {
            "ok": False,
            "hits": 0,
            "sources": [],
            "kb_block": "",
            "error": str(e),
            "format_hint": _format_hint(),
            "mode": "hybrid_local",
        }


def _format_hint() -> str:
    return (
        "【格式提醒】回答中所有代码、命令、配置、JSON、SQL、请求示例、终端输出必须用 "
        "Markdown fenced code block（```lang ... ```）包裹，禁止纯文本行内缩进输出。"
        "正文用简洁 Markdown，段落之间最多空一行。"
    )


def _kb_hits(col, qemb, msg: str, *, top_k: int, kb_query) -> list:
    cap = max(top_k, 6)
    if not is_api_mcp_intent(msg):
        return kb_query(col, query_embedding=qemb, top_k=cap)[:cap]

    scoped = kb_query(
        col,
        query_embedding=qemb,
        top_k=cap,
        where={"kb_bucket": "api_mcp"},
    )
    if len(scoped) >= 3:
        return scoped[:cap]

    broad = kb_query(col, query_embedding=qemb, top_k=cap)
    seen_ids = {h.id for h in scoped}
    out = list(scoped)
    for h in broad:
        if h.id in seen_ids:
            continue
        seen_ids.add(h.id)
        out.append(h)
        if len(out) >= cap:
            break
    return out[:cap]


def _make_intent_keys() -> tuple:
    return (
        "数据集", "图片数据集", "做数据集", "做图片数据集", "制作数据集",
        "爬取", "爬图", "抓取并清洗", "做数据", "抓图",
        "划分数据集", "数据集划分", "train/val", "train/val/test", "split_dataset",
        "转换成", "转成", "格式转换", "图片修复", "音频转", "转码",
        "转成word", "转word", "导出word", "md转word", "docx",
        "文稿清理", "文稿摘要", "process_text",
        "onnx", "tflite", "模型转换", "导出onnx", "export onnx", ".pt", ".pth",
        "合并word", "合并文档", "模板填充", "填模板", "按模板", "模板编写", "模板填写",
        "fill_word_template", "按模板编写", "按模板处理", "模板文档",
        "文稿清理", "文稿摘要", "改写文稿",
        "软盟", "今日资讯", "资讯摘要", "ai资讯", "钛媒体", "tmtpost", "快报",
        "ai-news-daily", "新闻简报",
        "ai新闻", "爬取新闻",
        "打包", "zip", "压缩包", "多选",
        "workspace", "列出文件", "上传的图片",
        "make_image_dataset", "convert_image", "convert_audio",
        "generate_image", "生成图片", "画一张", "配图", "示意图", "文生图",
        "scan_document", "扫描", "ocr", "OCR", "扫描全能王", "拍照转", "图片转word", "图片转pdf",
        "识别文字", "证件扫描", "证书", "保存为证书", "导出图片", "扫描图",
        "scrape", "dataset",
        # 项目/简历分析也走制作工具，不进知识库空答
        "分析项目", "项目分析", "代码分析", "分析代码", "项目评审", "代码评审",
        "评估项目", "analyze", "code review",
        "简历分析", "简历优化", "面试题", "analyze_project",
        "知识整理", "整理试卷", "整理学习资料", "学习资料整理", "考点梳理",
        "学习讲义", "系统学习讲义", "应试讲义", "历年试卷", "历年考试",
        "知识地图", "考点精讲", "速记与冲刺", "organize_knowledge",
        "小白也能看懂", "左侧目录",
        "深度搜索", "deep_search", "联网检索", "深度检索",
    )


def _text_is_make_intent(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return False
    keys = _make_intent_keys()
    if any(k.lower() in t for k in keys):
        return True
    if "批量" in t and any(
        k in t for k in ("打包", "转换", "转成", "图片", "音频", "zip", "上传", "文件")
    ):
        return True
    if "分析" in t and any(
        k in t for k in ("项目", "代码", "工程", "仓库", "源码", "简历", "压缩包", ".zip")
    ):
        return True
    return False


def _looks_like_make_followup(user_text: str) -> bool:
    """短确认/补全（如项目名），不是新的知识问答。"""
    t = (user_text or "").strip()
    if not t or len(t) > 80:
        return False
    if "?" in t or "？" in t:
        return False
    qa_prefix = (
        "什么", "怎么", "如何", "为什么", "为何", "哪个", "哪些", "是否",
        "能否", "可以吗", "请问", "解释", "介绍一下", "讲一下",
    )
    if any(t.startswith(p) for p in qa_prefix):
        return False
    return True


def _history_has_make_context(history: Optional[List[Dict[str, Any]]], user_text: str) -> bool:
    """上一轮已是制作/模板任务时，短回复继续跳过知识库。"""
    if not history or not _looks_like_make_followup(user_text):
        return False
    msgs = list(history)
    cur = (user_text or "").strip()
    if (
        msgs
        and msgs[-1].get("role") == "user"
        and (msgs[-1].get("content") or "").strip() == cur
    ):
        msgs = msgs[:-1]
    make_markers = (
        "按模板", "模板填", "模板编写", "模板填写", "填模板",
        "fill_word_template", "正式名称", "九章", "章节结构",
        "合并word", "导出word", "转成word", "知识整理", "organize_knowledge",
    )
    for m in reversed(msgs[-10:]):
        content = m.get("content") or ""
        if not content:
            continue
        if m.get("role") == "user" and _text_is_make_intent(content):
            return True
        if m.get("role") == "assistant" and any(k in content for k in make_markers):
            return True
    return False


def is_tool_or_make_intent(
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """
    处理/制作类意图：走本地工具与文件，不查知识库、不碰业务数据库。
    问答类意图返回 False，由知识库优先回答。
    含历史时：制作任务中的短确认（如项目名）也视为制作意图。
    """
    if _text_is_make_intent(user_text):
        return True
    return _history_has_make_context(history, user_text)


def build_enriched_user_message(
    user_text: str,
    kb: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """构造用户侧提示；AGENT_KB_CHAT=0 时不注入知识库片段。"""
    # 处理/制作：不检索知识库
    if is_tool_or_make_intent(user_text, history):
        return user_text.strip(), {
            "ok": True,
            "hits": 0,
            "sources": [],
            "kb_block": "",
            "skipped": "tool_make_mode",
            "format_hint": _format_hint(),
        }

    try:
        from config import KB_CHAT_ENABLED

        kb_on = bool(KB_CHAT_ENABLED)
    except Exception:
        kb_on = False

    if not kb_on:
        return user_text.strip(), {
            "ok": True,
            "hits": 0,
            "sources": [],
            "kb_block": "",
            "skipped": "kb_chat_disabled",
            "format_hint": _format_hint(),
        }

    kb = kb if kb is not None else search_knowledge(user_text)
    hint = (kb.get("format_hint") or _format_hint()).strip()
    if kb.get("skipped") == "example_mode":
        return (user_text.strip() + "\n\n" + hint).strip(), kb

    block = (kb.get("kb_block") or "").strip()
    grounding = (
        "【作答约束】仅依据「知识库检索片段」中的内容回答；"
        "片段为空或不足时明确说明「知识库中未找到相关内容」，禁止编造出处。"
        if not block
        else "【作答约束】优先依据「知识库检索片段」作答，并在文末标注 source_path 与 chunk_id。"
    )
    enriched = (
        f"【用户问题】\n{user_text.strip()}\n\n"
        f"【知识库检索片段】\n{block if block else '（无）'}\n\n"
        f"{grounding}\n\n"
        f"{hint}"
    )
    return enriched, kb
